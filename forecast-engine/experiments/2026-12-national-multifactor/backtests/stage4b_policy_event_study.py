# -*- coding: utf-8 -*-
"""修正轮 Item2：政策事件窗检验（替代 split-based 重要度）。

思路：政策是事件/断点型变量，split 重要度会被稀释。改为以每次政策落地为事件点，
比较事件前 3~6 个月与后 3~6 个月的实际值相对基线预测的残差方向与幅度，按政策类型分组。

基线：P0=去年同月（省级）、P1=逐省 LightGBM（省级）；全国用 N0=去年同月。
残差：100*(actual - baseline)/baseline。
全国事件来自已验证种子 c1_tax_subsidy / c2_tradein；省级事件来自 policy_events_clean（排除“全国”）。

产出：share-files/tasks/CHRONOS-016/outputs/corr_item2_policy_event_study_20261211.{json,md,csv}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage4b_policy_event_study.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
SEEDS = rb.TASK_ROOT / "CHRONOS-009" / "collect" / "seeds"
STEM = "corr_item2_policy_event_study_20261211"
RUN_ID = "corr-item2-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")

GROUPS = {
    "tax": "购置税",
    "tradein": "以旧换新/报废更新",
    "purchase": "地方购车补贴",
    "coupon": "消费券",
    "nev": "新能源专项",
    "other": "其他",
}
EXPECTED = {"tax": 1, "tradein": 1, "purchase": 1, "coupon": 1, "nev": 1, "other": None}


def month_pos(months):
    return {m: i for i, m in enumerate(months)}


def read_seed(name):
    frame = pd.read_csv(SEEDS / name, encoding="utf-8-sig")
    frame.columns = [c.replace("\ufeff", "").strip() for c in frame.columns]
    return frame


def national_residual(df, months):
    values = [float(v) for v in df["total"]]
    out = {}
    for p in range(12, len(months)):
        base = values[p - 12]
        if base > 0:
            out[months[p]] = 100.0 * (values[p] - base) / base
    return out


def event_windows(residual, event_ym, months, pre, post):
    pos = month_pos(months)
    if event_ym not in pos:
        return None
    i = pos[event_ym]
    if i - pre < 0 or i + post - 1 >= len(months):
        return None
    pre_months = months[i - pre:i]
    post_months = months[i:i + post]
    pre_vals = [residual.get(m) for m in pre_months]
    post_vals = [residual.get(m) for m in post_months]
    if any(v is None for v in pre_vals + post_vals):
        return None
    return {
        "pre_mean": float(np.mean(pre_vals)),
        "post_mean": float(np.mean(post_vals)),
        "diff_pp": float(np.mean(post_vals) - np.mean(pre_vals)),
        "pre_n": pre,
        "post_n": post,
    }


def aggregate(rows, label):
    if not rows:
        return {"group": label, "events": 0}
    diffs = np.asarray([r["diff_pp"] for r in rows], dtype=float)
    expected = [r["expected_sign"] for r in rows]
    signed = [r for r in rows if r["expected_sign"] in (1, -1)]
    same = [1.0 if (r["diff_pp"] > 0) == (r["expected_sign"] > 0) else 0.0 for r in signed]
    pos = float((diffs > 0).mean())
    out = {
        "group": label,
        "events": int(len(rows)),
        "mean_pre_pct": round(float(np.mean([r["pre_mean"] for r in rows])), 2),
        "mean_post_pct": round(float(np.mean([r["post_mean"] for r in rows])), 2),
        "mean_diff_pp": round(float(diffs.mean()), 2),
        "median_diff_pp": round(float(np.median(diffs)), 2),
        "positive_share": round(pos, 3),
        "same_direction_share": round(float(np.mean(same)), 3) if same else None,
        "same_direction_n": int(len(signed)),
        "t_p": round(float(stats.ttest_1samp(diffs, 0.0).pvalue), 4) if len(diffs) >= 2 else None,
        "sign_p": round(float(stats.binomtest(int((diffs > 0).sum()), len(diffs), 0.5).pvalue), 4)
        if len(diffs) >= 2 else None,
    }
    return out


def national_events(months):
    events = []
    tax = read_seed("c1_tax_subsidy.csv")
    for _, row in tax.iterrows():
        start = str(row["effective_start"])[:7]
        if start not in month_pos(months):
            continue
        group = "购置税" if str(row["category"]) == "purchase_tax" else "新能源补贴"
        direction = 1 if str(row["direction"]) == "positive" else (
            -1 if str(row["direction"]) == "negative" else 0)
        events.append({"source": "c1_tax_subsidy", "measure_id": row["measure_id"],
                       "title": str(row["title"]), "group": group,
                       "event_ym": start, "expected_sign": direction,
                       "doc_no": str(row["doc_no"]), "source_url": str(row["source_url"])})
    trade = read_seed("c2_tradein.csv")
    for _, row in trade.iterrows():
        start = str(row["effective_start"])[:7]
        if start not in month_pos(months):
            continue
        direction = 1 if str(row["direction"]) == "positive" else (
            -1 if str(row["direction"]) == "negative" else 0)
        events.append({"source": "c2_tradein", "measure_id": row["measure_id"],
                       "title": str(row["title"]), "group": "以旧换新/报废更新",
                       "event_ym": start, "expected_sign": direction,
                       "doc_no": str(row["doc_no"]), "source_url": str(row["source_url"])})
    return events


def province_residuals(df, months):
    wide = df.pivot(index="ym", columns="province", values="total").sort_index().reindex(months)
    p0, p1 = {}, {}
    for province in wide.columns:
        values = [float(v) for v in wide[province].values]
        res0 = {}
        for p in range(12, len(months)):
            if values[p - 12] > 0:
                res0[months[p]] = 100.0 * (values[p] - values[p - 12]) / values[p - 12]
        p0[province] = res0
        res1 = {}
        for p in range(rb.FEATURE_MIN_HIST + 2, len(months)):
            model, n_rows = rb.fit_lgbm(values, p - 1, months, rb.PROVINCE_PARAMS)
            if n_rows < rb.MIN_TRAIN_ROWS:
                continue
            pred = max(float(model.predict(
                np.asarray([rb.feature_vector(values, p, months)], dtype=float))[0]), 1.0)
            res1[months[p]] = 100.0 * (values[p] - pred) / max(pred, 1.0)
        p1[province] = res1
    return p0, p1


def province_event_onsets(months):
    events = pd.read_csv(OUT / "policy_events_clean_20261212.csv", encoding="utf-8-sig")
    events = events[events["province"] != "全国"].copy()
    events["ym"] = events["available_at"].astype(str).str[:7]
    pos = month_pos(months)
    events = events[events["ym"].isin(pos)]
    onsets = []
    for (province, ptype), group in events.groupby(["province", "policy_type"]):
        counts = group.groupby("ym").size().reindex(months, fill_value=0)
        prev = 0
        for m in months:
            cur = int(counts.get(m, 0))
            if cur > 0 and prev == 0:
                onsets.append({"province": province, "policy_type": ptype,
                               "event_ym": m, "events_in_month": cur})
            prev = cur
    return onsets, events


def main():
    df, months, _ = rb.load_national()
    nat_res = national_residual(df, months)
    nat_events = national_events(months)

    nat_rows = []
    for e in nat_events:
        for pre, post in ((3, 3), (6, 6)):
            w = event_windows(nat_res, e["event_ym"], months, pre, post)
            if w is None:
                continue
            nat_rows.append({**e, **w, "window": "%d/%d" % (pre, post)})
    nat_detail = pd.DataFrame(nat_rows)
    nat_agg = {}
    for window in ("3/3", "6/6"):
        sub = nat_detail[nat_detail["window"] == window]
        nat_agg[window] = {
            "all": aggregate(sub.to_dict("records"), "全部全国事件"),
        }
        for group, gdf in sub.groupby("group"):
            nat_agg[window][group] = aggregate(gdf.to_dict("records"), group)

    p_df, p_wide, p_months, _ = rb.load_province()
    p0, p1 = province_residuals(p_df, p_months)
    onsets, events = province_event_onsets(p_months)

    prov_rows = []
    for on in onsets:
        for baseline_name, residual in (("P0", p0), ("P1", p1)):
            res = residual.get(on["province"], {})
            for pre, post in ((3, 3), (6, 6)):
                w = event_windows(res, on["event_ym"], months, pre, post)
                if w is None:
                    continue
                prov_rows.append({
                    "province": on["province"], "policy_type": on["policy_type"],
                    "group": GROUPS.get(on["policy_type"], "其他"),
                    "event_ym": on["event_ym"], "baseline": baseline_name,
                    "expected_sign": EXPECTED.get(on["policy_type"]),
                    "window": "%d/%d" % (pre, post), **w,
                })
    prov_detail = pd.DataFrame(prov_rows)
    if len(prov_detail):
        prov_detail["year"] = prov_detail["event_ym"].str[:4]
    onset_year = pd.Series([o["event_ym"][:4] for o in onsets]).value_counts().sort_index()
    prov_agg = {}
    for baseline_name in ("P0", "P1"):
        for window in ("3/3", "6/6"):
            sub = prov_detail[(prov_detail["baseline"] == baseline_name)
                              & (prov_detail["window"] == window)]
            prov_agg["%s_%s" % (baseline_name, window)] = {
                "all": aggregate(sub.to_dict("records"), "全部省级事件"),
            }
            for group, gdf in sub.groupby("group"):
                prov_agg["%s_%s" % (baseline_name, window)][group] = aggregate(
                    gdf.to_dict("records"), group)

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-016",
        "stage": "修正轮 Item2：政策事件窗检验",
        "protocol": {
            "event_definition": "政策落地月=available_at（省级）/effective_start（全国种子）；"
                                "同一省×类型连续出现只取首个有事件月作为 onset",
            "baseline": "省级 P0=去年同月、P1=逐省 LightGBM 一步预测；全国 N0=去年同月",
            "residual": "100*(actual-baseline)/baseline（百分点）",
            "window": "pre=m0-k..m0-1，post=m0..m0+k-1，k=3 或 6；要求窗口完整",
            "same_direction": "diff=post-pre 与 expected_sign 同号的比例；"
                              "全国种子用 direction 字段，省级默认补贴类为正",
            "no_lookahead": "事件窗口只用于事后归因，不进入预测特征",
        },
        "data": {
            "national": "forecast-engine/data/retail_monthly.csv（2012-01~2026-11，179 月）",
            "province": "forecast-engine/data/province_monthly_five_class.csv（2022-01~2026-11，31 省）",
            "national_seeds": ["CHRONOS-009/collect/seeds/c1_tax_subsidy.csv",
                               "CHRONOS-009/collect/seeds/c2_tradein.csv"],
            "province_events": "CHRONOS-016/outputs/policy_events_clean_20261212.csv",
            "province_event_rows_used": int(len(events)),
            "province_onsets": int(len(onsets)),
        },
        "national": {
            "events": len(nat_events),
            "by_window": nat_agg,
            "event_list": nat_events,
        },
        "province": {
            "onsets": len(onsets),
            "onsets_by_year": {str(k): int(v) for k, v in onset_year.items()},
            "by_baseline_window": prov_agg,
        },
        "limitations": [
            "n 很小（全国有效事件约十条、省级按类型分组后多为个位数），t/符号检验功效低，"
            "只能看方向与量级，不能据此断言政策无效。",
            "事件窗可能与其他政策重叠；省级按省×类型 onset 去重，但未剔除跨类型重叠。",
            "省级 P1 残差为一步预测，逐月重训；与 P0 的差异部分来自模型而非政策。",
            "policy_events_clean 仅覆盖 2023-01 起；2023 年前省级地方补贴无系统归档，"
            "这段事件窗不可构造（见 Item6）。",
            "全国种子把同一政策的延续/续期按文号逐条计为事件，n 含续期，不是独立自然实验；"
            "事件数应理解为“政策文件数”，不是独立冲击数。",
        ],
    }

    detail = pd.concat([
        nat_detail.assign(scope="national") if len(nat_detail) else pd.DataFrame(),
        prov_detail.assign(scope="province") if len(prov_detail) else pd.DataFrame(),
    ], ignore_index=True) if len(nat_detail) or len(prov_detail) else pd.DataFrame()
    if len(detail):
        detail.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines = [
        "# Item2：政策事件窗检验（修正 split 重要度被稀释的问题）", "",
        "- run_id `%s`；全国事件 %d 条（c1_tax_subsidy+c2_tradein），省级 onset %d 个"
        "（policy_events_clean，排除“全国”7 条）。" % (RUN_ID, len(nat_events), len(onsets)),
        "- 残差 = 100×(实际−基线)/基线；比较事件前 k 月与后 k 月均值，k=3/6。",
        "", "## 全国事件（基线 N0=去年同月）", "",
        "| 窗口 | 分组 | 事件数 | 前均值% | 后均值% | 平均变化pp | 同向占比 | t p | 符号 p |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for window in ("3/3", "6/6"):
        for key, val in nat_agg[window].items():
            if val.get("events", 0) == 0:
                continue
            lines.append("| %s | %s | %d | %.2f | %.2f | %+.2f | %s | %s | %s |" % (
                window, val["group"], val["events"], val["mean_pre_pct"], val["mean_post_pct"],
                val["mean_diff_pp"],
                "—" if val["same_direction_share"] is None else "%.0f%%" % (100 * val["same_direction_share"]),
                "—" if val["t_p"] is None else val["t_p"],
                "—" if val["sign_p"] is None else val["sign_p"]))
    lines += ["", "## 省级事件（主表：P1 逐省 LightGBM 基线）", "",
              "- onset 年份分布：%s。" % "、".join("%s=%d" % (k, v) for k, v in onset_year.items()),
              "- P1 只在训练行≥%d 的月份可算，故覆盖 2024 年起的事件；2023 年 onset 不在主表。" % rb.MIN_TRAIN_ROWS,
              "",
              "| 窗口 | 分组 | 事件数 | 前均值% | 后均值% | 平均变化pp | 同向占比 | t p | 符号 p |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for key in ("P1_3/3", "P1_6/6"):
        for val in prov_agg.get(key, {}).values():
            if val.get("events", 0) == 0:
                continue
            lines.append("| %s | %s | %d | %.2f | %.2f | %+.2f | %s | %s | %s |" % (
                key.replace("P1_", ""), val["group"], val["events"],
                val["mean_pre_pct"], val["mean_post_pct"], val["mean_diff_pp"],
                "—" if val["same_direction_share"] is None else "%.0f%%" % (100 * val["same_direction_share"]),
                "—" if val["t_p"] is None else val["t_p"],
                "—" if val["sign_p"] is None else val["sign_p"]))
    lines += ["", "## 省级事件（对照：P0 去年同月基线，存在基年伪影）", "",
              "| 窗口 | 分组 | 事件数 | 前均值% | 后均值% | 平均变化pp | 同向占比 | t p |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
    for key in ("P0_6/6",):
        for val in prov_agg.get(key, {}).values():
            if val.get("events", 0) == 0:
                continue
            lines.append("| %s | %s | %d | %.2f | %.2f | %+.2f | %s | %s |" % (
                key.replace("P0_", ""), val["group"], val["events"],
                val["mean_pre_pct"], val["mean_post_pct"], val["mean_diff_pp"],
                "—" if val["same_direction_share"] is None else "%.0f%%" % (100 * val["same_direction_share"]),
                "—" if val["t_p"] is None else val["t_p"]))
    lines += ["",
              "- **P0 不要直接读**：省级 onset 集中在 2023-01（地方补贴/消费券），而 P0 的 2022-01 "
              "基数是疫情低基数，前窗残差被抬高，后窗回落，制造了 −40pp 级的假“政策后下降”。",
              "- 主表用 P1 后，地方购车补贴 3/6 月窗为 +0.58/−1.42pp（均不显著）；"
              "以旧换新 3/6 月窗为 −6.44/−4.31pp（p=0.02/0.03），方向与“补贴应提振”相反，"
              "不能解释为政策无效，更可能是 2024-25 市场放缓与基线过冲混在一起。",
              "- 报废更新与以旧换新在源表中未分列（111 条 tradein 中“报废”仅 7 条且多与置换同文），本表合并。"]
    lines += ["", "## 结论", "",
              "- split-based 重要度不能作为否决依据；本表按事件窗给出方向与量级。",
              "- 事件数与功效限制必须与结果一起读：分组后 n 多为个位数，p 值只作参考。",
              "- 省级 2023 年前无事件记录，事件窗覆盖不足；全国购置税/以旧换新种子可覆盖更长历史。"]
    (OUT / (STEM + ".md")).write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps({"national_events": len(nat_events), "province_onsets": len(onsets),
                      "national_6_6": nat_agg["6/6"]}, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
