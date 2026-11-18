# -*- coding: utf-8 -*-
"""CHRONOS-004 T004：统一回测记分卡。

同一数据版本、同一起点集合（最近 12 个滚动起点）、h=1/3/6/12，
汇总 M1/M2、SARIMAX、Chronos-2 与分省份额法，一次生成 markdown + JSON。
只并列展示数字，不自动选优、不切换默认模型。
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT = os.path.dirname(BASE)
sys.path.insert(0, BASE)
sys.path.insert(0, PROJECT)

from eval import backtest, backtest_province  # noqa: E402
from ingest import ingest_province as province_input  # noqa: E402
from ingest.ingest import data_version, load_wide  # noqa: E402
from integrations import forecast_labels  # noqa: E402
from integrations.forecast_labels import DATA_STATUS_REAL, FOUR_TYPES, NATIONAL  # noqa: E402

HORIZONS = (1, 3, 6, 12)
ORIGINS = 12
MODEL_LABELS = {"m1": "M1 季节基线", "m2": "M2 LightGBM 分位数",
                "sarimax": "SARIMAX(0,1,1)(0,1,1,12)", "chronos": "Chronos-2（零样本）"}
OUT_ROOT = os.path.join(BASE, "outputs", "forecast-scorecard")
NOTES = [
    "分省份额法以全国实际值作锚，只定义 h=1（最近 6 个月），不参与 h=3/6/12 比较。",
    "Chronos-2 与 SARIMAX 使用工作簿 31 省份四类合计；M1/M2 使用同一工作簿派生的全国零售总量。",
    "WAPE=Σ|误差|/Σ|真实值|，零真实值不计入分母；MAPE 只统计真实值为正的观测点。",
    "本表只并列展示，不自动选优、不切换默认模型，也不代表业务验收通过（%s）。" % DATA_STATUS_REAL,
    "2026-11-17 T003 对照：SARIMAX 13.43、Chronos 12.72、naive 14.21 为 12 起点×12 个月整体 WAPE；"
    "M1 17.09、M2 18.46 为 12 起点×6 个月 MAPE。口径不同处按本表协议列示。",
]


def _round(value, digits=2):
    return None if value is None else round(float(value), digits)


def summarize_records(records):
    """把逐点回测记录压缩成指标；缺分位数时不输出覆盖率。"""
    if not records:
        return None
    errors = [abs(row["p50"] - row["actual"]) for row in records]
    positive = [(error, row["actual"]) for error, row in zip(errors, records)
                if row["actual"] > 0]
    actual_sum = sum(abs(row["actual"]) for row in records)
    result = {
        "observations": len(records),
        "wape_pct": _round(100 * sum(errors) / actual_sum) if actual_sum else None,
        "mape_pct": _round(100 * sum(error / value for error, value in positive) / len(positive))
        if positive else None,
        "n_effective": len(positive),
        "mae": _round(sum(errors) / len(records), 1),
    }
    if all("p10" in row and "p90" in row for row in records):
        result["coverage_pct"] = _round(
            100 * sum(row["p10"] <= row["actual"] <= row["p90"] for row in records) / len(records), 1)
    return result


def by_horizon(records, horizons=HORIZONS):
    return {
        "by_horizon": {str(h): summarize_records([r for r in records if r["horizon"] == h])
                       for h in horizons},
        "overall": summarize_records(records),
    }


def run_engine(records=None):
    """M1/M2 全国零售总量，12 起点 × 12 个月；另出 12×6 参考口径。"""
    rows = [] if records is None else records
    backtest.evaluate(verbose=False, include_m3=False, horizon=12,
                      origins=ORIGINS, records=rows)
    reference = []
    backtest.evaluate(verbose=False, include_m3=False, horizon=6,
                      origins=ORIGINS, records=reference)
    out = []
    for model in ("m1", "m2"):
        picked = [r for r in rows if r["model"] == model and r["powertrain"] == "total"]
        item = {"model": MODEL_LABELS[model], "scope": "全国零售总量",
                "status": "ok", "metrics": by_horizon(picked)}
        item["reference_1_6"] = {
            "label": "最新 12 起点 × 6 个月（T003 页面口径）",
            "metrics": summarize_records(
                [r for r in reference if r["model"] == model and r["powertrain"] == "total"])}
        out.append(item)
    return out


def run_province():
    frame = pd.read_csv(province_input.DATA)
    province_input.ingest_province(frame)
    province_input.validate_vs_national(frame)
    data_frame = backtest_province.evaluate(verbose=False)
    data = backtest_province.summarize(data_frame)
    return {"model": "分省份额法", "scope": "31 省，h=1，最近 6 个月",
            "status": "ok",
            "metrics": {"overall": {
                "observations": data["provinces"] * data["origins"],
                "share_wape_pct": data["overall"]["share_wape_pct"],
                "share_mape_pct": data["overall"]["share_mape_pct"],
                "naive_wape_pct": data["overall"]["naive_wape_pct"],
                "naive_mape_pct": data["overall"]["naive_mape_pct"]}},
            "tier_summary": data["tier_summary"]}


def _sarimax(history_payload):
    deps = Path(PROJECT) / "runtime" / "sarimax-deps"
    if not (deps / "statsmodels").is_dir():
        return {"model": MODEL_LABELS["sarimax"], "scope": "全国零售总量",
                "status": "unavailable", "error": "runtime/sarimax-deps 未安装"}
    env = os.environ.copy()
    env["PYTHONPATH"] = str(deps) + os.pathsep + str(PROJECT)
    for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
        env[key] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    worker = Path(PROJECT) / "scripts" / "sarimax_worker.py"
    completed = subprocess.run(
        [sys.executable, "-B", str(worker)], input=json.dumps(history_payload, ensure_ascii=False),
        capture_output=True, text=True, encoding="utf-8", env=env,
        cwd=str(PROJECT), timeout=900, check=False)
    try:
        response = json.loads(completed.stdout)
    except (ValueError, TypeError):
        return {"model": MODEL_LABELS["sarimax"], "scope": "全国零售总量",
                "status": "failed", "error": "SARIMAX 子进程未返回 JSON"}
    if completed.returncode or not response.get("ok"):
        return {"model": MODEL_LABELS["sarimax"], "scope": "全国零售总量",
                "status": "failed", "error": str(response.get("error") or "SARIMAX 计算失败")[:300]}
    metrics = _convert_backtest(response["result"]["backtest"])
    return {"model": MODEL_LABELS["sarimax"], "scope": "全国零售总量",
            "status": "ok", "metrics": metrics}


def _convert_backtest(block):
    """把 Chronos-2/SARIMAX 的 by_horizon 结构转换成记分卡指标结构。"""
    converted = {}
    for horizon, values in block["by_horizon"].items():
        converted[horizon] = {
            "observations": values["observations"],
            "wape_pct": _round(values["wape_pct"]),
            "mape_pct": _round(values["mape_pct"]),
            "n_effective": values["mape_eligible"],
            "mae": _round(values["mae"], 1),
            "coverage_pct": _round(values["interval_coverage_pct"], 1),
        }
    result = {"by_horizon": converted,
              "overall": {
                  "observations": block["observations"],
                  "wape_pct": _round(block["wape_pct"]),
                  "mape_pct": _round(block["mape_pct"]),
                  "n_effective": block["mape_eligible"],
                  "mae": _round(block["mae"], 1),
                  "coverage_pct": _round(block["interval_coverage_pct"], 1),
              }}
    if "reference_1_6" in block:
        result["reference_1_6"] = {
            "label": "最新 12 起点 × 6 个月（独立窗口）",
            "metrics": {
                "observations": block["reference_1_6"]["observations"],
                "wape_pct": _round(block["reference_1_6"]["wape_pct"]),
                "mape_pct": _round(block["reference_1_6"]["mape_pct"]),
                "n_effective": block["reference_1_6"]["mape_eligible"],
                "mae": _round(block["reference_1_6"]["mae"], 1),
            }}
    return result


def run_chronos(payload):
    from integrations import chronos2_forecast as chronos
    if not (chronos.MODEL_DIR / "model.safetensors").is_file():
        return {"model": MODEL_LABELS["chronos"], "scope": "全国零售总量",
                "status": "unavailable", "error": "本地模型权重缺失"}
    workbook = _workbook()
    result = chronos.calculate(workbook, payload, chronos.model())
    return {"model": MODEL_LABELS["chronos"], "scope": "全国零售总量",
            "status": "ok", "metrics": _convert_backtest(result["backtest"])}


_WORKBOOK = None


def _workbook():
    global _WORKBOOK
    if _WORKBOOK is None:
        from integrations.chronos2_data import read_workbook
        _WORKBOOK = read_workbook()
    return _WORKBOOK


def alignment_check():
    """工作簿 31 省份四类合计应等于引擎使用的全国零售总量。"""
    from integrations.chronos2_data import ALL_PROVINCES, FOUR_TYPES as kinds
    series = dict(_workbook().series(ALL_PROVINCES, kinds))
    national = load_wide()["total"]
    months = [ym for ym in national.index if ym in series]
    diffs = [abs(float(national[ym]) - series[ym]) for ym in months[-24:]]
    return {"checked_months": len(months), "last_24_max_abs_diff": max(diffs) if diffs else None}


def build(models):
    engine_records = []
    results = []
    if "engine" in models:
        results.extend(run_engine(engine_records))
    else:
        results.append({"model": "M1/M2", "scope": "全国零售总量",
                        "status": "skipped", "error": "未选择"})
    if "province" in models:
        results.append(run_province())
    else:
        results.append({"model": "分省份额法", "scope": "31 省，h=1",
                        "status": "skipped", "error": "未选择"})

    sarimax_payload = {"operation": "backtest", "province": NATIONAL,
                       "energy": FOUR_TYPES, "horizon": 12}
    chronos_payload = dict(sarimax_payload)
    if "sarimax" in models:
        try:
            results.append(_sarimax(sarimax_payload))
        except Exception as exc:  # noqa: BLE001
            results.append({"model": MODEL_LABELS["sarimax"], "scope": "全国零售总量",
                            "status": "failed", "error": "%s: %s" % (type(exc).__name__, str(exc)[:300])})
    else:
        results.append({"model": MODEL_LABELS["sarimax"], "scope": "全国零售总量",
                        "status": "skipped", "error": "未选择"})
    if "chronos" in models:
        try:
            results.append(run_chronos(chronos_payload))
        except Exception as exc:  # noqa: BLE001
            results.append({"model": MODEL_LABELS["chronos"], "scope": "全国零售总量",
                            "status": "failed", "error": "%s: %s" % (type(exc).__name__, str(exc)[:300])})
    else:
        results.append({"model": MODEL_LABELS["chronos"], "scope": "全国零售总量",
                        "status": "skipped", "error": "未选择"})

    version = data_version()
    try:
        alignment = alignment_check()
    except Exception as exc:  # noqa: BLE001
        alignment = {"error": "%s: %s" % (type(exc).__name__, str(exc)[:200])}
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "data": {"source": version["source"], "source_sha256": version["source_sha256"],
                 "data_cutoff": version["data_cutoff"],
                 "months": int(len(load_wide())), "national_series": "%s / %s" % (NATIONAL, FOUR_TYPES)},
        "protocol": {"origins": ORIGINS, "horizons": list(HORIZONS),
                     "selection_policy": "只并列展示，不自动选优、不切换默认模型",
                     "acceptance": forecast_labels.status_text(DATA_STATUS_REAL)},
        "alignment": alignment,
        "models": results,
        "notes": NOTES,
    }


def _fmt(value, suffix="%"):
    return "n/a" if value is None else ("%.2f%s" % (value, suffix))


def render_markdown(payload):
    data = payload["data"]
    lines = [
        "# 市场预测回测记分卡",
        "",
        "生成时间：%s" % payload["generated_at"],
        "",
        "数据版本：`%s` ｜ SHA256 `%s` ｜ 截止 %s ｜ %d 个月" % (
            data["source"], data["source_sha256"], data["data_cutoff"], data["months"]),
        "",
        "协议：最近 %d 个滚动起点；h=%s 分别评分；全国序列 `%s`。" % (
            payload["protocol"]["origins"],
            "/".join(str(h) for h in payload["protocol"]["horizons"]),
            data["national_series"]),
        "选型政策：%s。" % payload["protocol"]["selection_policy"],
        "",
        "## 全国零售总量",
        "",
        "| 模型 | 状态 | 周期 | 观测点 | WAPE | MAPE | 覆盖率 | 有效点 |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for item in payload["models"]:
        metrics = item.get("metrics")
        if not metrics or "by_horizon" not in metrics:
            continue
        for horizon in [str(h) for h in HORIZONS] + ["overall"]:
            values = metrics["by_horizon"].get(horizon) or metrics.get("overall")
            if not values:
                continue
            label = "整体" if horizon == "overall" else "h=%s" % horizon
            lines.append("| %s | ok | %s | %d | %s | %s | %s | %d |" % (
                item["model"], label, values["observations"], _fmt(values["wape_pct"]),
                _fmt(values["mape_pct"]), _fmt(values.get("coverage_pct")),
                values["n_effective"]))
            if horizon == "overall":
                break
    references = [(item["model"], item["reference_1_6"]) for item in payload["models"]
                  if item.get("reference_1_6")]
    if references:
        lines += ["", "### 参考口径：最新 12 起点 × 6 个月（独立窗口，不与上表同起点）", "",
                  "| 模型 | 观测点 | WAPE | MAPE |", "|---|---:|---:|---:|"]
        for name, reference in references:
            values = reference["metrics"]
            lines.append("| %s | %d | %s | %s |" % (
                name, values["observations"], _fmt(values["wape_pct"]), _fmt(values["mape_pct"])))
    lines += ["", "## 分省份额法（h=1）", ""]
    province = next((m for m in payload["models"] if m["model"] == "分省份额法"), None)
    if province and province.get("metrics"):
        overall = province["metrics"]["overall"]
        lines += ["| 口径 | 省份数 | WAPE | MAPE |", "|---|---:|---:|---:|",
                  "| 份额法 | %d | %s | %s |" % (
                      overall["observations"] // 6, _fmt(overall["share_wape_pct"]),
                      _fmt(overall["share_mape_pct"])),
                  "| 省级季节基线 | %d | %s | %s |" % (
                      overall["observations"] // 6, _fmt(overall["naive_wape_pct"]),
                      _fmt(overall["naive_mape_pct"])), ""]
        for tier in province.get("tier_summary") or []:
            lines.append("- %s：%d 省，份额法 WAPE %s / 基线 %s" % (
                tier["tier"], tier["provinces"], _fmt(tier["share_wape_pct"]),
                _fmt(tier["naive_wape_pct"])))
    else:
        lines.append("未运行或不可用。")
    lines += ["", "## 未完成项", ""]
    incomplete = [m for m in payload["models"] if m["status"] != "ok"]
    if incomplete:
        for item in incomplete:
            lines.append("- %s：%s（%s）" % (item["model"], item["status"], item.get("error", "")))
    else:
        lines.append("- 无。")
    lines += ["", "## 说明", ""]
    lines += ["- " + note for note in payload["notes"]]
    alignment = payload.get("alignment") or {}
    lines += ["", "数据一致性：工作簿 31 省份四类合计与引擎全国总量在 %s 个月内最大绝对差 %s。" % (
        alignment.get("checked_months", "?"), alignment.get("last_24_max_abs_diff", "?"))]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成统一回测记分卡（md+JSON）")
    parser.add_argument("--models", default="engine,province,sarimax,chronos",
                        help="逗号分隔：engine,province,sarimax,chronos")
    parser.add_argument("--out", default=None, help="输出目录；默认 outputs/forecast-scorecard/<run-id>")
    args = parser.parse_args(argv)
    selected = [name.strip() for name in args.models.split(",") if name.strip()]
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.out) if args.out else Path(OUT_ROOT) / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = build(selected)
    payload["run_id"] = run_id
    payload["models_requested"] = selected
    (out_dir / "scorecard.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    (out_dir / "scorecard.md").write_text(render_markdown(payload), encoding="utf-8")
    print(out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
