# -*- coding: utf-8 -*-
"""CHRONOS-017 省级分层与 24 起点基线回测（只读，不接生产）。

目的：
1) 按规模（全期月均销量）、波动（CV）、份额稳定性（四类份额去趋势残差 std）
   给 31 省分层；数据判定「受限」4 省（上海/宁夏/青海/西藏）单独标注。
2) 24 起点（2023-12~2025-11，h=1/3/6/12）重跑省级基线：
   P0 季节朴素、P1 逐省 LightGBM、A_share 滚动 12 月份额×全国 B0；
   新增 A_tv3 / A_tv6 / A_lin6（3/6 月与线性加权份额）与 A_oracle
   （目标月全国实际值×12 月份额，仅作误差下界，不可部署）。
3) 产出分层表、逐笔明细、分层指标与基线 json/md。

运行（forecast-engine 目录）：
  ../Scripts/python.exe -B experiments/2026-12-national-multifactor/backtests/stage7a_province_tier_baseline.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent))
import rolling_backtest as rb  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
TIER_STEM = "province_tier_20261213"
BASE_STEM = "province_tier_baseline_20261213"
RUN_ID = "bt-prov-tier-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")

HORIZONS = list(rb.HORIZONS)
N_ORIGINS = 24
MAX_H = max(HORIZONS)
SCALE_CUT = 10                 # 前 10 大、次 10 中、其余 11 小
CV_LOW, CV_HIGH = 0.23, 0.28   # 波动档：低 / 中 / 高
SHARE_LOW, SHARE_HIGH = 0.035, 0.042  # 份额档：稳 / 中 / 不稳
CLASSES = [("ice", "燃油"), ("bev", "纯电"),
           ("phev_incl_erev", "插混含增程"), ("hev", "油电混动")]
MODELS = ["P0", "P1", "A_share", "A_tv3", "A_tv6", "A_lin6", "A_oracle"]

REGION = {
    "北京": "东部", "天津": "东部", "河北": "东部", "上海": "东部", "江苏": "东部",
    "浙江": "东部", "福建": "东部", "山东": "东部", "广东": "东部", "海南": "东部",
    "山西": "中部", "安徽": "中部", "江西": "中部", "河南": "中部", "湖北": "中部", "湖南": "中部",
    "内蒙古": "西部", "广西": "西部", "重庆": "西部", "四川": "西部", "贵州": "西部",
    "云南": "西部", "西藏": "西部", "陕西": "西部", "甘肃": "西部", "青海": "西部",
    "宁夏": "西部", "新疆": "西部",
    "辽宁": "东北", "吉林": "东北", "黑龙江": "东北",
}


def class_wides(df, months):
    out = {}
    for column, _label in CLASSES:
        wide = df.pivot(index="ym", columns="province", values=column)
        out[column] = wide.sort_index().reindex(months)
    return out


def build_tier_table(wide, class_wide):
    provinces = list(wide.columns)
    mean_all = wide.mean()
    mean_last12 = wide.iloc[-12:].mean()
    cv = wide.std(ddof=0) / mean_all
    total = class_wide["ice"] + class_wide["bev"] + class_wide["hev"] + class_wide["phev_incl_erev"]
    shares = {column: class_wide[column] / total for column, _ in CLASSES}
    share_resid = []
    t = np.arange(len(wide), dtype=float)
    for province in provinces:
        values = []
        for column, _ in CLASSES:
            y = shares[column][province].to_numpy(dtype=float)
            beta = np.polyfit(t, y, 1)
            values.append(float(np.std(y - np.polyval(beta, t), ddof=0)))
        share_resid.append(float(np.mean(values)))
    share_resid = pd.Series(share_resid, index=provinces)
    nev = (class_wide["bev"] + class_wide["hev"] + class_wide["phev_incl_erev"]) / total
    nev_change = (nev.diff().abs().iloc[-24:].mean() * 100.0)

    order = sorted(provinces, key=lambda p: float(mean_all[p]), reverse=True)
    scale = {}
    for rank, province in enumerate(order):
        scale[province] = "大" if rank < SCALE_CUT else ("中" if rank < 2 * SCALE_CUT else "小")

    rows = []
    for province in order:
        cv_value = float(cv[province])
        share_value = float(share_resid[province])
        cv_grade = "低" if cv_value <= CV_LOW else ("中" if cv_value <= CV_HIGH else "高")
        share_grade = ("稳" if share_value <= SHARE_LOW
                       else ("中" if share_value <= SHARE_HIGH else "不稳"))
        data_tier = "受限" if province in rb.RESTRICTED else "可用"
        rows.append({
            "省份": province,
            "区域": REGION.get(province, "未分组"),
            "规模档": scale[province],
            "月均销量": round(float(mean_all[province]), 0),
            "近12月均销量": round(float(mean_last12[province]), 0),
            "CV": round(cv_value, 3),
            "波动档": cv_grade,
            "份额残差std": round(share_value, 4),
            "份额档": share_grade,
            "NEV月变化pp": round(float(nev_change[province]), 2),
            "数据判定": data_tier,
            "分层标签": "%s-%s波-%s份额" % (scale[province], cv_grade, share_grade),
        })
    return pd.DataFrame(rows)


def share_windows(wide, nat_total, months, origin, windows=(3, 6, 12)):
    out = {}
    provinces = list(wide.columns)
    for k in windows:
        lo = max(0, origin - k + 1)
        denom = float(nat_total.reindex(months[lo:origin + 1]).sum())
        out[k] = {p: (float(wide[p].iloc[lo:origin + 1].sum()) / denom if denom > 0 else 0.0)
                  for p in provinces}
    weights = np.arange(1, 7, dtype=float)
    lo = max(0, origin - 5)
    denom = float(sum(float(nat_total[m]) * w
                      for m, w in zip(months[lo:origin + 1], weights[-(origin - lo + 1):])))
    out["lin6"] = {p: (float(np.dot(wide[p].iloc[lo:origin + 1].to_numpy(dtype=float),
                                   weights[-(origin - lo + 1):])) / denom if denom > 0 else 0.0)
                   for p in provinces}
    return out


def summarize(detail, provinces, models=MODELS):
    out = {}
    for model in models:
        out[model] = {}
        for h in HORIZONS:
            sub = detail[(detail.model == model) & (detail.horizon == h)
                         & (detail.entity.isin(provinces))]
            out[model][str(h)] = rb.metric_block(sub) if len(sub) else None
    return out


def main():
    df, wide, months, path = rb.load_province()
    class_wide = class_wides(df, months)
    recomputed = class_wide["ice"] + class_wide["bev"] + class_wide["hev"] + class_wide["phev_incl_erev"]
    identity_gap = float((recomputed - wide).abs().max().max())
    if identity_gap > 1e-6:
        raise ValueError("省级四类之和与总量不一致: %s" % identity_gap)

    nat_df, nat_months, nat_path = rb.load_national()
    nat_total = nat_df.set_index("ym")["total"].astype(float)
    nat_values = [float(v) for v in nat_total.to_numpy()]
    nat_idx = {m: i for i, m in enumerate(nat_months)}

    tier_table = build_tier_table(wide, class_wide)
    tier_map = {r["省份"]: r for _, r in tier_table.iterrows()}
    provinces = list(wide.columns)
    origins = rb.choose_origins(len(months), MAX_H, N_ORIGINS, rb.MIN_TRAIN_MONTHS)

    national_forecast = {}
    for o in origins:
        origin_ym = months[o]
        nat_o = nat_idx[origin_ym]
        model, _ = rb.fit_lgbm(nat_values, nat_o, nat_months, rb.NATIONAL_PARAMS)
        national_forecast[origin_ym] = [
            max(float(x), 1.0) for x in rb.predict_lgbm(model, nat_values, nat_o, MAX_H, nat_months)]

    records = []
    downgraded = 0
    for o in origins:
        origin_ym = months[o]
        shares = share_windows(wide, nat_total, months, o)
        for province in provinces:
            values = [float(v) for v in wide[province].to_numpy()]
            p0 = rb.predict_naive(values, o, MAX_H)
            model, n_rows = rb.fit_lgbm(values, o, months, rb.PROVINCE_PARAMS)
            if n_rows < rb.MIN_TRAIN_ROWS:
                p1 = p0
                downgraded += 1
            else:
                p1 = rb.predict_lgbm(model, values, o, MAX_H, months)
            for h in HORIZONS:
                target_ym = months[o + h]
                actual = float(values[o + h])
                naive_actual = float(wide.iloc[o + h].sum())
                predictions = {
                    "P0": p0[h - 1],
                    "P1": p1[h - 1],
                    "A_share": shares[12][province] * national_forecast[origin_ym][h - 1],
                    "A_tv3": shares[3][province] * national_forecast[origin_ym][h - 1],
                    "A_tv6": shares[6][province] * national_forecast[origin_ym][h - 1],
                    "A_lin6": shares["lin6"][province] * national_forecast[origin_ym][h - 1],
                    "A_oracle": shares[12][province] * naive_actual,
                }
                for model_name, pred in predictions.items():
                    pred = max(float(pred), 1.0)
                    records.append({
                        "run_id": RUN_ID, "scope": "province", "entity": province,
                        "tier": tier_map[province]["数据判定"],
                        "scale_group": tier_map[province]["规模档"],
                        "model": model_name, "origin": origin_ym,
                        "target_ym": target_ym, "horizon": h,
                        "actual": actual, "prediction": pred,
                        "error": pred - actual, "abs_error": abs(pred - actual),
                        "sq_error": (pred - actual) ** 2,
                    })

    detail = pd.DataFrame(records)

    # 逐省 h1 WAPE 回填到分层表
    h1_wape = {}
    for province in provinces:
        for model in ("P0", "P1", "A_share"):
            sub = detail[(detail.entity == province) & (detail.model == model)
                         & (detail.horizon == 1)]
            h1_wape[(province, model)] = rb.metric_block(sub)["wape_pct"]
    tier_table["P0_h1_WAPE"] = [h1_wape[(p, "P0")] for p in tier_table["省份"]]
    tier_table["P1_h1_WAPE"] = [h1_wape[(p, "P1")] for p in tier_table["省份"]]
    tier_table["A_share_h1_WAPE"] = [h1_wape[(p, "A_share")] for p in tier_table["省份"]]

    usable = [p for p in provinces if tier_map[p]["数据判定"] == "可用"]
    restricted = [p for p in provinces if tier_map[p]["数据判定"] == "受限"]
    groups = {g: [p for p in usable if tier_map[p]["规模档"] == g] for g in ("大", "中", "小")}

    metrics = {
        "overall": summarize(detail, provinces),
        "usable": summarize(detail, usable),
        "restricted": summarize(detail, restricted),
        "scale": {g: summarize(detail, members) for g, members in groups.items()},
    }

    tier_counts = {
        "规模档": {g: len(members) for g, members in groups.items()},
        "数据判定": {"可用": len(usable), "受限": len(restricted)},
        "波动档": tier_table["波动档"].value_counts().to_dict(),
        "份额档": tier_table["份额档"].value_counts().to_dict(),
    }

    best_baseline = {}
    for g, members in groups.items():
        best_baseline[g] = {}
        for h in HORIZONS:
            candidates = [(m, metrics["scale"][g][m][str(h)]["wape_pct"])
                          for m in MODELS
                          if m != "A_oracle" and metrics["scale"][g][m][str(h)]]
            best_baseline[g][str(h)] = min(candidates, key=lambda x: x[1])

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-017",
        "stage": "省级分层 + 24 起点基线回测（只读）",
        "protocol": {
            "evaluation": "rolling_origin_time_series", "random_split": False,
            "horizons": HORIZONS, "origins": len(origins),
            "origin_months": [months[o] for o in origins],
            "target_months": [months[o + h] for o in origins for h in HORIZONS],
            "min_train_months": rb.MIN_TRAIN_MONTHS,
            "same_window": "P0/P1/A_share/A_tv3/A_tv6/A_lin6/A_oracle 同起点、同目标月",
            "p1": "每省独立 LightGBM，递归多步，只用本省历史",
            "a_share": "省份额=该省最近 12 月总量/全国最近 12 月实际总量；"
                       "预测=份额×全国 B0 的该视界预测",
            "a_tv3_tv6": "同 A_share，份额窗口改为最近 3/6 个月",
            "a_lin6": "最近 6 个月线性加权（越近权重越大）份额",
            "a_oracle": "份额×目标月全国实际总量；使用目标月实际值，不可部署，仅误差下界",
            "tier_rules": {
                "规模档": "按全期月均销量降序：前 10 大、次 10 中、其余 11 小",
                "波动档": "CV<=0.23 低、0.23~0.28 中、>0.28 高",
                "份额档": "四类份额去趋势残差 std 按省均值：<=0.035 稳、0.035~0.042 中、>0.042 不稳",
                "份额残差": "每类份额对月份线性回归取残差 std，四类取均值",
            },
        },
        "data": {
            "province_file": "forecast-engine/data/province_monthly_five_class.csv",
            "province_sha256": rb.sha256_of(path),
            "national_file": "forecast-engine/data/retail_monthly.csv",
            "national_sha256": rb.sha256_of(nat_path),
            "first_month": months[0], "last_month": months[-1],
            "provinces": len(provinces), "identity_gap": identity_gap,
        },
        "tier_counts": tier_counts,
        "metrics": metrics,
        "best_baseline": best_baseline,
        "downgraded": downgraded,
        "files": {
            "tier_csv": str(OUT / (TIER_STEM + ".csv")),
            "detail_csv": str(OUT / (BASE_STEM + "_detail.csv")),
            "json": str(OUT / (BASE_STEM + ".json")),
            "md": str(OUT / (BASE_STEM + ".md")),
        },
    }

    OUT.mkdir(parents=True, exist_ok=True)
    tier_table.to_csv(OUT / (TIER_STEM + ".csv"), index=False, encoding="utf-8-sig")
    detail.to_csv(OUT / (BASE_STEM + "_detail.csv"), index=False, encoding="utf-8-sig")
    (OUT / (BASE_STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines = [
        "# 省级分层与 24 起点基线回测（CHRONOS-017）", "",
        "- run_id `%s`；%d 省、%d 起点（%s~%s）、h=%s；基线只读重跑。"
        % (RUN_ID, len(provinces), len(origins), months[origins[0]], months[origins[-1]],
           "/".join(str(h) for h in HORIZONS)),
        "- 数据：`province_monthly_five_class.csv` sha256 `%s...`；四类之和-总量最大差 %.1e。"
        % (payload["data"]["province_sha256"][:12], identity_gap),
        "- 分层：规模档（月均销量前10/次10/其余11）、波动档（CV）、份额档（四类份额去趋势残差 std）；"
        "受限 4 省单列。", "",
        "## 分层归属（31 省）", "",
        "| 省份 | 区域 | 规模档 | 月均销量 | CV | 波动档 | 份额残差std | 份额档 | 数据判定 | 分层标签 |",
        "|---|---|---|---:|---:|---|---:|---|---|---|",
    ]
    for _, row in tier_table.iterrows():
        lines.append("| %s | %s | %s | %.0f | %.3f | %s | %.4f | %s | %s | %s |" % (
            row["省份"], row["区域"], row["规模档"], row["月均销量"], row["CV"],
            row["波动档"], row["份额残差std"], row["份额档"], row["数据判定"], row["分层标签"]))

    for group_name, title in (("大", "大省（可用）"), ("中", "中省（可用）"), ("小", "小省（可用）")):
        lines += ["", "## %s：分层 WAPE%%（h1/3/6/12）" % title, "",
                  "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
        for model in MODELS:
            values = [metrics["scale"][group_name][model][str(h)]["wape_pct"] for h in HORIZONS]
            lines.append("| %s | %.2f | %.2f | %.2f | %.2f |" % tuple([model] + values))
    lines += ["", "## 受限 4 省：WAPE%（h1/3/6/12）", "",
              "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
    for model in MODELS:
        values = [metrics["restricted"][model][str(h)]["wape_pct"] for h in HORIZONS]
        lines.append("| %s | %.2f | %.2f | %.2f | %.2f |" % tuple([model] + values))
    lines += ["", "## 10% 基线判断", ""]
    for group_name in ("大", "中", "小"):
        best = best_baseline[group_name]
        oracle = [metrics["scale"][group_name]["A_oracle"][str(h)]["wape_pct"] for h in HORIZONS]
        lines.append("- %s：部署最优 h1 %s %.2f%%、h3 %s %.2f%%、h6 %s %.2f%%、h12 %s %.2f%%；"
                     "A_oracle 下界 %.2f/%.2f/%.2f/%.2f%%。" % (
                         group_name, best["1"][0], best["1"][1], best["3"][0], best["3"][1],
                         best["6"][0], best["6"][1], best["12"][0], best["12"][1], *oracle))
    lines += ["- A_oracle 用目标月全国实际值，仅作误差下界；其与 10% 的距离说明份额层自身误差。"]

    (OUT / (BASE_STEM + ".md")).write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("run_id", RUN_ID)
    print("origins", len(origins), months[origins[0]], "~", months[origins[-1]])
    print("tier counts", tier_counts)
    for g in ("大", "中", "小"):
        print(g, {m: metrics["scale"][g][m]["1"]["wape_pct"] for m in MODELS})
    print("restricted", {m: metrics["restricted"][m]["1"]["wape_pct"] for m in MODELS})


if __name__ == "__main__":
    main()
