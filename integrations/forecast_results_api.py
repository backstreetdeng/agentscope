# -*- coding: utf-8 -*-
"""预测结果只读查询接口（CHRONOS-016/017 v1）。

只读 CHRONOS-016/017 已落盘的多视界交付 CSV 与回测 JSON，不重算预测、不写文件、
不访问数据库、不修改 Chronos-2 参数。由 app.py 的 GET 分发调用。

路由（同时接受 /api 前缀别名）：
    GET /forecast/v1/meta
    GET /forecast/v1/national?month=2026-12&model=b0&horizon=1
    GET /forecast/v1/province?month=2026-12&model=a&horizon=1[&province=广东][&commit=1]

访问控制：默认 IP 白名单（本机 + RFC1918），`check_access` 由 app.py 调用；
`FORECAST_RESULTS_API_AUTH=off` 关闭，`FORECAST_RESULTS_API_ALLOWED_IPS` 覆盖白名单。
"""
from __future__ import annotations

import csv
import ipaddress
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_DIR = Path(__file__).resolve().parents[1]
TASKS_DIR = Path(os.getenv(
    "FORECAST_RESULTS_TASKS_DIR",
    PROJECT_DIR / "forecast-engine" / "share-files" / "tasks",
))
NATIONAL_DIR = TASKS_DIR / "CHRONOS-016" / "outputs"
PROVINCE_DIR = TASKS_DIR / "CHRONOS-017" / "outputs"

NATIONAL_CSV = NATIONAL_DIR / "delivery_national_multihorizon_20261211.csv"
NATIONAL_JSON = NATIONAL_DIR / "delivery_national_multihorizon_20261211.json"
PROVINCE_CSV = PROVINCE_DIR / "delivery_province_multihorizon_20261211.csv"
PROVINCE_JSON = PROVINCE_DIR / "delivery_province_multihorizon_20261211.json"
NATIONAL_N0_B0_JSON = NATIONAL_DIR / "backtest_national_N0_B0_20261211.json"
NATIONAL_B0_N1_N2_JSON = NATIONAL_DIR / "backtest_national_B0_N1_N2_20261211.json"
PROVINCE_P0_P1_JSON = PROVINCE_DIR / "backtest_province_P0_P1_20261211.json"
COORDINATION_JSON = NATIONAL_DIR / "coordination_national_province_20261211.json"
PROVINCE_ENERGY_DELIVERY_CSV = PROVINCE_DIR / "province_energy_delivery_20261213.csv"
PROVINCE_ENERGY_DELIVERY_JSON = PROVINCE_DIR / "province_energy_delivery_20261213.json"
PROVINCE_ENERGY_SWITCH_CSV = PROVINCE_DIR / "province_energy_switch_20261213.csv"
SHADOW_INDEX_CSV = NATIONAL_DIR / "shadow" / "shadow_index.csv"
TFT_COMPARE_JSON = NATIONAL_DIR / "tft_compare_20261214.json"
MINT_SELECTION_JSON = PROVINCE_DIR / "mint_province_selection_20261214.json"

CALIBER = "four_class_v2"
DATA_CUTOFF = "2026-11"
BACKTEST_WINDOW = {"origins": 12, "from": "2024-12", "to": "2025-11"}
NATIONAL_MODELS = {"n0": "N0", "b0": "B0", "n1": "N1", "n2": "N2"}
PROVINCE_MODELS = {"a": "A", "p1": "P1", "p0": "P0"}
HORIZONS = (1, 3, 6, 12)
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

DEFAULT_ALLOWED_IPS = (
    "127.0.0.1/32", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128",
)

NATIONAL_METRIC_SOURCE = {
    "N0": (NATIONAL_N0_B0_JSON, "N0"),
    "B0": (NATIONAL_N0_B0_JSON, "B0"),
    "N1": (NATIONAL_B0_N1_N2_JSON, "N1"),
    "N2": (NATIONAL_B0_N1_N2_JSON, "N2"),
}

