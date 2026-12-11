# -*- coding: utf-8 -*-
"""TimesFM 省层同窗滚动回测（CHRONOS-017 口径，31 省总量）。

协议同 rolling_backtest.py：12 起点（2024-12~2025-11）、h1/3/6/12、截止 2026-11；
对照 P1（省级 LGBM，递归）与 P0（省级季节朴素）。
TimesFM 用 direct 模式（单次前向取第 k 步）；省层上下文仅 36~47 月，递归 4464 次前向
在 CPU 上约 10 分钟，为控制耗时省层只跑 direct，并在结论中标注。

运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage3c_timesfm_province.py
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import torch
from transformers import TimesFmModelForPrediction

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402

WEIGHTS = rb.FORECAST_ROOT / "temp" / "20261211-timesfm" / "weights20"
OUT = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
STEM = "backtest_province_timesfm_20261211"
RUN_ID = "bt-timesfm-prov-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")


def main():
    t_all = time.perf_counter()
    _, wide, months, path = rb.load_province()
    tiers, _ = rb.load_tiers()
    origins = rb.choose_origins(len(months), max(rb.HORIZONS), rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)
    provinces = list(wide.columns)

    t0 = time.perf_counter()
    model = TimesFmModelForPrediction.from_pretrained(str(WEIGHTS), local_files_only=True)
    model.eval()
    load_seconds = time.perf_counter() - t0

    records = []
    tf_seconds = 0.0
    for province in provinces:
        values = [float(v) for v in wide[province].values]
        tier = tiers.get(str(province), "受限" if province in rb.RESTRICTED else "可用")
        for o in origins:
            t1 = time.perf_counter()
            ctx = torch.tensor([values[: o + 1]], dtype=torch.float32)
            with torch.no_grad():
                mean = model(past_values=ctx).mean_predictions[0]
            tf_seconds += time.perf_counter() - t1
            tf_pred = {k: max(float(mean[k - 1]), 1.0) for k in rb.HORIZONS}

            naive = rb.predict_naive(values, o, max(rb.HORIZONS))
            p1_model, n_rows = rb.fit_lgbm(values, o, months, rb.PROVINCE_PARAMS)
            p1 = (naive if n_rows < rb.MIN_TRAIN_ROWS
                  else rb.predict_lgbm(p1_model, values, o, max(rb.HORIZONS), months))
            for k in rb.HORIZONS:
                actual = float(values[o + k])
                for name, pred in (("TimesFM", tf_pred[k]), ("P1", p1[k - 1]), ("P0", naive[k - 1])):
                    records.append({
                        "run_id": RUN_ID, "scope": "province", "entity": province, "tier": tier,
                        "model": name, "origin": months[o], "target_ym": months[o + k],
                        "horizon": k, "actual": actual, "prediction": pred,
                        "error": pred - actual, "abs_error": abs(pred - actual),
                    })
    detail = pd.DataFrame(records)

    pooled = {name: {} for name in ("TimesFM", "P1", "P0")}
    for name in pooled:
        sub = detail[detail.model == name]
        for k in rb.HORIZONS:
            pooled[name][str(k)] = rb.metric_block(sub[sub.horizon == k])
        pooled[name]["overall"] = rb.metric_block(sub)

    per_province = {}
    for province in provinces:
        sub = detail[detail.entity == province]
        entry = {"tier": sub["tier"].iloc[0]}
        for name in ("TimesFM", "P1", "P0"):
            s = sub[sub.model == name]
            entry[name] = {"overall": rb.metric_block(s), "h1": rb.metric_block(s[s.horizon == 1])}
        best_base = min(entry["P0"]["overall"]["wape_pct"], entry["P1"]["overall"]["wape_pct"])
        worst_base = max(entry["P0"]["overall"]["wape_pct"], entry["P1"]["overall"]["wape_pct"])
        w = entry["TimesFM"]["overall"]["wape_pct"]
        entry["verdict"] = ("更好" if w < best_base else ("更差" if w > worst_base else "居中"))
        entry["delta_vs_best_base_pp"] = round(w - best_base, 2)
        per_province[province] = entry

    better = [p for p, v in per_province.items() if v["verdict"] == "更好"]
    worse = [p for p, v in per_province.items() if v["verdict"] == "更差"]
    restricted = [p for p, v in per_province.items() if v["tier"] == "受限"]
    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-017",
        "stage": "TimesFM 省层同窗回测（候选基线）",
        "protocol": {
            "evaluation": "rolling_origin_time_series", "horizons": list(rb.HORIZONS),
            "origins": len(origins), "origin_months": [months[o] for o in origins],
            "target_rule": "origin+1..origin+horizon",
            "context_points": [origins[0] + 1, origins[-1] + 1],
            "timesfm_mode": "direct（省层上下文 36~47 月；递归 4464 次前向约 10 分钟，省层未跑）",
            "same_window": "TimesFM/P1/P0 使用相同起点与目标月",
        },
        "data": {"file": "forecast-engine/data/province_monthly_five_class.csv",
                 "sha256": rb.sha256_of(path), "months": len(months),
                 "first_month": months[0], "last_month": months[-1]},
        "models": {"TimesFM": "google/timesfm-2.0-500m-pytorch（零样本）",
                   "P1": "province LGBM（每起点历史全量，递归）",
                   "P0": "province seasonal naive y[t-12]"},
        "metrics": {"pooled": pooled, "per_province": per_province,
                    "summary": {"better": better, "worse": worse, "restricted": restricted}},
        "timing": {"load_seconds": round(load_seconds, 2),
                   "timesfm_forward_seconds": round(tf_seconds, 2),
                   "forwards": len(provinces) * len(origins),
                   "total_script_seconds": round(time.perf_counter() - t_all, 1)},
        "notes": ["省层数据自 2022-01 起，起点上下文 36~47 月，远短于全国。",
                  "单窗 12 起点，未做显著性检验；受限 4 省单列，不作业务结论。"],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    detail.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")

    lines = ["# TimesFM 省层同窗回测（31 省，2026-12 口径）", "",
             "- run_id `%s`；12 起点 %s~%s；h1/3/6/12；截止 %s。" % (
                 RUN_ID, months[origins[0]], months[origins[-1]], months[-1]),
             "- TimesFM direct 模式（单次前向取第 k 步）；权重 2.0-500m 零样本。", "",
             "## 汇总（31 省池化）", "",
             "| 模型 | h1 | h3 | h6 | h12 | overall |", "|---|---:|---:|---:|---:|---:|"]
    for name in ("TimesFM", "P1", "P0"):
        m = pooled[name]
        lines.append("| %s | %.2f | %.2f | %.2f | %.2f | %.2f |" % (
            name, m["1"]["wape_pct"], m["3"]["wape_pct"], m["6"]["wape_pct"],
            m["12"]["wape_pct"], m["overall"]["wape_pct"]))
    lines += ["", "## 逐省判定（overall WAPE 与 P0/P1 较优者比较）", "",
              "- 更好（%d 省）：%s" % (len(better), "、".join(better) or "无"),
              "- 更差（%d 省）：%s" % (len(worse), "、".join(worse) or "无"),
              "- 受限 4 省：%s" % ("、".join(restricted) or "无"), "",
              "| 省份 | tier | TimesFM | P1 | P0 | 判定 | 差(pp) |", "|---|---|---:|---:|---:|---|---:|"]
    for province, v in sorted(per_province.items(), key=lambda kv: kv[1]["delta_vs_best_base_pp"]):
        lines.append("| %s | %s | %.2f | %.2f | %.2f | %s | %+.2f |" % (
            province, v["tier"], v["TimesFM"]["overall"]["wape_pct"],
            v["P1"]["overall"]["wape_pct"], v["P0"]["overall"]["wape_pct"],
            v["verdict"], v["delta_vs_best_base_pp"]))
    lines += ["", "## 耗时（CPU）", "",
              "- 加载 %.2f s；TimesFM 前向 %d 次合计 %.1f s；脚本合计 %.1f s。" % (
                  load_seconds, payload["timing"]["forwards"], tf_seconds,
                  payload["timing"]["total_script_seconds"])]
    (OUT / (STEM + ".md")).write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("pooled overall:", {n: pooled[n]["overall"]["wape_pct"] for n in pooled})
    print("better %d worse %d restricted %s" % (len(better), len(worse), restricted))
    print("timing:", payload["timing"])
    print("written:", OUT / (STEM + ".json"))


if __name__ == "__main__":
    main()
