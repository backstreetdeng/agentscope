# -*- coding: utf-8 -*-
"""CHRONOS-006 T001：年度区间 A/C 量化对比（只出数字，不拍板）。

A 现状：12 个月月度 P10/P50/P90 直接加总。
C 校准：用历史 origin 的年度残差分位数校准年度 P10/P90（扩张窗口）。
B 年度独立区间：方案未定义，不计算。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parents[4]
PROJECT = BASE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(PROJECT))

from eval import backtest  # noqa: E402
from ingest.ingest import data_version  # noqa: E402

ORIGINS = 12
HORIZON = 12
MIN_CALIBRATION = 4
OUT = Path(__file__).resolve().parents[1] / "outputs" / "annual_interval_compare.json"


def annual_rows(records):
    rows = {}
    for row in records:
        if row["model"] != "m2":
            continue
        item = rows.setdefault(row["origin"], {"origin": row["origin"], "actual": 0.0,
                                               "p10": 0.0, "p50": 0.0, "p90": 0.0, "points": 0})
        item["actual"] += row["actual"]
        item["p10"] += row["p10"]
        item["p50"] += row["p50"]
        item["p90"] += row["p90"]
        item["points"] += 1
    return [rows[key] for key in sorted(rows)]


def coverage(rows):
    if not rows:
        return None
    hits = sum(bool(row["p10"] <= row["actual"] <= row["p90"]) for row in rows)
    return {"origins": len(rows), "hits": int(hits), "coverage_pct": round(100.0 * hits / len(rows), 1)}


def width(rows):
    if not rows:
        return None
    rel = [(row["p90"] - row["p10"]) / row["p50"] * 100 for row in rows if row["p50"]]
    return {"mean_width": round(float(np.mean([row["p90"] - row["p10"] for row in rows])), 0),
            "mean_width_pct_of_p50": round(float(np.mean(rel)), 1) if rel else None}


def annual_wape(rows):
    error_sum = sum(abs(float(row["actual"]) - float(row["p50"])) for row in rows)
    actual_sum = sum(float(row["actual"]) for row in rows)
    return round(100.0 * error_sum / actual_sum, 2) if actual_sum else None


def calibrate_expanding(rows, min_history=MIN_CALIBRATION):
    out, calibrated = [], 0
    for index, row in enumerate(rows):
        history = rows[:index]
        residuals = [item["actual"] - item["p50"] for item in history]
        if len(residuals) >= min_history:
            lower, upper = np.quantile(residuals, [0.1, 0.9])
            calibrated += 1
            out.append(dict(row, p10=row["p50"] + lower, p90=row["p50"] + upper,
                            calibrated=True))
        else:
            out.append(dict(row, calibrated=False, fallback="A"))
    return out, calibrated


def calibrate_in_sample(rows):
    residuals = [row["actual"] - row["p50"] for row in rows]
    lower, upper = np.quantile(residuals, [0.1, 0.9])
    return [dict(row, p10=row["p50"] + lower, p90=row["p50"] + upper) for row in rows]


def month_points(records):
    points = [row for row in records if row["model"] == "m2"]
    hits = sum(bool(row["p10"] <= row["actual"] <= row["p90"]) for row in points)
    return {"observations": len(points),
            "coverage_pct": round(100.0 * hits / len(points), 1) if points else None}


def main():
    records = []
    backtest.evaluate(verbose=False, include_m3=False, horizon=HORIZON,
                      origins=ORIGINS, records=records)
    rows = annual_rows(records)
    version = data_version()
    expanding, calibrated = calibrate_expanding(rows)
    report = {
        "protocol": {
            "model": "M2 LightGBM 分位数（全国零售总量）",
            "origins": ORIGINS, "horizon_months": HORIZON,
            "annual_definition": "每个起点未来 12 个月、四动力 P50/P10/P90 分别加总",
            "points_per_origin": 48,
            "source": version["source"], "source_sha256": version["source_sha256"],
            "data_cutoff": version["data_cutoff"],
        },
        "monthly": month_points(records),
        "annual_point": {"annual_wape_pct": annual_wape(rows)},
        "A_monthly_quantile_sum": {"coverage": coverage(rows), "width": width(rows)},
        "C_expanding_residual": {
            "min_history_origins": MIN_CALIBRATION,
            "calibrated_origins": calibrated,
            "coverage_all": coverage(expanding),
            "coverage_calibrated_only": coverage([row for row in expanding if row["calibrated"]]),
            "width_all": width(expanding),
        },
        "C_in_sample_quantile": {"coverage": coverage(calibrate_in_sample(rows)),
                                  "width": width(calibrate_in_sample(rows)),
                                  "note": "12 个样本内分位数，仅作上界参考，不是可用口径"},
        "origins": rows,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2,
                              default=lambda value: value.item() if hasattr(value, "item") else str(value)),
                   encoding="utf-8")
    print(json.dumps({key: report[key] for key in
                      ("protocol", "monthly", "annual_point",
                       "A_monthly_quantile_sum", "C_expanding_residual",
                       "C_in_sample_quantile")}, ensure_ascii=False, indent=2))
    print("输出：%s" % OUT)
    return report


if __name__ == "__main__":
    main()
