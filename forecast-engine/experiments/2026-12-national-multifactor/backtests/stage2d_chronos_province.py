# -*- coding: utf-8 -*-
"""CHRONOS-017：Chronos-2 省层同窗回测（生产封装原样，零样本，不重训）。

运行（forecast-engine 目录）：
  .../Scripts/python.exe -B experiments/2026-12-national-multifactor/backtests/stage2d_chronos_province.py --provinces 广东,浙江
  .../Scripts/python.exe -B experiments/2026-12-national-multifactor/backtests/stage2d_chronos_province.py --provinces all

口径：
- 直接调用 integrations.chronos2_forecast.calculate（operation=backtest，energy=四类合计），
  与生产封装一致；不修改模型权重、参数与生产代码。
- 只保留与 P0/P1 相同的 12 个起点（2024-12~2025-11）与 h=1/3/6/12 的记录。
- 省层历史来自工作簿；若不足 47 个月，该省记 insufficient_history，并如实披露。
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402

sys.path.insert(0, str(rb.PROJECT_ROOT))
from integrations import chronos2_forecast as cf  # noqa: E402
from integrations.chronos2_data import read_workbook  # noqa: E402
from integrations.forecast_labels import FOUR_TYPES  # noqa: E402


def load_p1_reference():
    path = rb.TASK_ROOT / "CHRONOS-017" / "outputs" / "backtest_province_P0_P1_20261211.csv"
    if not path.is_file():
        return {}
    frame = pd.read_csv(path, encoding="utf-8-sig")
    frame = frame[(frame.horizon == 1)]
    return {str(p): rb.metric_block(g[g.model == "P1"]) for p, g in frame.groupby("entity")}


def run(provinces, run_id, generated_at):
    _, wide, months, path = rb.load_province()
    origins = rb.choose_origins(len(months), max(rb.HORIZONS), rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)
    origin_months = {months[o] for o in origins}
    p1_ref = load_p1_reference()
    wb = read_workbook()
    predictor = cf.model()

    records, summaries, failures = [], [], []
    for province in provinces:
        try:
            result = cf.calculate(wb, {"operation": "backtest", "province": province,
                                       "energy": FOUR_TYPES, "horizon": 12}, predictor)
            rows = []
            for r in result["backtest"]["records"]:
                if r["origin"] in origin_months and r["horizon"] in rb.HORIZONS:
                    rows.append({
                        "run_id": run_id, "scope": "province", "entity": province,
                        "tier": "受限" if province in rb.RESTRICTED else "可用",
                        "model": "CHRONOS2", "origin": r["origin"], "target_ym": r["month"],
                        "horizon": r["horizon"], "actual": r["actual"], "prediction": r["p50"],
                        "error": r["p50"] - r["actual"], "abs_error": abs(r["p50"] - r["actual"]),
                        "sq_error": (r["p50"] - r["actual"]) ** 2, "downgraded": 0,
                        "p10": r["p10"], "p90": r["p90"],
                    })
            records.extend(rows)
            frame = pd.DataFrame(rows)
            item = {"province": province,
                    "tier": "受限" if province in rb.RESTRICTED else "可用",
                    "status": "ok" if len(frame) else "no_records",
                    "history_months": result.get("history_months"),
                    "history_start": result.get("history_start"),
                    "history_end": result.get("data_cutoff")}
            for h in rb.HORIZONS:
                m = rb.metric_block(frame[frame.horizon == h]) if len(frame) else None
                item["h%d_wape_pct" % h] = m["wape_pct"] if m else None
                item["h%d_mae" % h] = m["mae"] if m else None
            item["p1_h1_wape_pct"] = (p1_ref[province]["wape_pct"]
                                      if province in p1_ref else None)
            summaries.append(item)
            print("chronos %s ok rows=%d h1=%s" % (
                province, len(rows), item["h1_wape_pct"]), flush=True)
        except Exception as exc:  # noqa: BLE001
            failures.append({"province": province, "error": "%s: %s" % (
                type(exc).__name__, str(exc)[:300])})
            summaries.append({"province": province,
                              "tier": "受限" if province in rb.RESTRICTED else "可用",
                              "status": "failed", "error": failures[-1]["error"]})
            print("chronos %s failed: %s" % (province, failures[-1]["error"]), flush=True)

    detail = pd.DataFrame(records)
    pooled = ({str(h): rb.metric_block(detail[detail.horizon == h]) for h in rb.HORIZONS}
              if len(detail) else {})
    comparison = []
    for item in summaries:
        if item.get("status") == "ok" and item.get("p1_h1_wape_pct") is not None:
            comparison.append({
                "province": item["province"],
                "chronos_h1_wape_pct": item["h1_wape_pct"],
                "p1_h1_wape_pct": item["p1_h1_wape_pct"],
                "delta_pp": round(item["h1_wape_pct"] - item["p1_h1_wape_pct"], 2),
            })
    payload = {
        "run_id": run_id, "generated_at": generated_at, "git_commit": rb.git_commit(),
        "task": "CHRONOS-017", "stage": "第四阶段 T302 Chronos-2 省层同窗回测",
        "protocol": {
            "model": "Chronos-2 生产封装原样（零样本，不重训，权重/参数未改）",
            "call": "integrations.chronos2_forecast.calculate(operation=backtest)",
            "horizons": list(rb.HORIZONS), "origins": len(origins),
            "origin_months": sorted(origin_months),
            "same_window": "与 P0/P1 相同的 12 个起点与目标月",
            "history_source": "工作簿省层四类合计（插混含增程）",
        },
        "data": {"province_file": str(path.relative_to(rb.PROJECT_ROOT)),
                 "province_sha256": rb.sha256_of(path),
                 "data_cutoff": months[-1], "provinces_requested": len(provinces)},
        "pooled_by_horizon": pooled,
        "by_province": summaries,
        "comparison_vs_p1_h1": comparison,
        "failures": failures,
        "notes": [
            "省层历史直接取工作簿；若不足 47 个月会失败并记入 failures，不补造数据。",
            "Chronos-2 为单序列零样本模型，未使用跨省或外生特征。",
            "与 P1 的差值只作方向性证据，单一时间窗、未做显著性检验。",
            "消费方：CHRONOS-017 TASK.md；不改生产路由与 Chronos-2 默认参数。",
        ],
    }
    return detail, payload


def render_md(payload):
    lines = [
        "# Chronos-2 省层同窗回测（CHRONOS-017 T302）", "",
        "- run_id：`%s`；生成时间：%s；Git commit `%s`" % (
            payload["run_id"], payload["generated_at"], payload["git_commit"]),
        "- 模型：%s" % payload["protocol"]["model"],
        "- 同窗：%d 起点（%s~%s），h=1/3/6/12。" % (
            payload["protocol"]["origins"], payload["protocol"]["origin_months"][0],
            payload["protocol"]["origin_months"][-1]), "",
    ]
    if payload["pooled_by_horizon"]:
        lines += ["## 省级汇总（逐视界）", "",
                  "| h | WAPE% | MAE | RMSE | Bias% |", "|---:|---:|---:|---:|---:|"]
        for h in rb.HORIZONS:
            m = payload["pooled_by_horizon"][str(h)]
            lines.append("| %d | %s | %s | %s | %s |" % (
                h, m["wape_pct"], m["mae"], m["rmse"], m["bias_pct"]))
    lines += ["", "## 逐省 h1 vs P1", "",
              "| 省份 | 判定 | 状态 | 历史月数 | Chronos h1 WAPE% | P1 h1 WAPE% | 差值(pp) |",
              "|---|---|---|---:|---:|---:|---:|"]
    comp = {c["province"]: c for c in payload["comparison_vs_p1_h1"]}
    for item in payload["by_province"]:
        if item.get("status") != "ok":
            lines.append("| %s | %s | %s | %s | — | — | — |" % (
                item["province"], item["tier"], item.get("status"), item.get("error", "")))
            continue
        c = comp.get(item["province"], {})
        lines.append("| %s | %s | ok | %s | %s | %s | %+.2f |" % (
            item["province"], item["tier"], item.get("history_months"),
            item["h1_wape_pct"], item.get("p1_h1_wape_pct"),
            c.get("delta_pp", 0.0)))
    if payload["failures"]:
        lines += ["", "## 失败省份", ""] + [
            "- %s：%s" % (f["province"], f["error"]) for f in payload["failures"]]
    lines += ["", "## 结论", "",
              "- Chronos-2 省层结果只作对照，不替换 P1 与生产路由。",
              "- 失败省未补造数据；历史不足或口径异常如实保留。",
              "- 单一时间窗、未做显著性检验；差值只作方向性证据。", ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Chronos-2 省层同窗回测")
    parser.add_argument("--provinces", default="all")
    args = parser.parse_args(argv)
    _, wide, _, _ = rb.load_province()
    if args.provinces == "all":
        provinces = list(wide.columns)
    else:
        provinces = [p.strip() for p in args.provinces.split(",") if p.strip()]
    run_id = "bt-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    detail, payload = run(provinces, run_id, generated_at)
    csv_path, json_path, md_path, log_path = rb.write_outputs(
        "CHRONOS-017", "backtest_province_chronos2", detail, payload,
        ["%s chronos_prov run_id=%s provinces=%d" % (generated_at, run_id, len(provinces))])
    md_path.write_text(render_md(payload), encoding="utf-8")
    print("chronos province done: %s" % csv_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
