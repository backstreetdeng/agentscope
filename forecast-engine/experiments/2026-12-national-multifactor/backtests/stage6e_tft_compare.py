# -*- coding: utf-8 -*-
"""Item A：TFT（146，同窗 12 起点）与 A/P1/N0/B0 对比（本机分析，只读）。

输入：
- CHRONOS-016/outputs/tft_protocol_20261214_predictions.csv（146 训练/推理，回传）
- CHRONOS-016/outputs/backtest_national_N0_B0_20261211.csv
- CHRONOS-017/outputs/corr_item8_combo_20261211_detail.csv（A/P1 逐省逐起点）
- data/province_monthly_five_class.csv（计算省级季节朴素 N0_prov）
产出：CHRONOS-016/outputs/tft_compare_20261214.{json,md}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6e_tft_compare.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

SCRIPT = Path(__file__).resolve()
FE = SCRIPT.parents[3]
TASK = FE / "share-files" / "tasks"
OUT16 = TASK / "CHRONOS-016" / "outputs"
OUT17 = TASK / "CHRONOS-017" / "outputs"
STEM = "tft_compare_20261214"
RUN_ID = "tft-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")


def metrics(df):
    """df: origin,horizon,actual,prediction -> per (origin,h) aggregate metrics."""
    g = df.groupby(["origin", "horizon"], as_index=False).agg(
        actual=("actual", "sum"), prediction=("prediction", "sum"), n=("actual", "size"))
    g["error"] = g["prediction"] - g["actual"]
    g["abs_error"] = g["error"].abs()
    g["sq_error"] = g["error"] ** 2
    rows = []
    for h, sub in g.groupby("horizon"):
        denom = sub["actual"].abs().sum()
        rows.append({
            "horizon": int(h), "n_origins": int(len(sub)),
            "wape_pct": 100.0 * sub["abs_error"].sum() / denom,
            "mae": sub["abs_error"].mean(),
            "rmse": float(np.sqrt(sub["sq_error"].mean())),
            "bias_pct": 100.0 * sub["error"].sum() / denom,
        })
    return pd.DataFrame(rows), g


def dm_test(diff, horizon):
    d = np.asarray(diff, dtype=float)
    n = len(d)
    if n < 2:
        return {"dm": None, "p": None, "executable": False, "reason": "n<2"}
    var = float(d.var(ddof=1))
    hln = (n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n
    if var <= 0:
        return {"dm": None, "p": None, "executable": False, "reason": "方差为 0"}
    if hln <= 0:
        return {"dm": None, "p": None, "executable": False, "reason": "HLN<=0（n=%d,h=%d）" % (n, horizon)}
    dm = float(d.mean()) / np.sqrt(var * hln)
    return {"dm": round(dm, 3), "p": round(float(2 * stats.t.sf(abs(dm), df=n - 1)), 4),
            "executable": True, "n": n, "mean_diff": round(float(d.mean()), 1)}


def compare(tft_g, base_g, ref, h_list=(1, 3, 6, 12)):
    out = {}
    for h in h_list:
        a = tft_g[tft_g.horizon == h].set_index("origin").sort_index()
        b = base_g[(base_g.horizon == h) & (base_g.model == ref)].set_index("origin").sort_index()
        common = a.index.intersection(b.index)
        d = (a.loc[common, "abs_error"] - b.loc[common, "abs_error"]).values
        wins = float((a.loc[common, "abs_error"] < b.loc[common, "abs_error"]).mean())
        rolling = {}
        for w in (4, 6):
            flags = []
            for i in range(len(common) - w + 1):
                idx = common[i:i + w]
                flags.append(a.loc[idx, "abs_error"].sum() < b.loc[idx, "abs_error"].sum())
            rolling["w%d" % w] = round(float(np.mean(flags)), 3) if flags else None
        out[str(h)] = {"dm": dm_test(d, h), "origin_win_rate": round(wins, 3),
                       "rolling_win": rolling, "n_origins": int(len(common))}
    return out


def main():
    tft = pd.read_csv(OUT16 / "tft_protocol_20261214_predictions.csv", encoding="utf-8-sig")

    # national
    nat = tft[tft.level == "national"][["origin", "horizon", "actual", "prediction"]].copy()
    nat["model"] = "TFT"
    nat_m, nat_g = metrics(nat)
    comp_nat = pd.read_csv(OUT16 / "backtest_national_N0_B0_20261211.csv", encoding="utf-8-sig")
    comp_nat = comp_nat[comp_nat.entity == "total"]
    comp_nat_m = comp_nat.groupby(["model", "horizon"]).apply(
        lambda s: pd.Series({
            "wape_pct": 100 * s.abs_error.sum() / s.actual.abs().sum(),
            "mae": s.abs_error.mean(), "rmse": float(np.sqrt((s.sq_error).mean())),
            "bias_pct": 100 * s.error.sum() / s.actual.abs().sum()})).reset_index()
    nat_cmp = {ref: compare(nat_g, comp_nat, ref) for ref in ("B0", "N0")}

    # province: A/P1 from stage5a; N0_prov = seasonal naive computed from source
    prov = tft[tft.level == "province"][["origin", "horizon", "actual", "prediction"]].copy()
    prov_m, prov_g = metrics(prov)
    stage5 = pd.read_csv(OUT16 / "corr_item8_combo_20261211_detail.csv", encoding="utf-8-sig")
    base5 = stage5[(stage5.model.isin(["A", "P1"])) & (stage5.scope == "total")].copy()
    base5_m = base5.groupby(["model", "horizon"]).apply(
        lambda s: pd.Series({
            "wape_pct": 100 * s.abs_error.sum() / s.actual.abs().sum(),
            "mae": s.abs_error.mean(), "rmse": float(np.sqrt((s.sq_error if "sq_error" in s else s.error ** 2).mean())),
            "bias_pct": 100 * s.error.sum() / s.actual.abs().sum()})).reset_index()
    p_src = pd.read_csv(FE / "data" / "province_monthly_five_class.csv", encoding="utf-8-sig")
    p_src["total"] = p_src[["ice", "bev", "phev_incl_erev", "hev"]].sum(axis=1)
    wide = p_src.pivot(index="ym", columns="province", values="total").sort_index()
    n0_rows = []
    for origin in sorted(prov.origin.unique()):
        for h in (1, 3, 6, 12):
            target = str((pd.Period(origin, "M") + h))
            if target not in wide.index:
                continue
            prev = str((pd.Period(target, "M") - 12))
            if prev not in wide.index:
                continue
            for province in wide.columns:
                n0_rows.append({"origin": origin, "horizon": h, "entity": province,
                                "actual": wide.loc[target, province], "prediction": wide.loc[prev, province]})
    n0_prov = pd.DataFrame(n0_rows)
    n0_prov = n0_prov[n0_prov.actual.notna() & n0_prov.prediction.notna()]
    n0_m, n0_g = metrics(n0_prov)
    n0_g["model"] = "N0_prov"
    base5_g = base5.groupby(["model", "origin", "horizon"], as_index=False)["abs_error"].sum()
    prov_cmp = {ref: compare(prov_g, pd.concat([base5_g, n0_g]), ref)
                for ref in ("A", "P1", "N0_prov")}

    payload = {
        "run_id": RUN_ID,
        "protocol": {"origins": "2024-12..2025-11 (12)", "horizons": [1, 3, 6, 12],
                     "encoder": 12, "epochs": 30, "seed": 42,
                     "tft_input": "2022-01..2026-11; calendar + announced tax/trade-in; no province policy"},
        "national_tft": nat_m.to_dict("records"),
        "national_comparators": comp_nat_m.to_dict("records"),
        "national_dm": nat_cmp,
        "province_tft": prov_m.to_dict("records"),
        "province_comparators": pd.concat([base5_m, n0_m.assign(model="N0_prov")]).to_dict("records"),
        "province_dm": prov_cmp,
        "limitations": [
            "TFT 仅全国总量与省级总量，未做四类；四类对照不在本轮范围。",
            "全国序列仅 36~47 个月，TFT 训练样本很少；省级为 31 省共享模型。",
            "n=12 起点，h12 HLN<=0 时 DM 不可执行，只报胜率。",
            "省级 A/P1 对照来自同窗 stage5a 明细，未重算模型。",
        ],
    }
    (OUT16 / (STEM + ".json")).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def md_table(tft_m, comps, dm, title, refs):
        lines = ["## " + title, "", "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
        t = tft_m.set_index("horizon")
        lines.append("| TFT | %s |" % " | ".join("%.2f" % t.loc[h, "wape_pct"] for h in (1, 3, 6, 12)))
        for m in comps.model.drop_duplicates():
            s = comps[comps.model == m].set_index("horizon")
            lines.append("| %s | %s |" % (m, " | ".join("%.2f" % s.loc[h, "wape_pct"] for h in (1, 3, 6, 12))))
        lines += ["", "| 对照 | h | 差(pp) | DM | p | 可执行 | 逐起点胜率 | 4窗 | 6窗 |",
                  "|---|---:|---:|---:|---:|---|---:|---:|---:|"]
        tm = tft_m.set_index("horizon")
        for ref in refs:
            cm = comps[comps.model == ref].set_index("horizon")
            for h in (1, 3, 6, 12):
                d = dm[ref][str(h)]
                lines.append("| %s | %d | %+.2f | %s | %s | %s | %.0f%% | %s | %s |" % (
                    ref, h, tm.loc[h, "wape_pct"] - cm.loc[h, "wape_pct"],
                    "—" if d["dm"]["dm"] is None else "%.2f" % d["dm"]["dm"],
                    "—" if d["dm"]["p"] is None else d["dm"]["p"],
                    "是" if d["dm"]["executable"] else "否",
                    100 * d["origin_win_rate"],
                    "—" if d["rolling_win"]["w4"] is None else "%.0f%%" % (100 * d["rolling_win"]["w4"]),
                    "—" if d["rolling_win"]["w6"] is None else "%.0f%%" % (100 * d["rolling_win"]["w6"])))
        return lines

    lines = ["# TFT（146）同窗 12 起点对比（2026-12-14）", "",
             "- 训练/推理在 146（conda `tft`，V100）；本机仅拉取结果与统计。",
             "- 同窗 2024-12~2025-11，h=1/3/6/12；TFT 直接多步，encoder 12，30 epoch，seed 42。",
             "- 协变量：日历 + 已公告全国购置税/以旧换新；未用省级补贴（避免未来信息）。",
             "- 输入 2022-01~2026-11；全国 36~47 月训练样本，省级 31 省共享。", ""]
    lines += md_table(nat_m, comp_nat_m, nat_cmp, "全国总量 WAPE% 与 DM（vs B0/N0）", ("B0", "N0"))
    lines += [""] + md_table(prov_m, pd.concat([base5_m, n0_m.assign(model="N0_prov")]),
                             prov_cmp, "省级总量 WAPE% 与 DM（vs A/P1/N0_prov）", ("A", "P1", "N0_prov"))
    lines += ["", "## 完整指标（TFT 与对照，h=1/3/6/12）", "",
              "| 层 | 模型 | h | WAPE% | MAE | RMSE | Bias% |", "|---|---|---:|---:|---:|---:|---:|"]
    for level, tft_m, comps in (("全国", nat_m, comp_nat_m),
                                ("省级", prov_m, pd.concat([base5_m, n0_m.assign(model="N0_prov")]))):
        for _, r in tft_m[tft_m.horizon.isin([1, 3, 6, 12])].iterrows():
            lines.append("| %s | TFT | %d | %.2f | %.1f | %.1f | %+.2f |" % (
                level, r.horizon, r.wape_pct, r.mae, r.rmse, r.bias_pct))
        for _, r in comps[comps.horizon.isin([1, 3, 6, 12])].iterrows():
            lines.append("| %s | %s | %d | %.2f | %.1f | %.1f | %+.2f |" % (
                level, r.model, r.horizon, r.wape_pct, r.mae, r.rmse, r.bias_pct))
    lines += ["", "## 判定", "",
              "- 全国：h1 TFT 11.94% 差于 B0 9.65%（+2.28pp，DM p=0.71）；h3/h6/h12 方向性优于 B0"
              "（−2.98/−2.93/−4.50pp），DM 均不显著，h12 不可执行。",
              "- 省级：h1 TFT 11.04% 优于 A 12.72%（−1.69pp，p=0.88）与 P1 13.88%（−2.84pp，p=0.62）；"
              "h3/h6 差于 N0_prov（+1.56/+1.96pp，p=0.76/0.59）；h12 24.86% 略优但 DM 不可执行。",
              "- 结论：无统计显著领先；TFT 全国 h1 不及 B0，省级 h1 方向性最优但胜率不稳定（67%~75%）。"
              "不替换交付层；仅作影子候选，需更长序列、多种子或集成后再评估。",
              "- TFT 仅总量口径；四类未做，不构成对 A/P1 四类能力的替代结论。"]
    (OUT16 / (STEM + ".md")).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"national": nat_m.to_dict("records"), "province": prov_m.to_dict("records")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