NATIONAL_INFO = {
    "N0": {
        "risk_level": "medium",
        "risk_notes": ["季节朴素，不建模结构与政策变化",
                       "h3—h12 为季节朴素水平参照：h3/h6/h12 WAPE 11.68/14.58/25.23，"
                       "与 B0 的差异主要来自递推误差累积，不构成模型增益",
                       "仅 h1 的模型对比（B0 vs N0）能体现模型增益"],
        "applicability": "全国总量 h≥3 的季节朴素水平参照（非模型增益）；不用于分能源结构判断",
    },
    "B0": {
        "risk_level": "medium",
        "risk_notes": ["政策层（N1）已可识别但尚未重跑入模，B0 不含政策协变量", "h≥3 为递归多步，误差累积，h1 为主验收"],
        "applicability": "全国总量 h1 点预测（唯一有模型增益的步长）；h≥3 改用 N0 仅作季节朴素参照",
    },
    "N1": {
        "risk_level": "medium",
        "risk_notes": ["N1=B0+政策，政策事件尚未重跑入模，当前与 B0 逐格相同", "政策效应未验证，不作独立精度结论"],
        "applicability": "政策层重跑后才可评估；当前数值等同 B0",
    },
    "N2": {
        "risk_level": "high",
        "risk_notes": ["h6/h12 明显过冲（WAPE 18.85/34.05）", "油价特征不稳定，仅 h1 有交付值"],
        "applicability": "油价敏感性分析；不用于点预测交付",
    },
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _q1(query: dict[str, list[str]], key: str, default: str = "") -> str:
    values = query.get(key) or []
    return (values[0] if values else default).strip()


def _num(value: Any, digits: int = 2) -> float | int | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return int(number) if number.is_integer() else round(number, digits)


def _read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _dataset() -> tuple[list[dict[str, str]], list[dict[str, str]], dict[str, Any], dict[str, Any]]:
    try:
        national_rows = _read_csv(NATIONAL_CSV)
        province_rows = _read_csv(PROVINCE_CSV)
        national_meta = _read_json(NATIONAL_JSON)
        province_meta = _read_json(PROVINCE_JSON)
    except FileNotFoundError as exc:
        raise ApiError(503, "data_unavailable", "预测交付文件缺失，接口暂不可用。") from exc
    return national_rows, province_rows, national_meta, province_meta


def auth_mode() -> str:
    value = (os.getenv("FORECAST_RESULTS_API_AUTH") or "ip").strip().lower()
    return "off" if value == "off" else "ip"


def _allowed_networks() -> list[ipaddress._BaseNetwork]:
    raw = (os.getenv("FORECAST_RESULTS_API_ALLOWED_IPS") or "").strip()
    items = [item.strip() for item in raw.split(",") if item.strip()] if raw else list(DEFAULT_ALLOWED_IPS)
    networks = []
    for item in items:
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return networks


def check_access(client_ip: str | None) -> tuple[bool, dict[str, Any] | None]:
    """IP 白名单鉴权。返回 (是否允许, 403 载荷)。"""
    if auth_mode() == "off":
        return True, None
    denied = {
        "error": "ip_not_allowed",
        "message": "来源地址不在预测接口白名单内；默认只允许本机与内网。",
        "client_ip": client_ip or None,
    }
    if not client_ip:
        return False, denied
    try:
        address = ipaddress.ip_address(client_ip)
    except ValueError:
        return False, denied
    if address.version == 6 and address.ipv4_mapped:
        address = address.ipv4_mapped
    for network in _allowed_networks():
        if network.version == address.version and address in network:
            return True, None
    return False, denied


def _backtest_from(metrics: dict[str, Any], horizon: int) -> dict[str, Any]:
    by_horizon = {str(h): metrics.get(str(h)) for h in HORIZONS if metrics.get(str(h))}
    head = metrics.get(str(horizon)) or metrics.get("1") or {}
    return {
        "horizon": horizon,
        "wape_pct": head.get("wape_pct"),
        "mae": head.get("mae"),
        "rmse": head.get("rmse"),
        "bias_pct": head.get("bias_pct"),
        "window": dict(BACKTEST_WINDOW),
        "by_horizon": by_horizon,
        "metric_scope": "pooled origins",
    }


def _national_metrics(model: str, horizon: int) -> dict[str, Any]:
    path, section = NATIONAL_METRIC_SOURCE[model]
    payload = _read_json(path)
    block = ((payload.get("metrics") or {}).get("by_series_horizon") or {}).get("total") or {}
    metrics = block.get(section) or {}
    if not metrics:
        raise ApiError(409, "model_not_ready", f"{model} 缺少同窗回测证据。")
    return _backtest_from(metrics, horizon)


def _national_recommendation(model: str, horizon: int) -> str:
    if model == "N2":
        return "not_recommended"
    if model == "N1":
        return "shadow"
    if model == "B0":
        return "recommended" if horizon == 1 else "shadow"
    # N0：h1 是基线对照；h≥3 是季节朴素水平参照，不是模型增益，统一标 shadow。
    return "shadow"


def _national_item(row: dict[str, str], model: str, horizon: int) -> dict[str, Any]:
    info = NATIONAL_INFO[model]
    notes = list(info["risk_notes"])
    if row.get("uncertainty"):
        notes.append(row["uncertainty"])
    return {
        "scope": "national",
        "level": "national",
        "entity": row.get("entity") or "全国",
        "province": None,
        "energy_type": "total",
        "forecast_month": row.get("forecast_month"),
        "horizon": horizon,
        "model": model,
        "model_version": row.get("model_version"),
        "forecast_value": _num(row.get("forecast_value")),
        "data_cutoff": row.get("data_cutoff") or DATA_CUTOFF,
        "experiment_id": row.get("experiment_id"),
        "recommendation": _national_recommendation(model, horizon),
        "generation_method": row.get("generation_method"),
        "uncertainty": row.get("uncertainty"),
        "backtest": _national_metrics(model, horizon),
        "risk": {"level": info["risk_level"], "notes": notes},
        "applicability": info["applicability"],
        "generated_at": row.get("_generated_at"),
    }


def _province_metrics(model: str, horizon: int) -> dict[str, Any]:
    if model == "A":
        payload = _read_json(COORDINATION_JSON)
        block = ((payload.get("metrics") or {}).get("coordination") or {})
        metrics = block.get("A_share") or {}
    else:
        payload = _read_json(PROVINCE_P0_P1_JSON)
        metrics = ((payload.get("metrics") or {}).get("pooled_by_horizon") or {}).get(model) or {}
    if not metrics:
        raise ApiError(409, "model_not_ready", f"省级 {model} 缺少同窗回测证据。")
    return _backtest_from(metrics, horizon)


def _province_item(row: dict[str, str], model: str, horizon: int) -> dict[str, Any]:
    tier = row.get("tier") or "可用"
    if model == "A":
        value = row.get("allocation_A_value")
        independent = row.get("independent_P1_value")
        anchor_model = (row.get("anchor_model") or "b0").lower()
        version = "province-allocation-a-share12-national-%s-v1" % anchor_model
        experiment = "CHRONOS-017-A"
        allocation = {
            "basis": "share12_x_national",
            "anchor_model": anchor_model,
            "anchor_value": _num(row.get("anchor_value")),
            "share": _num(row.get("share_last12"), digits=6),
            "note": "省加总恒等于全国锚，属分配一致性；非精度升级",
        }
    elif model == "P1":
        value = row.get("independent_P1_value")
        independent = row.get("independent_P0_value")
        version = "province-lightgbm-p1-v1"
        experiment = "CHRONOS-017-P1"
        allocation = None
    else:
        value = row.get("independent_P0_value")
        independent = None
        version = "province-seasonal-naive-p0-v1"
        experiment = "CHRONOS-017-P0"
        allocation = None
    notes = [note for note in (row.get("risk"), row.get("uncertainty")) if note]
    if tier == "受限":
        notes.append("受限省：样本/波动不满足可用门槛，仅作参考，不作业务承诺。")
    return {
        "scope": "province",
        "level": "province",
        "entity": row.get("entity"),
        "province": row.get("entity"),
        "energy_type": "total",
        "forecast_month": row.get("forecast_month"),
        "horizon": horizon,
        "model": model,
        "recommended_model": row.get("model"),
        "model_version": version,
        "forecast_value": _num(value),
        "allocation": allocation,
        "independent_value": _num(independent),
        "generation_method": row.get("generation_method"),
        "uncertainty": row.get("uncertainty"),
        "tier": tier,
        "usable_for_commitment": tier != "受限",
        "region": row.get("region"),
        "size_group": row.get("size_group"),
        "data_cutoff": row.get("data_cutoff") or DATA_CUTOFF,
        "experiment_id": experiment,
        "backtest": _province_metrics(model, horizon),
        "risk": {"level": "high" if tier == "受限" else "medium", "notes": notes},
        "applicability": ("省级总量参考；受限省仅作参考，不用于对外承诺" if tier == "受限"
                          else "省级总量分配/独立预测参考"),
        "generated_at": row.get("_generated_at"),
    }


def _month_arg(query: dict[str, list[str]]) -> str:
    month = _q1(query, "month")
    if not month:
        raise ApiError(400, "invalid_month", "缺少 month 参数，格式 YYYY-MM。")
    if not MONTH_RE.match(month):
        raise ApiError(400, "invalid_month", "month 格式应为 YYYY-MM。")
    return month


def _horizon_arg(query: dict[str, list[str]]) -> int:
    raw = _q1(query, "horizon", "1")
    try:
        horizon = int(raw)
    except ValueError as exc:
        raise ApiError(400, "invalid_horizon", "horizon 只能是 1/3/6/12。") from exc
    if horizon not in HORIZONS:
        raise ApiError(400, "invalid_horizon", "horizon 只能是 1/3/6/12。")
    return horizon


def _row_horizon(row: dict[str, str]) -> int:
    try:
        return int(float(row.get("horizon") or 1))
    except ValueError:
        return 1


def _national(query: dict[str, list[str]], rows: list[dict[str, str]], meta: dict[str, Any]) -> dict[str, Any]:
    month = _month_arg(query)
    horizon = _horizon_arg(query)
    model_arg = _q1(query, "model").lower()
    if not model_arg:
        raise ApiError(400, "invalid_model", "缺少 model 参数，可选 n0/b0/n1/n2。")
    if model_arg not in NATIONAL_MODELS:
        raise ApiError(400, "invalid_model", "model 只能是 n0/b0/n1/n2。")
    model = NATIONAL_MODELS[model_arg]
    available_months = {row.get("forecast_month") for row in rows}
    if month not in available_months:
        raise ApiError(404, "not_available", f"{month} 无全国预测数据。")
    source = next((row for row in rows
                   if (row.get("model") or "").upper() == model
                   and row.get("forecast_month") == month
                   and _row_horizon(row) == horizon), None)
    if source is None:
        raise ApiError(404, "not_available", f"{model} 未生成 {month}（h{horizon}）点预测。")
    source = dict(source)
    source["_generated_at"] = meta.get("generated_at")
    return _national_item(source, model, horizon)


def _province(query: dict[str, list[str]], rows: list[dict[str, str]], meta: dict[str, Any]) -> dict[str, Any]:
    month = _month_arg(query)
    horizon = _horizon_arg(query)
    model_arg = _q1(query, "model").lower()
    if not model_arg:
        raise ApiError(400, "invalid_model", "缺少 model 参数，可选 a/p1/p0。")
    if model_arg not in PROVINCE_MODELS:
        raise ApiError(400, "invalid_model", "model 只能是 a/p1/p0。")
    model = PROVINCE_MODELS[model_arg]
    available_months = {row.get("forecast_month") for row in rows}
    if month not in available_months:
        raise ApiError(404, "not_available", f"{month} 无省级预测数据。")
    scoped = [row for row in rows
              if row.get("forecast_month") == month and _row_horizon(row) == horizon]
    if not scoped:
        raise ApiError(404, "not_available", f"{month}（h{horizon}）无省级预测数据。")
    province = _q1(query, "province")
    commit = (_q1(query, "commit").lower() in {"1", "true", "yes"}
              or _q1(query, "require_commitment").lower() in {"1", "true", "yes"})

    def one(row: dict[str, str]) -> dict[str, Any]:
        item = _province_item(row, model, horizon)
        item["generated_at"] = meta.get("generated_at")
        return item

    if province:
        match = next((row for row in scoped if row.get("entity") == province), None)
        if match is None:
            raise ApiError(404, "province_not_found", f"未找到省份：{province}")
        item = one(match)
        if commit and item.get("tier") == "受限":
            raise ApiError(422, "tier_restricted", f"{item.get('province')} 为受限省，不能用于业务承诺。")
        return item

    items = [one(row) for row in scoped]
    tiers = {"可用": 0, "受限": 0}
    for item in items:
        tiers[item["tier"]] = tiers.get(item["tier"], 0) + 1
    return {
        "scope": "province",
        "level": "province",
        "forecast_month": month,
        "horizon": horizon,
        "model": model,
        "data_cutoff": scoped[0].get("data_cutoff") if scoped else DATA_CUTOFF,
        "items": items,
        "total": len(items),
        "tier_summary": tiers,
        "generated_at": meta.get("generated_at"),
    }


ENERGY_COLUMNS = {"ice": "燃油", "bev": "纯电", "phev_incl_erev": "插混含增程", "hev": "油电混动"}


def _province_energy(query: dict[str, list[str]]) -> dict[str, Any]:
    """省级四类交付（CHRONOS-017-BU）：BU_recon + 无样本份额回退，四类加总=省总量锚。"""
    try:
        cells = _read_csv(PROVINCE_ENERGY_DELIVERY_CSV)
        meta = _read_json(PROVINCE_ENERGY_DELIVERY_JSON)
    except FileNotFoundError as exc:
        raise ApiError(503, "data_unavailable", "省级能源四类交付产物缺失，接口暂不可用。") from exc
    horizon = _horizon_arg(query)
    month = _q1(query, "month")
    if month and not MONTH_RE.match(month):
        raise ApiError(400, "invalid_month", "month 格式应为 YYYY-MM。")
    energy_arg = _q1(query, "energy").lower()
    if energy_arg and energy_arg not in ENERGY_COLUMNS:
        raise ApiError(400, "invalid_energy", "energy 只能是 ice/bev/phev_incl_erev/hev。")
    tier_arg = _q1(query, "tier")
    province_arg = _q1(query, "province")
    class_by_type = meta.get("class_by_type") or {}

    def wape_for(label: str, model: str) -> float | int | None:
        block = (class_by_type.get(label) or {}).get(model) or {}
        return _num(block.get(str(horizon)))

    items = []
    for row in cells:
        if _row_horizon(row) != horizon:
            continue
        if month and row.get("forecast_month") != month:
            continue
        label = row.get("energy_class")
        column = row.get("column")
        if energy_arg and column != energy_arg:
            continue
        if tier_arg and row.get("tier") != tier_arg:
            continue
        if province_arg and row.get("province") != province_arg:
            continue
        method = row.get("method") or "share_fallback"
        tier = row.get("tier") or "不可用"
        data_tier = row.get("data_tier") or "可用"
        items.append({
            "scope": "province_energy",
            "province": row.get("province"),
            "energy_class": label,
            "energy": column,
            "horizon": horizon,
            "forecast_month": row.get("forecast_month"),
            "forecast_value": _num(row.get("forecast_value")),
            "method": method,
            "td_a_value": _num(row.get("td_a_value")),
            "a_share_total": _num(row.get("a_share_total")),
            "scale_factor": _num(row.get("scale_factor"), digits=6),
            "share_last12": _num(row.get("share_last12"), digits=6),
            "tier": tier,
            "tier_reason": row.get("tier_reason"),
            "data_tier": data_tier,
            "usable_for_commitment": False,
            "model": "BU_recon_hybrid",
            "model_version": row.get("model_version") or "province-energy-bu-recon-v1",
            "experiment_id": row.get("experiment_id") or "CHRONOS-017-BU",
            "generation_method": row.get("generation_method"),
            "backtest": {
                "horizon": horizon,
                "bu_recon_wape_pct": wape_for(label, "BU_recon"),
                "td_a_wape_pct": wape_for(label, "TD_A"),
                "window": {"origins": 24, "from": "2023-12", "to": "2025-11"},
                "metric_scope": "pooled origins, class-level",
            },
            "data_cutoff": row.get("data_cutoff") or DATA_CUTOFF,
        })
    if province_arg and not items:
        raise ApiError(404, "province_not_found", "未找到该省的能源四类记录。")
    tiers: dict[str, int] = {}
    methods: dict[str, int] = {}
    for item in items:
        tiers[item["tier"]] = tiers.get(item["tier"], 0) + 1
        methods[item["method"]] = methods.get(item["method"], 0) + 1
    return {
        "scope": "province_energy",
        "level": "province_energy",
        "production": False,
        "model": "BU_recon_hybrid",
        "experiment_id": "CHRONOS-017-BU",
        "forecast_month": items[0]["forecast_month"] if items else None,
        "horizon": horizon,
        "data_cutoff": DATA_CUTOFF,
        "method_summary": methods,
        "tier_summary": tiers,
        "consistency": meta.get("consistency"),
        "items": items,
        "total": len(items),
        "note": ("混合口径：可用格为 BU_recon（四类池化 LightGBM 缩放至该省 A_share 总量），"
                 "无样本/不可用格回退滚动 12 月份额（share_fallback）；"
                 "四类加总精确等于省级总量锚，总量层 A_share 未改；TD_A 仅作对照，非生产承诺。"),
        "generated_at": meta.get("generated_at"),
    }


def _shadow() -> dict[str, Any]:
    """影子候选与判定（TFT / MinT），全部非生产、不替换 A/P0/P1。"""
    candidates = []
    if TFT_COMPARE_JSON.is_file():
        tft = _read_json(TFT_COMPARE_JSON)
        prov = next((row for row in tft.get("province_tft") or []
                     if row.get("horizon") == 1), {})
        candidates.append({
            "name": "TFT(3.146)",
            "status": "shadow_only",
            "decision": "无显著领先，不替换；仅影子候选",
            "evidence": str(TFT_COMPARE_JSON.relative_to(PROJECT_DIR)),
            "metrics": {"province_wape_h1": _num(prov.get("wape_pct")),
                        "province_bias_h1_pct": _num(prov.get("bias_pct"))},
            "scope": "national_and_province",
        })
    if MINT_SELECTION_JSON.is_file():
        mint = _read_json(MINT_SELECTION_JSON)
        wape = mint.get("wape_province") or {}
        candidates.append({
            "name": "MinT_WLS",
            "status": "shadow_only_h3_h6",
            "decision": "交付层维持 A；MinT_WLS 仅 h3/h6 影子，需锁定全国锚",
            "evidence": str(MINT_SELECTION_JSON.relative_to(PROJECT_DIR)),
            "metrics": {key: (wape.get(key) or {}) for key in ("A_fixed", "MinT_WLS", "P1")},
            "scope": "province_total",
        })
        candidates.append({
            "name": "RULE_mix(分省混合)",
            "status": "rejected",
            "decision": "无净收益且破坏加总一致性，不采用",
            "evidence": str(MINT_SELECTION_JSON.relative_to(PROJECT_DIR)),
            "metrics": {"best_h1": (mint.get("best_by_h1") or {})},
            "scope": "province_total",
        })
    runs = []
    if SHADOW_INDEX_CSV.is_file():
        runs = [{
            "month": row.get("month"), "horizon": _num(row.get("horizon")),
            "generated_at": row.get("generated_at"),
            "national_b0_vs_prod_pct": _num(row.get("national_b0_vs_prod_pct")),
            "province_a_vs_prod_pct": _num(row.get("province_a_vs_prod_pct")),
        } for row in _read_csv(SHADOW_INDEX_CSV)]
    if not candidates and not runs:
        raise ApiError(503, "data_unavailable", "影子比对产物缺失，接口暂不可用。")
    return {
        "scope": "shadow",
        "production": False,
        "candidates": candidates,
        "shadow_runs": runs,
        "note": ("影子候选只用于方向与量级观察，不替换生产，不改页面默认展示；"
                 "候选数值为模型差异，不是精度结论。"),
        "generated_at": _now(),
    }


def _meta(national_meta: dict[str, Any], province_meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "service": "forecast-results-readonly",
        "version": "v1",
        "data_cutoff": DATA_CUTOFF,
        "caliber": CALIBER,
        "prediction_months": national_meta.get("prediction_months") or {"1": "2026-12"},
        "forecast_months": [national_meta.get("prediction_month") or "2026-12"],
        "available_models": {
            "national": ["n0", "b0", "n1", "n2"],
            "province": ["a", "p1", "p0"],
        },
        "models_available_by_horizon": national_meta.get("models_available_by_horizon"),
        "horizons_with_point_forecast": [1, 3, 6, 12],
        "horizons_backtest_only": [],
        "recommended_combination": {
            "national": national_meta.get("recommended_combination"),
            "province": province_meta.get("recommended_combination"),
        },
        "combination_note": ("仅 h1=B0 属有模型增益的部分；h3—h12=N0 为季节朴素水平参照"
                             "（h12 WAPE 25.23%），与 B0 的差异来自递推误差，不是模型增益。"),
        "anchors_used_for_province": national_meta.get("anchors_used_for_province"),
        "experiment_ids": {
            "national": ["CHRONOS-016-N0", "CHRONOS-016-B0", "CHRONOS-016-N1", "CHRONOS-016-N2"],
            "province": ["CHRONOS-017-A", "CHRONOS-017-P1", "CHRONOS-017-P0"],
            "extra": ["CHRONOS-017-BU", "CHRONOS-017-P2"],
        },
        "extra_capabilities": {
            "province_energy": PROVINCE_ENERGY_DELIVERY_CSV.is_file(),
            "shadow": SHADOW_INDEX_CSV.is_file() or TFT_COMPARE_JSON.is_file(),
        },
        "run_ids": {
            "delivery_national": national_meta.get("run_id"),
            "delivery_province": province_meta.get("run_id"),
            "coordination": (_read_json(COORDINATION_JSON).get("run_id")
                             if COORDINATION_JSON.is_file() else None),
        },
        "backtest_window": dict(BACKTEST_WINDOW),
        "auth_mode": auth_mode(),
        "generated_at": national_meta.get("generated_at"),
        "served_at": _now(),
        "disclaimer": "只读查询实验交付值；不替换生产链路，受限省仅参考，不用于对外承诺。",
    }


def handle(path: str, query: dict[str, list[str]] | None = None) -> tuple[int, dict[str, Any]]:
    """返回 (HTTP 状态码, JSON 载荷)。异常统一转成显式错误码，不返回 200 空值。"""
    query = query or {}
    route = path
    if route.startswith("/api/forecast/v1/"):
        route = route[len("/api"):]
    try:
        if not route.startswith("/forecast/v1/"):
            raise ApiError(404, "not_found", "未知接口路径。")
        action = route[len("/forecast/v1/"):].strip("/")
        national_rows, province_rows, national_meta, province_meta = _dataset()
        if action == "meta":
            return 200, _meta(national_meta, province_meta)
        if action == "national":
            return 200, _national(query, national_rows, national_meta)
        if action == "province":
            return 200, _province(query, province_rows, province_meta)
        if action == "province/energy":
            return 200, _province_energy(query)
        if action == "shadow":
            return 200, _shadow()
        raise ApiError(404, "not_found", "未知接口路径。")
    except ApiError as exc:
        return exc.status, {"error": exc.code, "message": exc.message}
    except Exception as exc:  # noqa: BLE001 - 接口层不泄露内部路径
        return 500, {"error": "internal_error", "message": f"读取预测交付失败：{type(exc).__name__}"}
