# -*- coding: utf-8 -*-
"""CHRONOS-008 T019：Chronos-2 分位数能力与区间覆盖率抽查（只出数字）。

抽 6 省 × 5 类 = 30 条序列，同起点（i=35..57），P10/P50/P90 预测 12 步，
统计 P10–P90 区间对实际值的命中率（理论 80%）。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from province_chronos_vs_lgbm_all31 import (  # noqa: E402
    CATS, HORIZONS, MODEL_DIR, OUT, connect, load_frame,
)

os.environ.setdefault("HF_HUB_OFFLINE", "1")
PROVINCES = ["广东", "山东", "上海", "陕西", "宁夏", "北京"]


def main():
    conn = connect()
    raw = load_frame(conn)
    conn.close()
    months = sorted(raw["ym"].unique())
    n = len(months)

    series = {}
    for prov in PROVINCES:
        sub = raw[raw["province"] == prov]
        wide = (sub.pivot_table(index="ym", columns="pt", values="qty", aggfunc="sum")
                .reindex(index=months).fillna(0.0))
        for pt in CATS:
            series[(prov, pt)] = (wide[pt].astype(float).values
                                  if pt in wide.columns else np.zeros(n))

    from chronos import Chronos2Pipeline
    pipe = Chronos2Pipeline.from_pretrained(str(MODEL_DIR))
    print("[api] has predict_quantiles:", hasattr(pipe, "predict_quantiles"),
          "| has predict:", hasattr(pipe, "predict"),
          "| has sample:", hasattr(pipe, "sample"))

    cells = [(p, c) for p in PROVINCES for c in CATS]
    origins = list(range(35, n))
    recs = []
    for i in origins:
        batch = [series[c][:i + 1] for c in cells]
        q, _m = pipe.predict_quantiles(inputs=batch, prediction_length=12,
                                       quantile_levels=[0.1, 0.5, 0.9],
                                       cross_learning=False)
        for cell, arr in zip(cells, q):
            a = np.asarray(arr.numpy() if hasattr(arr, "numpy") else arr)
            a = np.squeeze(a)
            # 归一化成 (n_quantiles, prediction_length)
            if a.ndim != 2:
                raise ValueError("unexpected quantile shape %s" % (a.shape,))
            if a.shape[0] != 3 and a.shape[1] == 3:
                a = a.T
            for h in HORIZONS:
                if i + h < n:
                    lo, mid, hi = (float(a[0, h - 1]), float(a[1, h - 1]),
                                   float(a[2, h - 1]))
                    act = float(series[cell][i + h])
                    recs.append({"province": cell[0], "powertrain": cell[1],
                                 "h": h, "origin": months[i],
                                 "p10": lo, "p50": mid, "p90": hi, "actual": act,
                                 "covered": bool(lo <= act <= hi)})

    df = pd.DataFrame(recs)
    df.to_csv(OUT / "chronos_quantile_interval.csv", index=False, encoding="utf-8-sig")
    summary = {"series": len(cells), "origins": len(origins),
               "levels": [0.1, 0.5, 0.9], "target_coverage": 0.8}
    for h in HORIZONS:
        sub = df[df["h"] == h]
        summary["coverage_h%d" % h] = round(float(sub["covered"].mean()), 3)
        summary["n_h%d" % h] = int(len(sub))
        summary["mean_width_rel_h%d" % h] = round(float(
            ((sub["p90"] - sub["p10"]) / sub["actual"].replace(0, np.nan)).mean()), 3)
    summary["coverage_overall"] = round(float(df["covered"].mean()), 3)
    (OUT / "chronos_quantile_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
