# -*- coding: utf-8 -*-
"""20-25 万「方盒子」SUV 事实底稿 + 判断稿生成器（确定性，无模型参与）。

任务：命题「20-25 万价格带的方盒子还有几个位置」。
本脚本只做取证、对齐口径、标缺口，不调用任何大模型。

数据源（全部只读）：
- 价格：价格权益台账 HTTP 导出 CSV（http://82.157.138.187/price/downloads）
- 参数：146 vectordb `miit.ods_pz_base_info` / `miit.ods_pz_detail_info`
- 零售销量：146 vectordb `public.new_car_monthly_sales_detail`（上险零售）
- 批发产量：146 vectordb `external_data.car_model_sales`（仅渠道先行指标）

冻结判据（执行方设定，运行前写定，不在运行后修改；理由见 docs/factsheet-method.md）：
1. 价格带：指导价区间与 [20.0, 25.0] 万元有交集。取现指导价，缺失才取原指导价。
2. 方盒子几何代理：车身结构含 SUV，且 高/宽 ≥ 0.92，且 接近角 ≥ 22°，且 离去角 ≥ 22°。
   任一项不满足 → 非方盒子；参数缺失但高/宽 ≥ 0.92 → 待人工判定。
3. 价格子段按入门价：<22.5 万 → 20-22.5 万；≥22.5 万 → 22.5-25 万。
4. 尺寸段按车长：<4700 紧凑；4700-4900 中型；≥4900 中大型。
5. 动力段：纯电 / 插混（插混+增程）/ 燃油（汽油+柴油+HEV）。
6. 座位段：5 座 / 6-7 座。
7. 「空位」定义：同一（价格子段 × 尺寸段 × 座位段）内，有非方盒子 SUV 零售销量 > 0，
   但没有方盒子车系在售，记为有需求验证的空位。
8. 销量证据：上险零售完整口径截至 2026-05；2026-06 起用 xl16888 第三方推定零售补到库内最新月，
   逐车标口径断点，跨断点不求和、不算环比；批发 2026-10 只作渠道先行指标，不当销量口径。

用法：
    python -m utils.factsheet_builder --out outputs/factsheet/20261207-boxy-suv/run1
复现：同一脚本连跑两次，比较 factsheet.csv / factsheet_long.csv / gaps.md 的 SHA256。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd
import psycopg2.extras

from integrations import price_monitor as pm
from tools.miit_tools import MiitService

# ---------------------------------------------------------------- 冻结判据
PRICE_LO, PRICE_HI = 20.0, 25.0
BOXY_HW_MIN = 0.92
BOXY_APPROACH_MIN = 22.0
BOXY_DEPARTURE_MIN = 22.0
SIZE_BANDS = [(0, 4700, "紧凑(<4700)"), (4700, 4900, "中型(4700-4900)"), (4900, 99999, "中大型(>=4900)")]
POWERTRAIN_CLASS = {
    "纯电动": "纯电", "纯电": "纯电",
    "插电式混合动力": "插混", "插混": "插混", "增程式": "插混", "增程": "插混",
    "汽油": "燃油", "柴油": "燃油", "燃油": "燃油",
    "汽油+48V轻混系统": "燃油", "油电混合": "燃油",
}
SALES_MONTH = (2026, 5)
WS_MONTH = "2026-10"
PRICE_BAND_LABEL = "20-25万"
# 明细表 2026-06 起仅国产、进口缺失，完整口径止于 2026-05；
# 2026-06 起由 xl16888 第三方推定零售补足（口径断点，跨断点不求和/不算环比）。
DETAIL_CUTOFF_MONTH = "2026-05"
SALES_DETAIL_TABLE = "public.new_car_monthly_sales_detail"
SALES_XL_TABLE = "external_data.xl16888_model_sales_monthly"
XL_CALIBER_BREAK_MONTH = "2026-06"

# 名称对齐（执行方设定的显式别名，只处理同车系不同写法；不改判据）
ALIASES = {
    "福特智趣烈马": "智趣烈马",
    "智趣烈马": "智趣烈马",
    "上汽大通领地": "领地",
    "领地": "领地",
    "坦克300l": "坦克300L新能源",
    "坦克300l新能源": "坦克300L新能源",
    "坦克300新能源": "坦克300",
    "坦克300hi4t": "坦克300",
    "坦克300hi4z": "坦克300",
    "坦克300汽油版": "坦克300",
    "坦克300柴油版": "坦克300",
    "全新坦克400": "坦克400",
    "坦克400新能源": "坦克400",
    "哈弗猛龙": "哈弗猛龙新能源",
    "哈弗猛龙phev": "哈弗猛龙新能源",
    "长城猛龙plus": "长城猛龙 PLUS",
    "哈弗猛龙plus": "长城猛龙 PLUS",
    "哈弗猛龙plus七座版": "长城猛龙 PLUS",
    "捷途旅行者": "捷途旅行者",
    "旅行者": "捷途旅行者",
    "旅行者c-dm": "捷途旅行者C-DM",
    "北京越野bj40": "北京越野BJ40",
    "bj40": "北京越野BJ40",
    "北京40": "北京越野BJ40",
    "北京越野bj60": "北京越野BJ60",
    "北京60": "北京越野BJ60",
}

NUM_WAN = re.compile(r"(\d+(?:\.\d+)?)\s*(?:[-~—至]\s*(\d+(?:\.\d+)?))?\s*万")
NUM_ANY = re.compile(r"\d+(?:\.\d+)?")
BOX_NAME_HINTS = (
    "坦克", "猛龙", "旅行者", "山海T", "BJ", "豹", "钛7", "212", "烈马", "H10",
    "G318", "领地", "大狗", "iCAR",
)


def norm(text: Any) -> str:
    return re.sub(r"[\s\-_/·（）()【】\[\]、,，.]+", "", str(text or "")).lower()


def sha10(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10].upper()


def receipt(prefix: str, key: str) -> str:
    return f"RCPT-{prefix}-{sha10(key)}"


def parse_price(text: Any) -> tuple[float, float] | None:
    """只认“数字+万”，避免 230km、5座 之类被当成价格。"""
    if not isinstance(text, str):
        return None
    vals: list[float] = []
    for first, second in NUM_WAN.findall(text.replace(",", "")):
        vals.append(float(first))
        if second:
            vals.append(float(second))
    vals = [v for v in vals if 1.0 <= v <= 300.0]
    return (min(vals), max(vals)) if vals else None


def num(value: Any) -> float | None:
    match = NUM_ANY.search(str(value or "").replace(",", ""))
    return float(match.group(0)) if match else None


def size_band(length: float | None) -> str:
    if not length:
        return "尺寸未知"
    for lo, hi, label in SIZE_BANDS:
        if lo <= length < hi:
            return label
    return "中大型(>=4900)"


def price_subband(lo: float | None, hi: float | None) -> str:
    if lo is None or hi is None:
        return "价格未知"
    if hi < PRICE_LO:
        return "低于20万"
    if lo > PRICE_HI:
        return "高于25万"
    entry = max(lo, PRICE_LO)
    return "20-22.5万" if entry < 22.5 else "22.5-25万"


def seat_band(seats: float | None) -> str:
    if not seats:
        return "座位未知"
    return "5座" if seats <= 5 else "6-7座"


class Metrics:
    def __init__(self) -> None:
        self.db_queries = 0
        self.http_calls = 0
        self.receipts: set[str] = set()

    def add_receipt(self, value: str) -> str:
        if value:
            self.receipts.add(value)
        return value


def download_price_ledger(cache: Path, m: Metrics) -> tuple[Path, str, str]:
    """下载最新台账 CSV；失败时用缓存并如实标记。返回 (路径, 下载时间, 状态)。"""
    try:
        listing = pm.downloads()          # HTTP 1 次
        m.http_calls += 1
        latest = next((x for x in listing if str(x.get("type")).upper() == "CSV"), None)
        if not latest:
            raise RuntimeError("下载清单里没有 CSV")
        dest = pm.download(latest["name"], cache)   # HTTP 1 次
        m.http_calls += 1
        return Path(dest["path"]), latest["generated_at"], "downloaded"
    except Exception as exc:  # noqa: BLE001 如实降级到缓存
        if cache.exists():
            return cache, "cache", f"download_failed:{type(exc).__name__}"
        raise


def load_price_rows(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8-sig", dtype=str)
    df["_d"] = pd.to_datetime(df["监测目标日期"], errors="coerce")
    df = df[df["_d"].notna()].sort_values("_d")
    return df


def latest_priced_rows(df: pd.DataFrame) -> list[dict[str, Any]]:
    """每个原始车型名取最近一条有可解析价格的记录。"""
    rows: list[dict[str, Any]] = []
    for (brand, model), grp in df.groupby(["车企/品牌", "车型"]):
        picked = None
        for _, row in grp.iloc[::-1].iterrows():
            cur = parse_price(row.get("现指导价"))
            orig = parse_price(row.get("原指导价"))
            pr = cur or orig
            if pr:
                picked = (row, pr, bool(cur), bool(orig))
                break
        if not picked:
            continue
        row, pr, has_cur, has_orig = picked
        rid = str(row.get("记录编号") or "") or f"{brand}|{model}|{row.get('监测目标日期')}"
        rows.append({
            "brand": str(brand or ""),
            "model_raw": str(model or ""),
            "price_lo": pr[0],
            "price_hi": pr[1],
            "price_text_current": str(row.get("现指导价") or "") if has_cur else "",
            "price_text_original": str(row.get("原指导价") or "") if has_orig else "",
            "price_as_of": str(row.get("监测目标日期") or ""),
            "price_power": str(row.get("动力类型") or ""),
            "price_record_id": rid,
            "price_receipt": receipt("PRICE", rid),
            "price_source_url": str(row.get("信息来源链接") or ""),
        })
    return rows


def miit_catalog(conn, m: Metrics) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """返回 (model_name -> 最新款型+参数, model_name -> 公告款型数)。"""
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        "SELECT DISTINCT ON (model_name) model_name, car_id, type_name, batch_no, create_time "
        "FROM miit.ods_pz_base_info ORDER BY model_name, create_time DESC"
    )
    bases = [dict(r) for r in cur.fetchall()]
    m.db_queries += 1
    cur.execute("SELECT model_name, count(*) AS n FROM miit.ods_pz_base_info GROUP BY 1")
    trim_counts = {r["model_name"]: int(r["n"]) for r in cur.fetchall()}
    m.db_queries += 1
    keys = ["车身结构", "座位数(个)", "长度(mm)", "宽度(mm)", "高度(mm)", "轴距(mm)",
            "长*宽*高(mm)", "能源类型", "驱动方式", "接近角(°)", "离去角(°)",
            "最小离地间隙(mm)", "满载最小离地间隙(mm)", "空载最小离地间隙(mm)",
            "CLTC纯电续航里程(km)", "WLTC纯电续航里程(km)", "NEDC纯电续航里程(km)",
            "辅助驾驶系统", "辅助驾驶芯片", "芯片总算力", "激光雷达数量",
            "毫米波雷达数量", "摄像头数量"]
    cur.execute(
        "SELECT car_id, pz_name, pz_value FROM miit.ods_pz_detail_info "
        "WHERE car_id = ANY(%s) AND pz_name = ANY(%s)",
        ([b["car_id"] for b in bases], keys),
    )
    params: dict[str, dict[str, str]] = {}
    for r in cur.fetchall():
        params.setdefault(r["car_id"], {})[r["pz_name"]] = r["pz_value"]
    m.db_queries += 1
    # 车系内全部公告款型的长度/座位范围（用于标注多款型差异，不改变判据）
    cur.execute(
        "SELECT b.model_name, d.pz_name, d.pz_value FROM miit.ods_pz_base_info b "
        "JOIN miit.ods_pz_detail_info d ON d.car_id = b.car_id "
        "WHERE d.pz_name IN ('长度(mm)', '座位数(个)')"
    )
    spread: dict[str, dict[str, set]] = {}
    for r in cur.fetchall():
        bucket = spread.setdefault(r["model_name"], {"len": set(), "seats": set()})
        val = num(r["pz_value"])
        if val is None:
            continue
        bucket["len" if r["pz_name"] == "长度(mm)" else "seats"].add(val)
    m.db_queries += 1
    out: dict[str, dict[str, Any]] = {}
    for b in bases:
        p = params.get(b["car_id"], {})
        dims = [num(x) for x in re.findall(r"\d+(?:\.\d+)?", str(p.get("长*宽*高(mm)") or ""))]
        length = num(p.get("长度(mm)")) or (dims[0] if len(dims) > 0 else None)
        width = num(p.get("宽度(mm)")) or (dims[1] if len(dims) > 1 else None)
        height = num(p.get("高度(mm)")) or (dims[2] if len(dims) > 2 else None)
        out[b["model_name"]] = {
            "car_id": b["car_id"],
            "type_name": b["type_name"],
            "batch": b["batch_no"],
            "as_of": str(b["create_time"])[:10],
            "body": p.get("车身结构"),
            "seats": num(p.get("座位数(个)")),
            "length": length,
            "width": width,
            "height": height,
            "wheelbase": num(p.get("轴距(mm)")),
            "energy": p.get("能源类型"),
            "drive": p.get("驱动方式"),
            "approach": num(p.get("接近角(°)")),
            "departure": num(p.get("离去角(°)")),
            "clearance": (num(p.get("最小离地间隙(mm)")) or num(p.get("满载最小离地间隙(mm)"))
                          or num(p.get("空载最小离地间隙(mm)"))),
            "cltc": num(p.get("CLTC纯电续航里程(km)")),
            "wltc": num(p.get("WLTC纯电续航里程(km)")),
            "nedc": num(p.get("NEDC纯电续航里程(km)")),
            "adas_system": p.get("辅助驾驶系统"),
            "adas_chip": p.get("辅助驾驶芯片"),
            "tops": p.get("芯片总算力"),
            "lidar": p.get("激光雷达数量"),
            "mmwave": p.get("毫米波雷达数量"),
            "camera": p.get("摄像头数量"),
            "trim_count": trim_counts.get(b["model_name"], 0),
            "length_min": min(spread.get(b["model_name"], {}).get("len") or {length}) if length else None,
            "length_max": max(spread.get(b["model_name"], {}).get("len") or {length}) if length else None,
            "seats_values": sorted(spread.get(b["model_name"], {}).get("seats") or set()),
            "receipt": receipt("MIIT", f"{b['model_name']}|{b['car_id']}|{b['batch_no']}"),
        }
    return out, trim_counts


def sales_coverage(conn, m: Metrics) -> dict[str, Any]:
    """读两表实际覆盖：明细完整口径截止月 + xl16888 最新月 + 应到最新月。"""
    cur = conn.cursor()
    cur.execute(f"SELECT max(make_date(year, month, 1)) FROM {SALES_DETAIL_TABLE}")
    row = cur.fetchone()
    detail_max = str(row[0])[:7] if row and row[0] else ""
    m.db_queries += 1
    cur.execute(f"SELECT max(period) FROM {SALES_XL_TABLE}")
    row = cur.fetchone()
    xl_latest = str(row[0])[:7] if row and row[0] else ""
    m.db_queries += 1
    detail_complete = min(detail_max, DETAIL_CUTOFF_MONTH) if detail_max else ""
    latest = max(x for x in (detail_complete, xl_latest) if x)
    return {
        "detail_latest_raw": detail_max,
        "detail_latest_complete": detail_complete,
        "xl_latest": xl_latest,
        "latest": latest,
        "caliber_break_month": XL_CALIBER_BREAK_MONTH if xl_latest >= XL_CALIBER_BREAK_MONTH else "",
    }


def load_xl_latest(conn, m: Metrics) -> dict[str, dict[str, Any]]:
    """xl16888 每车型最新月与销量（只取 2026-06 起的补充段）。"""
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        f"SELECT model_name, period, sales_volume, import_batch FROM {SALES_XL_TABLE} "
        "WHERE period > %s",
        (DETAIL_CUTOFF_MONTH,),
    )
    out: dict[str, dict[str, Any]] = {}
    for r in cur.fetchall():
        month = str(r["period"])[:7]
        key = norm(r["model_name"])
        if not key:
            continue
        if key not in out or month > out[key]["month"]:
            out[key] = {"month": month, "volume": int(r["sales_volume"] or 0),
                        "batch": str(r["import_batch"] or "")}
    m.db_queries += 1
    return out


def match_xl(name: str, miit_name: str, raw_names: list[str],
             xl_latest: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """xl16888 车型名匹配：先精确归一，再车系名前后包含，取最长命中。"""
    keys = [norm(name), norm(miit_name), norm(ALIASES.get(norm(name), ""))]
    keys += [norm(x) for x in raw_names]
    keys = [k for k in keys if k]
    for key in keys:
        if key in xl_latest:
            return xl_latest[key]
    best: tuple[int, dict[str, Any]] | None = None
    for key in keys:
        for xl_key, value in xl_latest.items():
            if len(key) >= 2 and len(xl_key) >= 2 and (key in xl_key or xl_key in key):
                if best is None or len(xl_key) > best[0]:
                    best = (len(xl_key), value)
    return best[1] if best else None


def load_sales(conn, m: Metrics) -> tuple[pd.DataFrame, dict[str, dict[str, Any]]]:
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        "SELECT model, body_type, price_band, model_level, energy_type, sum(sales_volume) AS v, "
        "max(import_batch) AS batch FROM public.new_car_monthly_sales_detail "
        "WHERE year=%s AND month=%s GROUP BY 1,2,3,4,5",
        SALES_MONTH,
    )
    df = pd.DataFrame([dict(r) for r in cur.fetchall()])
    m.db_queries += 1
    if df.empty:
        return df, {}
    df["v"] = pd.to_numeric(df["v"], errors="coerce").fillna(0)
    totals = df.groupby("model", as_index=False)["v"].sum().sort_values("v", ascending=False)
    totals["rank_all"] = range(1, len(totals) + 1)
    suv = totals.merge(
        df[df["body_type"] == "SUV"].groupby("model", as_index=False)["v"].sum(),
        on="model", how="inner", suffixes=("", "_suv"),
    ).sort_values("v_suv", ascending=False)
    suv["rank_suv"] = range(1, len(suv) + 1)
    rank_all = dict(zip(totals["model"], totals["rank_all"]))
    rank_suv = dict(zip(suv["model"], suv["rank_suv"]))
    band = df[df["price_band"] == PRICE_BAND_LABEL].groupby("model", as_index=False)["v"].sum()
    band_suv = df[(df["price_band"] == PRICE_BAND_LABEL) & (df["body_type"] == "SUV")].groupby(
        "model", as_index=False)["v"].sum().sort_values("v", ascending=False)
    band_suv["rank_band_suv"] = range(1, len(band_suv) + 1)
    band_map = dict(zip(band["model"], band["v"]))
    rank_band_map = dict(zip(band_suv["model"], band_suv["rank_band_suv"]))
    out: dict[str, dict[str, Any]] = {}
    for model, grp in df.groupby("model"):
        total = float(grp["v"].sum())
        out[str(model)] = {
            "volume": int(round(total)),
            "volume_band": int(round(float(band_map.get(model, 0)))),
            "rank_all": int(rank_all.get(model, 0)),
            "rank_suv": int(rank_suv.get(model, 0)),
            "rank_band_suv": int(rank_band_map.get(model, 0)),
            "body_types": "/".join(sorted({str(x) for x in grp["body_type"].dropna()})),
            "price_bands": "/".join(sorted({str(x) for x in grp["price_band"].dropna()})),
            "levels": "/".join(sorted({str(x) for x in grp["model_level"].dropna()})),
            "energies": "/".join(sorted({str(x) for x in grp["energy_type"].dropna()})),
            "batch": str(grp["batch"].dropna().max() or ""),
        }
    return df, out


def load_wholesale(conn, m: Metrics) -> dict[str, dict[str, Any]]:
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(
        "SELECT model_name, sum(sales_units) AS v, max(run_id) AS run_id, max(caliber) AS caliber "
        "FROM external_data.car_model_sales WHERE period=%s GROUP BY 1",
        (WS_MONTH,),
    )
    m.db_queries += 1
    out = {}
    for r in cur.fetchall():
        out[norm(r["model_name"])] = {
            "name": r["model_name"], "volume": int(round(float(r["v"] or 0))),
            "run_id": str(r["run_id"] or ""), "caliber": str(r["caliber"] or ""),
        }
    return out


def match_miit(raw: str, miit_names: list[str], norm_map: dict[str, str]) -> str | None:
    key = norm(raw)
    if key in ALIASES and ALIASES[key] in norm_map.values():
        return ALIASES[key]
    if key in norm_map:
        return norm_map[key]
    # 最长公告名被包含
    for nk, name in sorted(norm_map.items(), key=lambda x: -len(x[0])):
        if len(nk) >= 2 and nk in key:
            return name
    # 无公告对应时，按显式别名归并同车系不同写法
    if key in ALIASES:
        return ALIASES[key]
    return None


def build_run(out_dir: Path) -> dict[str, Any]:
    started = time.time()
    t0 = time.time()
    m = Metrics()
    out_dir.mkdir(parents=True, exist_ok=True)
    timing: dict[str, float] = {}

    cache = ROOT / "data/price_ledger_cache/price_ledger.csv"
    cache.parent.mkdir(parents=True, exist_ok=True)
    ledger_path, ledger_generated, ledger_status = download_price_ledger(cache, m)
    timing["download_price_s"] = round(time.time() - t0, 3)

    t = time.time()
    ledger = load_price_rows(ledger_path)
    price_rows = latest_priced_rows(ledger)
    timing["parse_price_s"] = round(time.time() - t, 3)

    t = time.time()
    svc = MiitService()
    conn = svc._connect()
    try:
        miit, trim_counts = miit_catalog(conn, m)
        coverage = sales_coverage(conn, m)
        xl_latest = load_xl_latest(conn, m)
        sales_df, sales = load_sales(conn, m)
        wholesale = load_wholesale(conn, m)
    finally:
        conn.close()
    timing["db_s"] = round(time.time() - t, 3)

    miit_names = sorted(miit.keys())
    norm_map = {norm(n): n for n in miit_names}
    sales_by_miit: dict[str, dict[str, Any]] = {}
    for model_name, info in sales.items():
        target = match_miit(model_name, miit_names, norm_map)
        if target and target not in sales_by_miit:
            sales_by_miit[target] = info

    # 价格行 -> MIIT/系列
    series: dict[str, dict[str, Any]] = {}
    for row in price_rows:
        target = match_miit(row["model_raw"], miit_names, norm_map)
        series_key = target or row["model_raw"]
        item = series.setdefault(series_key, {
            "series": series_key, "brand": row["brand"], "miit_name": target,            "price_lo": row["price_lo"], "price_hi": row["price_hi"],
            "price_texts": [], "price_powers": set(), "price_as_of": "",
            "price_receipts": [], "price_records": [], "price_urls": [],
            "price_raw_models": [],
        })
        item["price_lo"] = min(item["price_lo"], row["price_lo"])
        item["price_hi"] = max(item["price_hi"], row["price_hi"])
        item["price_as_of"] = max(item["price_as_of"], row["price_as_of"])
        item["price_powers"].add(row["price_power"])
        item["price_raw_models"].append(row["model_raw"])
        for field, val in (("price_texts", row["price_text_current"] or row["price_text_original"]),
                           ("price_receipts", row["price_receipt"]),
                           ("price_records", row["price_record_id"]),
                           ("price_urls", row["price_source_url"])):
            if val and val not in item[field]:
                item[field].append(val)

    # 销量候选（2026-05 价格段=20-25万 且 SUV）
    sales_band_suv = {
        model for model, info in sales.items()
        if "SUV" in info["body_types"] and PRICE_BAND_LABEL in info["price_bands"]
    }
    sales_band_keys = {match_miit(x, miit_names, norm_map) or x for x in sales_band_suv}

    # 合并候选：价格重叠 OR 销量表价格段在 20-25 万的 SUV
    candidates: list[dict[str, Any]] = []
    seen_series: set[str] = set()
    seen_unmatched: set[str] = set()
    for key, item in series.items():
        overlap = item["price_hi"] >= PRICE_LO and item["price_lo"] <= PRICE_HI
        in_sales_band = (key in sales_band_keys or key in sales_band_suv
                         or any(x in sales_band_suv or x in sales_band_keys for x in item["price_raw_models"]))
        if not (overlap or in_sales_band):
            continue
        if item["miit_name"] is None:
            dk = norm(key)
            if dk in seen_unmatched:
                continue
            seen_unmatched.add(dk)
        seen_series.add(key)
        candidates.append(item)
    # 销量表里有、价格台账没匹配到的车系
    for model in sorted(sales_band_suv):
        target = match_miit(model, miit_names, norm_map)
        key = target or model
        if key in seen_series:
            continue
        seen_series.add(key)
        candidates.append({
            "series": key, "brand": "", "miit_name": target,
            "price_lo": None, "price_hi": None, "price_texts": [], "price_powers": set(),
            "price_as_of": "", "price_receipts": [], "price_records": [], "price_urls": [],
            "price_raw_models": [model], "_sales_only": True,
        })

    rows: list[dict[str, Any]] = []
    long_rows: list[dict[str, Any]] = []
    for item in candidates:
        name = item["series"]
        mit = miit.get(item["miit_name"]) if item["miit_name"] else None
        sale = sales.get(name) or sales_by_miit.get(name) or sales.get(item["miit_name"] or "") or None
        if sale is None:
            for raw in item["price_raw_models"]:
                if raw in sales:
                    sale = sales[raw]
                    break
        ws = wholesale.get(norm(name)) or wholesale.get(norm(item["miit_name"] or ""))
        if ws is None:
            for raw in item["price_raw_models"]:
                ws = wholesale.get(norm(raw))
                if ws:
                    break

        body = (mit or {}).get("body") or (sale or {}).get("body_types") or ""
        is_suv = "SUV" in str(body)
        if mit is not None and body and not is_suv:
            continue
        if mit is None and not is_suv and not any(h in str(name) for h in BOX_NAME_HINTS):
            continue
        length = (mit or {}).get("length")            # 最新款型代表值
        length_entry = (mit or {}).get("length_min") or length  # 入门款长度，用于尺寸段
        width = (mit or {}).get("width")
        height = (mit or {}).get("height")
        hw = (height / width) if height and width else None
        approach = (mit or {}).get("approach")
        departure = (mit or {}).get("departure")
        seats = (mit or {}).get("seats")
        seat_values = (mit or {}).get("seats_values") or ([seats] if seats else [])
        energy_miit = (mit or {}).get("energy") or ""
        energy_price = "/".join(sorted(x for x in item["price_powers"] if x and x != "nan"))
        energy_class = {POWERTRAIN_CLASS.get(x.strip()) for x in (energy_miit + "/" + energy_price).split("/") if x.strip()}
        energy_class.discard(None)
        if not energy_class and (sale or {}).get("energies"):
            for x in str(sale["energies"]).split("/"):
                c = POWERTRAIN_CLASS.get(x)
                if c:
                    energy_class.add(c)

        # 方盒子判定
        boxy_flag, boxy_reason = "AUTO_NOT_BOXY", ""
        if mit is None:
            boxy_flag, boxy_reason = "MANUAL_REVIEW", "无工信部公告参数，无法计算几何代理"
        elif not body or "SUV" not in str(body):
            boxy_flag, boxy_reason = "AUTO_NOT_BOXY", f"车身结构={body}"
        elif hw is None or approach is None or departure is None:
            boxy_flag = "MANUAL_REVIEW" if (hw and hw >= BOXY_HW_MIN) else "AUTO_NOT_BOXY"
            boxy_reason = f"参数缺失：高/宽={hw}，接近角={approach}，离去角={departure}"
        elif hw >= BOXY_HW_MIN and approach >= BOXY_APPROACH_MIN and departure >= BOXY_DEPARTURE_MIN:
            boxy_flag, boxy_reason = "AUTO_BOXY", f"高/宽={hw:.3f}≥{BOXY_HW_MIN}，接近角{approach:g}≥22，离去角{departure:g}≥22"
        else:
            boxy_flag, boxy_reason = "AUTO_NOT_BOXY", f"高/宽={hw:.3f}，接近角={approach}，离去角={departure}"

        price_text = "；".join(item["price_texts"][:3])
        xl_hit = match_xl(name, item["miit_name"] or "", item["price_raw_models"], xl_latest)
        detail_month = coverage["detail_latest_complete"]
        latest_month = (xl_hit or {}).get("month") or (detail_month if sale else "")
        latest_volume = ((xl_hit or {}).get("volume") if xl_hit
                         else ((sale or {}).get("volume") if sale else None))
        gaps: list[str] = []
        if item["price_lo"] is None:
            gaps.append("GAP-PRICE-NONE")
        elif not (item["price_hi"] >= PRICE_LO and item["price_lo"] <= PRICE_HI):
            gaps.append("GAP-PRICE-INCOMPLETE")
        if item["price_as_of"] and item["price_as_of"] < "2026-09-01":
            gaps.append("GAP-PRICE-STALE")
        if mit is None:
            gaps.append("GAP-MIIT-NAME")
        else:
            if not body:
                gaps.append("GAP-MIIT-BODY")
            if not length or not width or not height:
                gaps.append("GAP-MIIT-DIM")
            if approach is None or departure is None:
                gaps.append("GAP-MIIT-ANGLE")
            if not (mit or {}).get("clearance"):
                gaps.append("GAP-CLEARANCE")
            if len(str((mit or {}).get("adas_chip") or "")) == 0:
                gaps.append("GAP-ADAS-HW")
        if sale is None and xl_hit is None:
            gaps.append("GAP-SALES-NONE")
        # 时效按「该实体库内最新月 vs 应到最新月」判定，不再无条件写死落后。
        if latest_month and latest_month < coverage["latest"]:
            gaps.append("GAP-SALES-STALE")
        if ws is None:
            gaps.append("GAP-WHOLESALE-NONE")
        gaps.append("GAP-TRIM-INSALE")  # 公告款型数 ≠ 在售款型数
        if "七座" in price_text and seats and seats < 7:
            gaps.append("GAP-SEAT-CONFLICT")
        if boxy_flag == "MANUAL_REVIEW":
            gaps.append("GAP-SHAPE-MANUAL")

        sales_batch = (sale or {}).get("batch") or ""
        row = {
            "series": name,
            "brand": item["brand"] or "",
            "miit_name": item["miit_name"] or "",
            "price_lo_wan": item["price_lo"],
            "price_hi_wan": item["price_hi"],
            "price_text": price_text,
            "price_as_of": item["price_as_of"],
            "price_receipt": item["price_receipts"][0] if item["price_receipts"] else "",
            "price_receipts_all": ";".join(item["price_receipts"][:3]),
            "price_source": "价格权益台账 /price/downloads",
            "price_tier": "P1-价格台账",
            "price_subband": price_subband(item["price_lo"], item["price_hi"]),
            "trim_count_miit": (mit or {}).get("trim_count", 0),
            "miit_type": (mit or {}).get("type_name", ""),
            "miit_as_of": (mit or {}).get("as_of", ""),
            "miit_receipt": (mit or {}).get("receipt", ""),
            "miit_tier": "P0-工信部公告",
            "body_structure": body,
            "seats": seats,
            "seats_band": seat_band(seats),
            "length_mm": length,
            "length_entry_mm": length_entry,
            "length_min_mm": (mit or {}).get("length_min"),
            "length_max_mm": (mit or {}).get("length_max"),
            "width_mm": width,
            "height_mm": height,
            "wheelbase_mm": (mit or {}).get("wheelbase"),
            "height_width_ratio": round(hw, 4) if hw else None,
            "approach_deg": approach,
            "departure_deg": departure,
            "ground_clearance_mm": (mit or {}).get("clearance"),
            "size_band": size_band(length_entry),
            "seats_values": "/".join(str(int(x)) for x in seat_values),
            "energy_miit": energy_miit,
            "energy_price": energy_price,
            "powertrain_class": "/".join(sorted(energy_class)) if energy_class else "",
            "drive": (mit or {}).get("drive", ""),
            "range_cltc_km": (mit or {}).get("cltc"),
            "range_wltc_km": (mit or {}).get("wltc"),
            "range_nedc_km": (mit or {}).get("nedc"),
            "adas_system": (mit or {}).get("adas_system", ""),
            "adas_chip": (mit or {}).get("adas_chip", ""),
            "adas_tops": (mit or {}).get("tops", ""),
            "lidar_count": (mit or {}).get("lidar", ""),
            "mmwave_count": (mit or {}).get("mmwave", ""),
            "camera_count": (mit or {}).get("camera", ""),
            "sales_month": f"{SALES_MONTH[0]}-{SALES_MONTH[1]:02d}",
            "sales_volume": (sale or {}).get("volume"),
            "sales_volume_20_25": (sale or {}).get("volume_band"),
            "sales_rank_all": (sale or {}).get("rank_all"),
            "sales_rank_suv": (sale or {}).get("rank_suv"),
            "sales_rank_band_suv": (sale or {}).get("rank_band_suv"),
            "sales_price_band": (sale or {}).get("price_bands", ""),
            "sales_level": (sale or {}).get("levels", ""),
            "sales_energies": (sale or {}).get("energies", ""),
            "sales_receipt": receipt("SALES", f"{name}|{SALES_MONTH[0]}-{SALES_MONTH[1]:02d}|{sales_batch}") if sale else "",
            "sales_tier": "P0-上险零售",
            "sales_latest_month": latest_month,
            "sales_latest_volume": latest_volume,
            "sales_latest_source": ((xl_hit or {}).get("source") if xl_hit else
                                     ("detail" if sale else "")),
            "sales_latest_receipt": (
                receipt("SALESXL", f"{name}|{(xl_hit or {}).get('month','')}|{(xl_hit or {}).get('batch','')}")
                if xl_hit else ""),
            "sales_caliber_break": bool(xl_hit),
            "sales_expected_month": coverage["latest"],
            "wholesale_month": WS_MONTH,
            "wholesale_volume": (ws or {}).get("volume"),
            "wholesale_caliber": (ws or {}).get("caliber", "") if ws else "",
            "wholesale_receipt": receipt("WS", f"{name}|{WS_MONTH}|{(ws or {}).get('run_id','')}") if ws else "",
            "wholesale_tier": "P1-批发(仅渠道先行指标)",
            "boxy_flag": boxy_flag,
            "boxy_reason": boxy_reason,
            "boxy_name_hint": any(h in str(name) for h in BOX_NAME_HINTS),
            "gap_codes": ";".join(gaps),
            "price_vs_sales_band": (
                "一致" if item["price_lo"] is not None and sale and PRICE_BAND_LABEL in str(sale["price_bands"])
                else ("不一致" if item["price_lo"] is not None and sale else "无法比对")
            ),
        }
        rows.append(row)

        # 长表：每个指标一行，带自己的回执/时点/层级/缺口
        metric_specs = [
            ("price_lo_wan", item["price_lo"], "万元", item["price_receipts"][0] if item["price_receipts"] else "",
             item["price_as_of"], "P1-价格台账", "GAP-PRICE-NONE" if item["price_lo"] is None else ""),
            ("price_hi_wan", item["price_hi"], "万元", item["price_receipts"][0] if item["price_receipts"] else "",
             item["price_as_of"], "P1-价格台账", "GAP-PRICE-NONE" if item["price_hi"] is None else ""),
            ("trim_count_miit", (mit or {}).get("trim_count", 0), "款", (mit or {}).get("receipt", ""),
             (mit or {}).get("as_of", ""), "P0-工信部公告", "GAP-TRIM-INSALE"),
            ("length_mm", length, "mm", (mit or {}).get("receipt", ""), (mit or {}).get("as_of", ""),
             "P0-工信部公告", "GAP-MIIT-DIM" if not length else ""),
            ("width_mm", width, "mm", (mit or {}).get("receipt", ""), (mit or {}).get("as_of", ""),
             "P0-工信部公告", "GAP-MIIT-DIM" if not width else ""),
            ("height_mm", height, "mm", (mit or {}).get("receipt", ""), (mit or {}).get("as_of", ""),
             "P0-工信部公告", "GAP-MIIT-DIM" if not height else ""),
            ("wheelbase_mm", (mit or {}).get("wheelbase"), "mm", (mit or {}).get("receipt", ""),
             (mit or {}).get("as_of", ""), "P0-工信部公告", ""),
            ("seats", seats, "个", (mit or {}).get("receipt", ""), (mit or {}).get("as_of", ""),
             "P0-工信部公告", ""),
            ("body_structure", body, "", (mit or {}).get("receipt", ""), (mit or {}).get("as_of", ""),
             "P0-工信部公告", "GAP-MIIT-BODY" if not body else ""),
            ("energy_type", energy_miit, "", (mit or {}).get("receipt", ""), (mit or {}).get("as_of", ""),
             "P0-工信部公告", ""),
            ("approach_deg", approach, "°", (mit or {}).get("receipt", ""), (mit or {}).get("as_of", ""),
             "P0-工信部公告", "GAP-MIIT-ANGLE" if approach is None else ""),
            ("departure_deg", departure, "°", (mit or {}).get("receipt", ""), (mit or {}).get("as_of", ""),
             "P0-工信部公告", "GAP-MIIT-ANGLE" if departure is None else ""),
            ("ground_clearance_mm", (mit or {}).get("clearance"), "mm", (mit or {}).get("receipt", ""),
             (mit or {}).get("as_of", ""), "P0-工信部公告", "GAP-CLEARANCE" if not (mit or {}).get("clearance") else ""),
            ("range_cltc_km", (mit or {}).get("cltc"), "km", (mit or {}).get("receipt", ""),
             (mit or {}).get("as_of", ""), "P0-工信部公告", ""),
            ("adas_chip", (mit or {}).get("adas_chip", ""), "", (mit or {}).get("receipt", ""),
             (mit or {}).get("as_of", ""), "P0-工信部公告", "GAP-ADAS-HW" if not (mit or {}).get("adas_chip") else ""),
            ("lidar_count", (mit or {}).get("lidar", ""), "个", (mit or {}).get("receipt", ""),
             (mit or {}).get("as_of", ""), "P0-工信部公告", ""),
            ("sales_volume", (sale or {}).get("volume"), "辆", receipt("SALES", f"{name}|{SALES_MONTH[0]}-{SALES_MONTH[1]:02d}|{sales_batch}") if sale else "",
             f"{SALES_MONTH[0]}-{SALES_MONTH[1]:02d}", "P0-上险零售", "GAP-SALES-NONE" if not sale else ""),
            ("sales_volume_20_25", (sale or {}).get("volume_band"), "辆", receipt("SALES", f"{name}|{SALES_MONTH[0]}-{SALES_MONTH[1]:02d}|{sales_batch}") if sale else "",
             f"{SALES_MONTH[0]}-{SALES_MONTH[1]:02d}", "P0-上险零售", "GAP-SALES-NONE" if not sale else ""),
            ("sales_rank_suv", (sale or {}).get("rank_suv"), "名", receipt("SALES", f"{name}|{SALES_MONTH[0]}-{SALES_MONTH[1]:02d}|{sales_batch}") if sale else "",
             f"{SALES_MONTH[0]}-{SALES_MONTH[1]:02d}", "P0-上险零售", "GAP-SALES-NONE" if not sale else ""),
            ("sales_volume_latest", latest_volume, "辆",
             receipt("SALESXL", f"{name}|{(xl_hit or {}).get('month','')}|{(xl_hit or {}).get('batch','')}") if xl_hit else (
                 receipt("SALES", f"{name}|{SALES_MONTH[0]}-{SALES_MONTH[1]:02d}|{sales_batch}") if sale else ""),
             latest_month, "P1-第三方推定零售" if xl_hit else "P0-上险零售",
             "GAP-SALES-NONE" if not latest_month else ("GAP-SALES-STALE" if latest_month < coverage["latest"] else "")),
            ("wholesale_volume", (ws or {}).get("volume"), "辆", receipt("WS", f"{name}|{WS_MONTH}|{(ws or {}).get('run_id','')}") if ws else "",
             WS_MONTH, "P1-批发(仅渠道先行指标)", "GAP-WHOLESALE-NONE" if not ws else ""),
        ]
        for metric, value, unit, rcpt, as_of, tier, gap in metric_specs:
            if rcpt:
                m.add_receipt(rcpt)
            long_rows.append({
                "series": name, "metric": metric, "value": value, "unit": unit,
                "receipt_id": rcpt, "as_of": as_of, "source_tier": tier, "gap_code": gap,
            })

    for r in rows:
        for key in ("price_receipt", "miit_receipt", "sales_receipt", "wholesale_receipt"):
            if r.get(key):
                m.add_receipt(r[key])

    # 输出宽表
    wide_cols = list(rows[0].keys()) if rows else []
    write_csv(out_dir / "factsheet.csv", wide_cols, rows)
    write_csv(out_dir / "factsheet_long.csv",
              ["series", "metric", "value", "unit", "receipt_id", "as_of", "source_tier", "gap_code"],
              long_rows)

    # 位置矩阵（只统计方盒子：AUTO_BOXY + 人工待判定）
    boxy_rows = [r for r in rows if r["boxy_flag"] in ("AUTO_BOXY", "MANUAL_REVIEW")]
    matrix = build_position_matrix(boxy_rows, rows)
    ledger_sha = sha256_file(ledger_path)

    meta = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "price_ledger": {"path": str(ledger_path), "generated_at": ledger_generated,
                         "sha256": ledger_sha, "status": ledger_status},
        "criteria": {
            "price_band_wan": [PRICE_LO, PRICE_HI],
            "boxy": {"height_width_min": BOXY_HW_MIN, "approach_min": BOXY_APPROACH_MIN,
                     "departure_min": BOXY_DEPARTURE_MIN},
            "sales_month": coverage["latest"],
            "sales_detail_month": coverage["detail_latest_complete"],
            "sales_xl_month": coverage["xl_latest"],
            "sales_caliber_break_month": coverage["caliber_break_month"],
            "wholesale_month": WS_MONTH,
        },
        "sales_coverage": coverage,
        "counts": {
            "price_rows": len(price_rows),
            "candidate_series": len(rows),
            "auto_boxy": sum(1 for r in rows if r["boxy_flag"] == "AUTO_BOXY"),
            "manual_review": sum(1 for r in rows if r["boxy_flag"] == "MANUAL_REVIEW"),
            "auto_not_boxy": sum(1 for r in rows if r["boxy_flag"] == "AUTO_NOT_BOXY"),
            "long_rows": len(long_rows),
        },
        "matrix": matrix,
        "receipts": len(m.receipts),
        "tool_calls": {"db_queries": m.db_queries, "http_calls": m.http_calls},
        "token": {"pipeline_model_tokens": 0, "note": "全程规则脚本，无模型调用"},
        "timing_s": {**timing, "total_s": round(time.time() - started, 3)},
    }
    write_json(out_dir / "run_meta.json", meta)
    write_factsheet_md(out_dir / "factsheet.md", rows, meta, matrix)
    write_gaps_md(out_dir / "gaps.md", rows, meta)
    write_judgment_md(out_dir / "judgment.md", rows, matrix, meta)
    write_report_html(out_dir / "report.html", rows, meta, matrix)
    return meta


def build_position_matrix(boxy_rows: list[dict[str, Any]], all_rows: list[dict[str, Any]]) -> dict[str, Any]:
    cells: dict[str, dict[str, Any]] = {}
    for r in boxy_rows:
        if r["boxy_flag"] != "AUTO_BOXY":
            continue
        if not r["powertrain_class"] or any(x in r["price_subband"] for x in ("未知", "低于", "高于")) or "未知" in r["size_band"] or "未知" in r["seats_band"]:
            continue
        pts = r["powertrain_class"].split("/")
        for pt in pts:
            key = f'{r["price_subband"]}|{r["size_band"]}|{r["seats_band"]}|{pt}'
            cell = cells.setdefault(key, {"price": r["price_subband"], "size": r["size_band"],
                                          "seats": r["seats_band"], "powertrain": pt,
                                          "boxy_series": [], "boxy_sales": 0,
                                          "sales_note": ""})
            if r["series"] not in cell["boxy_series"]:
                cell["boxy_series"].append(r["series"])
                if len(pts) == 1:
                    cell["boxy_sales"] += int(r["sales_volume_20_25"] or 0)
                else:
                    cell["sales_note"] = "多动力车系，段内销量未拆分"
    # 非方盒子需求验证：同价格子段+尺寸段+座位段
    demand: dict[str, list[str]] = {}
    for r in all_rows:
        if r["boxy_flag"] != "AUTO_NOT_BOXY":
            continue
        if not r["powertrain_class"]:
            continue
        if any(x in r["price_subband"] for x in ("未知", "低于", "高于")) or "未知" in r["size_band"] or "未知" in r["seats_band"]:
            continue
        for pt in r["powertrain_class"].split("/"):
            key = f'{r["price_subband"]}|{r["size_band"]}|{r["seats_band"]}|{pt}'
            demand.setdefault(key, []).append(f'{r["series"]}({int(r["sales_volume_20_25"] or 0)})')
    occupied, empty_validated, empty_raw = [], [], []
    for key, cell in cells.items():
        entry = {**cell, "key": key}
        if cell["boxy_series"]:
            occupied.append(entry)
    # 空位：有非方盒子需求，但该格无方盒子
    for key, names in demand.items():
        if key in cells and cells[key]["boxy_series"]:
            continue
        price, size, seats, pt = key.split("|")
        entry = {"key": key, "price": price, "size": size, "seats": seats, "powertrain": pt,
                 "non_boxy_demand": names[:12], "non_boxy_sales": sum(int(x.split("(")[-1].rstrip(")")) for x in names)}
        if entry["non_boxy_sales"] > 0:
            empty_validated.append(entry)
    for price in ("20-22.5万", "22.5-25万"):
        for size in ("紧凑(<4700)", "中型(4700-4900)", "中大型(>=4900)"):
            for seats in ("5座", "6-7座"):
                for pt in ("纯电", "插混", "燃油"):
                    key = f"{price}|{size}|{seats}|{pt}"
                    if key not in cells:
                        empty_raw.append({"key": key, "price": price, "size": size, "seats": seats, "powertrain": pt})
    occupied.sort(key=lambda x: -x["boxy_sales"])
    empty_validated.sort(key=lambda x: -x["non_boxy_sales"])
    return {"occupied": occupied, "empty_validated": empty_validated,
            "empty_raw_count": len(empty_raw), "grid_total": 36}


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fmt(value: Any, digits: int = 1) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return str(value)


def write_factsheet_md(path: Path, rows: list[dict[str, Any]], meta: dict[str, Any],
                       matrix: dict[str, Any]) -> None:
    boxy = [r for r in rows if r["boxy_flag"] == "AUTO_BOXY"
            or (r["boxy_flag"] == "MANUAL_REVIEW" and r["boxy_name_hint"])]
    boxy.sort(key=lambda r: -(r["sales_volume_20_25"] or 0))
    lines = [
        "# 20–25 万方盒子 SUV · 事实底稿",
        "",
        f"> 生成：{meta['generated_at']}　｜　仅事实与口径，不含判断；判断见 judgment.md。",
        "> 判据先冻结：价格带 20–25 万；方盒子 = SUV 且 高/宽≥0.92 且 接近角≥22° 且 离去角≥22°；详见文末。",
        "",
        "## 1. 口径与数据源",
        "",
        "| 指标 | 来源 | 时点 | 层级 | 回执前缀 |",
        "| --- | --- | --- | --- | --- |",
        f"| 指导价 | 价格权益台账 HTTP CSV | {meta['price_ledger']['generated_at']} | P1 | RCPT-PRICE-* |",
        f"| 尺寸/轴距/座位/动力/续航/智驾硬件 | 146 vectordb `miit` schema | 最新款型批次 | P0 | RCPT-MIIT-* |",
        f"| 零售销量/排名 | 146 vectordb `public.new_car_monthly_sales_detail`（至 {meta['criteria']['sales_detail_month']}）"
        f" + `external_data.xl16888_model_sales_monthly`（至 {meta['criteria']['sales_xl_month'] or '—'}） | "
        f"{meta['criteria']['sales_month']} | P0/P1 | RCPT-SALES-* / RCPT-SALESXL-* |",
        f"| 批发产量（仅渠道指标，不当销量） | 146 vectordb `external_data.car_model_sales` | {meta['criteria']['wholesale_month']} | P1 | RCPT-WS-* |",
        "",
        "每车每指标的回执、时点、缺口码见 `factsheet_long.csv`；宽表见 `factsheet.csv`。",
        "",
        "## 2. 方盒子候选（几何代理命中或待人工判定）",
        "",
        "| 车系 | 指导价(万) | 子段 | 尺寸段 | 座位 | 动力 | 高/宽 | 接近/离去 | 20–25万段零售（上险） | 库内最新月/销量 | 段内SUV排名 | 方盒判定 | 主要缺口 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in boxy:
        gaps = r["gap_codes"].split(";") if r["gap_codes"] else []
        key_gaps = [g for g in gaps if g in ("GAP-SALES-NONE", "GAP-MIIT-NAME", "GAP-SHAPE-MANUAL",
                                             "GAP-SALES-STALE", "GAP-PRICE-NONE", "GAP-MIIT-ANGLE")]
        lines.append(
            f'| {r["series"]} | {fmt(r["price_lo_wan"], 2)}–{fmt(r["price_hi_wan"], 2)} | {r["price_subband"]} | '
            f'{r["size_band"]} | {fmt(r["seats"])} | {r["powertrain_class"] or "—"} | '
            f'{fmt(r["height_width_ratio"], 3)} | {fmt(r["approach_deg"])}/{fmt(r["departure_deg"])} | '
            f'{fmt(r["sales_volume_20_25"])} | '
            f'{r["sales_latest_month"] or "—"}/{fmt(r["sales_latest_volume"])}'
            f'{"（推定）" if r["sales_caliber_break"] else ""} | '
            f'{fmt(r["sales_rank_band_suv"])} | {r["boxy_flag"]} | {",".join(key_gaps) or "—"} |'
        )
    lines += [
        "",
        f'> 最新月按各车系库内实际最新月标注：上险完整口径至 {meta["criteria"]["sales_detail_month"]}，'
        f'2026-06 起为 xl16888 第三方推定零售（至 {meta["criteria"]["sales_xl_month"] or "—"}），'
        "跨断点不求和、不算环比。多动力变体在库内分列时，本表按车系名匹配到单一车型，"
        "车系合计销量以 STEP2 逐车时序为准。",
        "",
        "## 3. 位置矩阵（价格子段 × 尺寸段 × 座位段 × 动力）",
        "",
        "### 3.1 已占位置",
        "",
        f'| 价格子段 | 尺寸段 | 座位 | 动力 | 占位车系 | 该格零售合计({meta["criteria"]["sales_detail_month"]} 上险) |',
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for c in matrix["occupied"]:
        lines.append(f'| {c["price"]} | {c["size"]} | {c["seats"]} | {c["powertrain"]} | '
                     f'{", ".join(c["boxy_series"])} | {c["boxy_sales"]} |')
    lines += [
        "",
        "### 3.2 有需求验证的空位（同格有非方盒子 SUV 零售，但无方盒子）",
        "",
        f'| 价格子段 | 尺寸段 | 座位 | 动力 | 同格非方盒子需求（零售 {meta["criteria"]["sales_detail_month"]} 上险） | 合计 |',
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for c in matrix["empty_validated"][:15]:
        demand = [x for x in c["non_boxy_demand"] if not x.endswith("(0)")][:5] or c["non_boxy_demand"][:5]
        lines.append(f'| {c["price"]} | {c["size"]} | {c["seats"]} | {c["powertrain"]} | '
                     f'{", ".join(demand)} | {c["non_boxy_sales"]} |')
    lines += [
        "",
        f'36 格中已占 {len(matrix["occupied"])} 格；有需求验证的空位 {len(matrix["empty_validated"])} 个；'
        f'全网格空位 {matrix["empty_raw_count"]} 个（含无任何车型的格子，不作为机会）。',
        "",
        "## 4. 口径卡（同指标多值并列）",
        "",
        "| 车系 | 指标 | 值 A | 值 B | 判定 | 取用建议 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    caliber_rows = 0
    for r in boxy:
        if r["price_text"] and r["sales_price_band"] and r["price_vs_sales_band"] == "不一致":
            lines.append(f'| {r["series"]} | 价格段 | 台账 {fmt(r["price_lo_wan"], 2)}–{fmt(r["price_hi_wan"], 2)} 万 | '
                         f'销量表 {r["sales_price_band"]} | 口径差异非数据错误 | 价格以台账为准，销量段仅作分层参考 |')
            caliber_rows += 1
        ranges = [x for x in (("CLTC", r["range_cltc_km"]), ("WLTC", r["range_wltc_km"]), ("NEDC", r["range_nedc_km"])) if x[1]]
        if len(ranges) > 1:
            lines.append(f'| {r["series"]} | 纯电续航 | {"；".join(f"{k} {fmt(v)}km" for k, v in ranges)} | — | '
                         f'多口径并存 | 对外只写 CLTC 并标注口径 |')
            caliber_rows += 1
        if "七座" in str(r["price_text"]) and r["seats"] and r["seats"] < 7:
            lines.append(f'| {r["series"]} | 座位数 | 价格台账「七座」 | 公告 {int(r["seats"])} 座（最新款型） | '
                         f'口径差异待核 | 确认七座款是否在售，勿按车系名推断 |')
            caliber_rows += 1
    if caliber_rows == 0:
        lines.append("| — | — | — | — | 本次未发现冲突项 | — |")
    lines += [
        "",
        f"> 零售（上险完整口径至 {meta['criteria']['sales_detail_month']}；2026-06~"
        f"{meta['criteria']['sales_xl_month'] or '—'} 为 xl16888 推定零售）与批发（{WS_MONTH}）不可互换，"
        "故并列展示不进同一分母；批发仅作渠道先行指标。",
        "",
        "## 5. 冻结判据与复现",
        "",
        "- 价格带：指导价区间与 20–25 万有交集；现指导价优先，缺失取原指导价。",
        "- 方盒子几何代理（执行方设定）：SUV 且 高/宽≥0.92 且 接近角≥22° 且 离去角≥22°；参数缺失但高/宽≥0.92 记待人工判定。",
        "- 位置网格：价格子段（入门价 20–22.5 / 22.5–25）× 尺寸段（<4700 / 4700–4900 / ≥4900）× 座位（5 / 6-7）× 动力（纯电 / 插混 / 燃油）。",
        "- 同一脚本连跑两次，比较 `factsheet.csv`、`factsheet_long.csv`、`gaps.md` 的 SHA256；结果与耗时见 `reproducibility.json`。",
        f"- 本次运行耗时：{meta['timing_s']['total_s']} s（下载 {meta['timing_s']['download_price_s']} s / 解析 {meta['timing_s']['parse_price_s']} s / 数据库 {meta['timing_s']['db_s']} s）；"
        f"工具调用：DB {meta['tool_calls']['db_queries']} 次 + HTTP {meta['tool_calls']['http_calls']} 次；回执 {meta['receipts']} 个。",
        "- 本次流水线模型调用 token：0（纯规则脚本）。",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_gaps_md(path: Path, rows: list[dict[str, Any]], meta: dict[str, Any]) -> None:
    detail_month = meta["criteria"]["sales_detail_month"]
    xl_month = meta["criteria"]["sales_xl_month"] or "—"
    latest_month = meta["criteria"]["sales_month"]
    gap_defs = {
        "GAP-SALES-STALE": ("零售销量落后",
                            f"该车系库内最新月早于应到月 {latest_month}；已按实体实际月份标注，未冒充全市场最新月",
                            "数据维护方核对车型映射/增量入库"),
        "GAP-SALES-NONE": ("无零售销量", f"该车系在上险明细（至 {detail_month}）与 xl16888（至 {xl_month}）均无记录（可能未上市或车型名不一致）", "数据维护方核对车型映射"),
        "GAP-MIIT-NAME": ("公告参数未匹配", "价格台账车型名无法对应工信部公告车系，无法取尺寸/角度/座位", "补充车型别名映射或核对公告名"),
        "GAP-MIIT-ANGLE": ("接近/离去角缺失", "公告参数缺角度，几何代理无法判定，需人工看图或查官方参数页", "产品/市场人工判定"),
        "GAP-CLEARANCE": ("离地间隙缺失", "公告参数未给最小离地间隙", "官方配置页/实测"),
        "GAP-ADAS-HW": ("智驾硬件缺失", "公告参数未给辅助驾驶芯片/算力", "品牌官方配置页"),
        "GAP-TRIM-INSALE": ("款型数口径", "`trim_count_miit` 是公告款型数，不等于在售款型数", "用品牌官网/汽车之家在售款型核对"),
        "GAP-PRICE-NONE": ("无指导价", "价格台账未取到可解析指导价", "价格权益采集方补录"),
        "GAP-PRICE-INCOMPLETE": ("价格段不完整", "台账价格区间不覆盖 20–25 万，但零售表有该价位段销量；多为高配款未单独记录", "价格权益采集方补高配款报价"),
        "GAP-PRICE-STALE": ("价格时点偏旧", "最近可取价格为 2026-09 之前，可能已调价", "价格权益采集方更新"),
        "GAP-WHOLESALE-NONE": ("无批发数据", "2026-10 批发表无该车系", "仅影响渠道先行指标，不影响零售口径"),
        "GAP-SHAPE-MANUAL": ("方盒子待人工判定", "几何代理不足或参数缺失，需人工按造型判定", "产品/市场人工判定"),
        "GAP-SEAT-CONFLICT": ("座位口径冲突", "价格台账文案出现「七座」，公告最新款型座位数为 5；需核对具体款型", "产品/价格权益采集方核对"),
    }
    counts: dict[str, int] = {}
    affected: dict[str, list[str]] = {}
    for r in rows:
        for g in (r["gap_codes"].split(";") if r["gap_codes"] else []):
            counts[g] = counts.get(g, 0) + 1
            affected.setdefault(g, []).append(r["series"])
    lines = [
        "# 缺口清单",
        "",
        f"> 候选车系 {meta['counts']['candidate_series']} 个；缺口按出现次数排序。",
        "",
        "| 缺口码 | 缺什么 | 影响 | 找谁补 | 涉及车系数 | 示例 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for code, n in sorted(counts.items(), key=lambda x: -x[1]):
        label, what, owner = gap_defs.get(code, (code, code, "—"))
        lines.append(f'| {code} | {what} | {label} | {owner} | {n} | {", ".join(affected[code][:5])} |')
    lines += [
        "",
        "## 结论前必须补齐的三项",
        "",
        f"1. **上险完整口径零售**：明细完整口径至 {detail_month}；2026-06~{xl_month} 只有 xl16888 "
        "第三方推定零售（retail_inferred），要答“现在谁卖得好”需上险口径增量入库。",
        "2. **在售款型数与款型级价格**：公告款型数≠在售；价格台账是车型/活动级文本，未逐款型对齐。",
        "3. **方盒子造型人工判定**：几何代理只能筛“高且方”的车，复古圆灯/方灯、外挂备胎等造型语义需人工看车。",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_judgment_md(path: Path, rows: list[dict[str, Any]], matrix: dict[str, Any],
                      meta: dict[str, Any]) -> None:
    boxy = [r for r in rows if r["boxy_flag"] == "AUTO_BOXY"]
    manual = [r for r in rows if r["boxy_flag"] == "MANUAL_REVIEW" and r["boxy_name_hint"]]
    boxy.sort(key=lambda r: -(r["sales_volume_20_25"] or 0))
    total_sales = sum(int(r["sales_volume_20_25"] or 0) for r in boxy)
    top = boxy[:3]
    top_text = "、".join(f'{r["series"]}({r["sales_volume_20_25"]}辆)' for r in top)
    ev_series = [r["series"] for r in boxy if "纯电" in r["powertrain_class"]]
    ev_text = "、".join(ev_series) + "（含纯电版，销量未单列）" if ev_series else "无"
    six_text = "、".join(r["series"] for r in boxy if r["seats_band"] == "6-7座") or "无"
    detail_month = meta["criteria"]["sales_detail_month"]
    xl_month = meta["criteria"]["sales_xl_month"] or "—"
    latest_month = meta["criteria"]["sales_month"]
    lines = [
        "# 判断稿：20–25 万方盒子还有几个位置",
        "",
        f"> 依据全部来自 `factsheet.csv` 的具体行与回执；上险零售截至 {detail_month}，"
        f"2026-06~{xl_month} 为 xl16888 第三方推定零售（口径断点，不跨段求和）；"
        f"批发 {meta['criteria']['wholesale_month']} 仅作渠道指标。",
        "",
        "## 结论 1｜20–25 万方盒子已经是“少数车系占多数销量”的集中市场。",
        "",
        f'- 依据：几何代理命中 {len(boxy)} 个车系，20–25 万段上险零售（{detail_month}）合计 {total_sales} 辆；'
        f'前三 {top_text}。',
        f'- 回执：{"；".join(r["sales_receipt"] for r in top)}。',
        f'- 置信度：中高（上险口径可靠，但完整口径止于 {detail_month}；'
        f'{latest_month} 起的数字为第三方推定零售）。',
        "",
        "## 结论 2｜已占位置集中在“5 座 / 中型 / 插混或燃油”，不是纯电。",
        "",
        "| 位置 | 占位车系 | 依据 |",
        "| --- | --- | --- |",
    ]
    for c in matrix["occupied"]:
        if c["seats"] == "5座":
            lines.append(f'| {c["price"]} · {c["size"]} · {c["powertrain"]} | {", ".join(c["boxy_series"])} | '
                         f'该格零售 {c["boxy_sales"]} 辆（{detail_month} 上险） |')
    lines += [
        "",
        "- 置信度：高（位置由公告尺寸/座位/动力直接决定，不依赖销量月份）。",
        "",
        "## 结论 3｜真正的空位不是“再做一个方盒子”，而是被验证过需求、但没有方盒子的格子。",
        "",
        f'- 依据：36 格中已占 {len(matrix["occupied"])} 格；有非方盒子 SUV 零售需求、但无方盒子的格子 '
        f'{len(matrix["empty_validated"])} 个。',
        "",
        "| 空位（价格·尺寸·座位·动力） | 同格非方盒子需求（上险零售） | 证据 |",
        "| --- | --- | --- |",
    ]
    for c in matrix["empty_validated"][:6]:
        demand = [x for x in c["non_boxy_demand"] if not x.endswith("(0)")][:3] or c["non_boxy_demand"][:3]
        lines.append(f'| {c["price"]} · {c["size"]} · {c["seats"]} · {c["powertrain"]} | '
                     f'{", ".join(demand)} | `factsheet.csv` 对应车系行 `sales_volume_20_25` |')
    lines += [
        "",
        "- 注：多动力车系的段内销量无法拆分，表中 0 表示该格无独立销量证据，不代表没有产品。",
        "- 置信度：中（需求由邻近非方盒子验证，但“方盒子化”能否成立仍需产品判定）。",
        "",
        "## 结论 4｜纯电方盒子与 6–7 座方盒子是两条最薄的占位线。",
        "",
        f'- 纯电方盒子：{ev_text}；6–7 座方盒子：{six_text}。',
        "- 依据：`factsheet.csv` 的 `powertrain_class` / `seats_band` 列；回执见各行 `miit_receipt`。",
        "- 置信度：中（车型存在，但部分为明细完整口径截止后上市，缺上险验证）。",
        "",
        "## 结论 5｜可对外回答的口径：不是“还剩 N 个价格位”，而是“还剩 N 个被需求验证的组合位”。",
        "",
        f'- 对外建议口径：20–25 万方盒子已占 {len(matrix["occupied"])} 个组合位，'
        f'有需求验证的空位 {len(matrix["empty_validated"])} 个；'
        f'其中相邻非方盒子月零售 ≥500 辆的优先空位 '
        f'{sum(1 for c in matrix["empty_validated"] if c["non_boxy_sales"] >= 500)} 个。',
        f'- 首个优先空位：{matrix["empty_validated"][0]["key"] if matrix["empty_validated"] else "—"}'
        f'（同格非方盒子月零售 {matrix["empty_validated"][0]["non_boxy_sales"] if matrix["empty_validated"] else 0} 辆）。',
        f"- 不外推：{detail_month} 后的数字为第三方推定零售，不能据此判断这些空位是“没人做”还是“做了卖不动”。",
        "- 置信度：中。",
        "",
        "## 附：待人工判定的车系（几何代理不足）",
        "",
        "、".join(r["series"] for r in manual[:20]) or "无",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_report_html(path: Path, rows: list[dict[str, Any]], meta: dict[str, Any],
                      matrix: dict[str, Any]) -> None:
    boxy = [r for r in rows if r["boxy_flag"] == "AUTO_BOXY"
            or (r["boxy_flag"] == "MANUAL_REVIEW" and r["boxy_name_hint"])]
    boxy.sort(key=lambda r: -(r["sales_volume_20_25"] or 0))
    trs = []
    for r in boxy:
        trs.append(
            "<tr>"
            f'<td>{r["series"]}</td><td>{fmt(r["price_lo_wan"], 2)}–{fmt(r["price_hi_wan"], 2)}</td>'
            f'<td>{r["price_subband"]}</td><td>{r["size_band"]}</td><td>{fmt(r["seats"])}</td>'
            f'<td>{r["powertrain_class"] or "—"}</td><td>{fmt(r["height_width_ratio"], 3)}</td>'
            f'<td>{fmt(r["approach_deg"])}/{fmt(r["departure_deg"])}</td>'
            f'<td>{fmt(r["sales_volume_20_25"])}</td><td>{fmt(r["sales_rank_band_suv"])}</td>'
            f'<td class="{"ok" if r["boxy_flag"] == "AUTO_BOXY" else "warn"}">{r["boxy_flag"]}</td>'
            "</tr>"
        )
    occ = "".join(
        f'<tr><td>{c["price"]}</td><td>{c["size"]}</td><td>{c["seats"]}</td><td>{c["powertrain"]}</td>'
        f'<td>{", ".join(c["boxy_series"])}</td><td>{c["boxy_sales"]}</td></tr>'
        for c in matrix["occupied"]
    )
    emp = "".join(
        f'<tr><td>{c["price"]}</td><td>{c["size"]}</td><td>{c["seats"]}</td><td>{c["powertrain"]}</td>'
        f'<td>{", ".join([x for x in c["non_boxy_demand"] if not x.endswith("(0)")][:3])}</td>'
        f'<td>{c["non_boxy_sales"]}</td></tr>'
        for c in matrix["empty_validated"][:8]
    )
    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>20-25万方盒子 · 事实底稿</title>
<style>
body{{font-family:"Microsoft YaHei",system-ui,sans-serif;margin:32px;color:#1f2937;background:#f8fafc}}
h1{{font-size:24px;margin:0 0 6px}} .sub{{color:#64748b;font-size:12px;margin-bottom:20px}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:16px 18px;margin-bottom:16px}}
table{{border-collapse:collapse;width:100%;font-size:12px}} th,td{{border-bottom:1px solid #eef2f7;padding:7px 8px;text-align:left}}
th{{background:#f1f5f9;font-weight:600;color:#334155}}
.ok{{color:#047857;font-weight:600}} .warn{{color:#b45309;font-weight:600}}
.kpi{{display:flex;gap:24px}} .kpi div{{font-size:13px;color:#475569}} .kpi b{{display:block;font-size:22px;color:#0f172a}}
</style></head><body>
<h1>20–25 万「方盒子」SUV · 事实底稿</h1>
<div class="sub">生成 {meta["generated_at"]} ｜ 价格台账 {meta["price_ledger"]["generated_at"]} ｜ 零售 {meta["criteria"]["sales_month"]} ｜ 判据冻结，不含模型自由发挥</div>
<div class="card kpi">
  <div><b>{meta["counts"]["candidate_series"]}</b>候选车系</div>
  <div><b>{meta["counts"]["auto_boxy"]}</b>几何命中</div>
  <div><b>{meta["counts"]["manual_review"]}</b>待人工判定</div>
  <div><b>{len(matrix["occupied"])}</b>已占组合位</div>
  <div><b>{len(matrix["empty_validated"])}</b>有需求验证的空位</div>
</div>
<div class="card"><h3>方盒子候选</h3><table>
<tr><th>车系</th><th>指导价(万)</th><th>子段</th><th>尺寸段</th><th>座位</th><th>动力</th><th>高/宽</th><th>接近/离去</th><th>零售</th><th>SUV排名</th><th>判定</th></tr>
{"".join(trs)}
</table></div>
<div class="card"><h3>已占位置</h3><table>
<tr><th>价格</th><th>尺寸</th><th>座位</th><th>动力</th><th>占位车系</th><th>零售合计</th></tr>{occ}</table></div>
<div class="card"><h3>有需求验证的空位</h3><table>
<tr><th>价格</th><th>尺寸</th><th>座位</th><th>动力</th><th>同格非方盒子</th><th>合计</th></tr>{emp}</table></div>
</body></html>"""
    path.write_text(html, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    meta = build_run(Path(args.out))
    print(json.dumps({"out": args.out, "counts": meta["counts"], "timing": meta["timing_s"],
                      "tool_calls": meta["tool_calls"], "receipts": meta["receipts"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
