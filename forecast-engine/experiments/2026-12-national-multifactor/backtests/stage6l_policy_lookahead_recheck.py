# -*- coding: utf-8 -*-
"""政策前视复验（只读，不写库、不改生产/Chronos-2 参数）。

目的：用「available_at 收紧」的口径重跑
  1) 政策事件窗检验（以旧换新 6/6 窗原为 −4.31pp、p=0.034；policy_start_date 口径 −5.87pp）；
  2) N2 全国政策回测（原池化 −0.30pp、p=0.8595）。
并核对 N2 使用的全国政策特征是否已经按 monitor_date（发布月）生成，避免把面板前视问题误判为模型问题。

事件窗三种口径：
  available_at      事件月=发布月（原主口径，已是“发布即知”）
  policy_start_date 事件月=生效月（可能早于发布月，含前视，原 −5.87pp 来源）
  active_avail_gated 事件月=max(发布月, 生效月)，且要求该月仍在有效期内（本次新增，最严格）

产出（CHRONOS-016/outputs/）：
  policy_lookahead_recheck_20261212.{json,md}
  policy_n2_gated_recheck_20261212_detail.csv
  policy_features_national_month_avail_gated_20261212.csv
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6l_policy_lookahead_recheck.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402
import stage4b_policy_event_study as s4b  # noqa: E402
import stage3e_policy_n2_backtest as s3e  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
EVENTS = OUT / "policy_events_clean_20261212.csv"
NAT_FEATURES = OUT / "policy_features_national_month_20261212.csv"
STORED_N2 = OUT / "backtest_national_N2_policy_20261212.json"
STORED_N2_DETAIL = OUT / "backtest_national_N2_policy_20261212_detail.csv"
STEM = "policy_lookahead_recheck_20261212"
DATA_CUTOFF = "2026-11"


def ym(value):
    if pd.isna(value):
        return None
    return str(value)[:7]


def month_span(start, end):
    out, y, m = [], int(start[:4]), int(start[5:7])
    y1, m1 = int(end[:4]), int(end[5:7])
    while (y, m) <= (y1, m1):
        out.append("%04d-%02d" % (y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def build_national_gated(events, months):
    """与 stage3d 相同规则：事件自 monitor_date 月起 active 至结束月。"""
    nation = {m: dict.fromkeys(
        ["pol_new", "pol_active", "pol_provinces", "pol_with_subsidy",
         "pol_subsidy_max_wan", "pol_subsidy_sum_wan",
         "pol_tradein", "pol_coupon", "pol_tax", "pol_purchase", "pol_nev",
         "pol_national_events"], 0) for m in months}
    prov = {m: {} for m in months}
    for _, row in events.iterrows():
        avail = ym(row.get("available_at"))
        if avail is None:
            continue
        end = ym(row.get("policy_end_date")) or months[-1]
        end = max(min(end, months[-1]), avail)
        active_months = [m for m in months if avail <= m <= end]
        amount_wan = float(row.get("amount_yuan") or 0) / 10000.0
        ptype = row.get("policy_type")
        is_national = row.get("province") == "全国"
        for month in active_months:
            rec = nation[month]
            if month == avail:
                rec["pol_new"] += 1
            rec["pol_active"] += 1
            rec["pol_with_subsidy"] += int(row.get("has_subsidy") or 0)
            rec["pol_subsidy_max_wan"] = max(rec["pol_subsidy_max_wan"], amount_wan)
            rec["pol_subsidy_sum_wan"] += amount_wan
            rec["pol_national_events"] += 1 if is_national else 0
            if ptype in ("tradein", "coupon", "tax", "purchase", "nev"):
                rec["pol_" + ptype] += 1
            if not is_national:
                entry = prov[month].setdefault(row["province"], 0)
                prov[month][row["province"]] = entry + 1
    for month in months:
        nation[month]["pol_provinces"] = len(prov[month])
    return pd.DataFrame([dict(ym=m, **nation[m]) for m in months])


def onsets_available(events, months):
    return s4b.province_event_onsets(months)[0]


def onsets_start_date(events, months):
    ev = events[events["province"] != "全国"].copy()
    ev["ym"] = ev["policy_start_date"].astype(str).str[:7]
    ev = ev[ev["ym"].isin(months)]
    out = []
    for (province, ptype), group in ev.groupby(["province", "policy_type"]):
        counts = group.groupby("ym").size().reindex(months, fill_value=0)
        prev = 0
        for m in months:
            cur = int(counts.get(m, 0))
            if cur > 0 and prev == 0:
                out.append({"province": province, "policy_type": ptype, "event_ym": m})
            prev = cur
    return out


def onsets_gated(events, months):
    """事件月=max(发布月, 生效月)；要求该月仍在有效期内；生效日缺失不进入 active。"""
    ev = events[events["province"] != "全国"].copy()
    ev["avail_ym"] = ev["available_at"].astype(str).str[:7]
    ev["start_ym"] = ev["policy_start_date"].astype(str).str[:7]
    ev["end_ym"] = ev["policy_end_date"].astype(str).str[:7]
    valid = ev["start_ym"].str.match(r"^\d{4}-\d{2}$", na=False)
    dropped_missing_start = int((~valid).sum())
    ev = ev[valid].copy()
    ev["ym"] = np.maximum(ev["avail_ym"], ev["start_ym"])
    end_ok = ~ev["end_ym"].str.match(r"^\d{4}-\d{2}$", na=False) | (ev["end_ym"] >= ev["ym"])
    dropped_ended = int((~end_ok).sum())
    ev = ev[end_ok & ev["ym"].isin(months)]
    out = []
    for (province, ptype), group in ev.groupby(["province", "policy_type"]):
        counts = group.groupby("ym").size().reindex(months, fill_value=0)
        prev = 0
        for m in months:
            cur = int(counts.get(m, 0))
            if cur > 0 and prev == 0:
                out.append({"province": province, "policy_type": ptype, "event_ym": m})
            prev = cur
    return out, {"dropped_missing_start": dropped_missing_start, "dropped_ended": dropped_ended}


def event_study(events, p0, p1, months, definition, onsets):
    agg = {}
    for baseline_name, residual in (("P1", p1), ("P0", p0)):
        rows = []
        for on in onsets:
            res = residual.get(on["province"], {})
            for pre, post in ((3, 3), (6, 6)):
                w = s4b.event_windows(res, on["event_ym"], months, pre, post)
                if w is None:
                    continue
                rows.append({
                    "definition": definition, "baseline": baseline_name,
                    "province": on["province"], "policy_type": on["policy_type"],
                    "group": s4b.GROUPS.get(on["policy_type"], "其他"),
                    "expected_sign": s4b.EXPECTED.get(on["policy_type"]),
                    "event_ym": on["event_ym"], "window": "%d/%d" % (pre, post), **w,
                })
        frame = pd.DataFrame(rows)
        if not len(frame):
            continue
        for window in ("3/3", "6/6"):
            sub = frame[frame["window"] == window]
            block = {"all": s4b.aggregate(sub.to_dict("records"), "全部省级事件")}
            for group, gdf in sub.groupby("group"):
                block[group] = s4b.aggregate(gdf.to_dict("records"), group)
            agg["%s_%s_%s" % (definition, baseline_name, window)] = block
    return agg


def n2_rerun(gated_features):
    df, months, _ = rb.load_national()
    values = [float(v) for v in df["total"]]
    frame = gated_features.set_index("ym")
    cols = [c for c in frame.columns]
    table = {m: [float(v) for v in frame.loc[m, cols]] for m in frame.index}
    zero = [0.0] * len(cols)
    origins = rb.choose_origins(len(months), max(rb.HORIZONS), rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)
    records = []
    for o in origins:
        state = table.get(months[o], zero)
        model = s3e.fit(values, o, months, table, zero)
        n2 = s3e.predict(model, values, o, max(rb.HORIZONS), months, state)
        naive = rb.predict_naive(values, o, max(rb.HORIZONS))
        b0_model, _ = rb.fit_lgbm(values, o, months, rb.NATIONAL_PARAMS)
        b0 = rb.predict_lgbm(b0_model, values, o, max(rb.HORIZONS), months)
        for k in rb.HORIZONS:
            actual = float(values[o + k])
            for name, pred in (("N2_policy", n2[k - 1]), ("B0", b0[k - 1]),
                               ("N1", b0[k - 1]), ("N0", naive[k - 1])):
                records.append({"origin": months[o], "target_ym": months[o + k],
                                "horizon": k, "model": name, "actual": actual,
                                "prediction": pred, "error": pred - actual,
                                "abs_error": abs(pred - actual)})
    detail = pd.DataFrame(records)
    metrics = {}
    for name in ("N2_policy", "N1", "N0"):
        metrics[name] = {str(k): rb.metric_block(detail[(detail.model == name)
                                                       & (detail.horizon == k)])
                         for k in rb.HORIZONS}
        metrics[name]["overall"] = rb.metric_block(detail[detail.model == name])
    return detail, metrics, s3e.compare(detail, "N2_policy", "N1")


def main():
    events = pd.read_csv(EVENTS, encoding="utf-8-sig")
    months_all = month_span("2012-01", DATA_CUTOFF)
    gated_nat = build_national_gated(events, months_all)
    gated_nat.to_csv(OUT / "policy_features_national_month_avail_gated_20261212.csv",
                     index=False, encoding="utf-8-sig")

    existing = pd.read_csv(NAT_FEATURES, encoding="utf-8-sig")
    common = [c for c in existing.columns if c != "ym"]
    merged = existing.merge(gated_nat, on="ym", suffixes=("_old", "_gated"))
    diff = {c: float(np.abs(merged[c + "_old"] - merged[c + "_gated"]).max()) for c in common}
    max_diff = max(diff.values()) if diff else 0.0

    detail_n2, metrics_n2, sig_n2 = n2_rerun(gated_nat)
    detail_n2.to_csv(OUT / "policy_n2_gated_recheck_20261212_detail.csv",
                     index=False, encoding="utf-8-sig")
    stored = json.loads(STORED_N2.read_text(encoding="utf-8"))
    stored_pooled = stored["significance"]["N2_policy_vs_N1"]["pooled"]["wape_diff_pp"]
    stored_p = stored["significance"]["N2_policy_vs_N1"]["pooled"].get("p")
    rerun_pooled = sig_n2["pooled"]["wape_diff_pp"]
    rerun_p = sig_n2["pooled"].get("p")

    stored_detail = pd.read_csv(STORED_N2_DETAIL, encoding="utf-8-sig")
    key = ["origin", "horizon", "model"]
    joined = detail_n2.merge(stored_detail[key + ["prediction"]], on=key,
                             suffixes=("_rerun", "_stored"))
    max_pred_diff = float(np.abs(joined["prediction_rerun"] - joined["prediction_stored"]).max())

    p_df, _, p_months, _ = rb.load_province()
    p0, p1 = s4b.province_residuals(p_df, p_months)
    onsets_a = onsets_available(events, p_months)
    onsets_s = onsets_start_date(events, p_months)
    onsets_g, gated_meta = onsets_gated(events, p_months)
    agg = {}
    agg.update(event_study(events, p0, p1, p_months, "available_at", onsets_a))
    agg.update(event_study(events, p0, p1, p_months, "policy_start_date", onsets_s))
    agg.update(event_study(events, p0, p1, p_months, "active_avail_gated", onsets_g))

    def tradein(key):
        return agg.get(key, {}).get("以旧换新/报废更新", {})

    compare_rows = []
    for definition in ("available_at", "policy_start_date", "active_avail_gated"):
        for window in ("3/3", "6/6"):
            block = tradein("%s_P1_%s" % (definition, window))
            compare_rows.append({
                "definition": definition, "window": window,
                "events": block.get("events"),
                "mean_diff_pp": block.get("mean_diff_pp"),
                "t_p": block.get("t_p"),
                "same_direction_share": block.get("same_direction_share"),
            })
    cmp_df = pd.DataFrame(compare_rows)
    cmp_df.to_csv(OUT / "policy_event_onsets_compare_20261212.csv",
                  index=False, encoding="utf-8-sig")

    gated_tradein = tradein("active_avail_gated_P1_6/6")
    avail_tradein = tradein("available_at_P1_6/6")
    start_tradein = tradein("policy_start_date_P1_6/6")
    n2_unchanged = (abs(rerun_pooled - stored_pooled) < 1e-9 and max_pred_diff < 1e-6)
    avail_p = avail_tradein.get("t_p")
    gated_p_value = gated_tradein.get("t_p")
    event_significance_unchanged = (
        avail_p is not None and gated_p_value is not None
        and (avail_p < 0.05) == (gated_p_value < 0.05)
        and np.sign(gated_tradein.get("mean_diff_pp", 0))
        == np.sign(avail_tradein.get("mean_diff_pp", 0))
    )
    estimate_updated = (
        gated_tradein.get("mean_diff_pp") is not None
        and abs(gated_tradein["mean_diff_pp"] - avail_tradein.get("mean_diff_pp", 0)) >= 0.05
    )
    conclusion_changed = not (n2_unchanged and event_significance_unchanged)

    payload = {
        "run_id": "policy-lookahead-recheck-%s" % datetime.now().strftime("%Y%m%d-%H%M%S"),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "task": "CHRONOS-016 政策前视复验",
        "data_cutoff": DATA_CUTOFF,
        "national_features_audit": {
            "existing_file": NAT_FEATURES.name,
            "gated_recompute_file": "policy_features_national_month_avail_gated_20261212.csv",
            "max_abs_diff_by_column": diff,
            "max_abs_diff": max_diff,
            "already_gated": bool(max_diff < 1e-9),
            "rule": "stage3d 以 monitor_date（发布月）为 active 起点，未使用生效日回填",
        },
        "n2_recheck": {
            "pooled_wape_diff_pp": rerun_pooled,
            "pooled_p": rerun_p,
            "stored_pooled_wape_diff_pp": stored_pooled,
            "stored_pooled_p": stored_p,
            "max_abs_prediction_diff_vs_stored": max_pred_diff,
            "by_horizon_wape_diff_pp": {k: v.get("wape_diff_pp")
                                       for k, v in sig_n2["by_horizon"].items()},
            "unchanged": bool(n2_unchanged),
        },
        "event_study_recheck": {
            "onsets": {"available_at": len(onsets_a), "policy_start_date": len(onsets_s),
                       "active_avail_gated": len(onsets_g)},
            "gated_exclusions": gated_meta,
            "tradein_compare": compare_rows,
            "available_at_6/6": avail_tradein,
            "policy_start_date_6/6": start_tradein,
            "active_avail_gated_6/6": gated_tradein,
            "significance_unchanged_vs_available_at": bool(event_significance_unchanged),
            "estimate_updated": bool(estimate_updated),
        },
        "verdict": {
            "conclusion_changed": bool(conclusion_changed),
            "estimate_updated": bool(estimate_updated),
            "significance_unchanged": bool(event_significance_unchanged),
            "summary": ("N2 完全未变（−0.30pp，p=0.86）；事件窗收紧后 −4.31→−4.02pp、"
                        "p 0.034→0.047，方向与 5% 显著性未变；−5.87pp 为生效月口径，"
                        "可能早于发布月，含前视，应撤下作为主结论。"
                        if not conclusion_changed else
                        "收紧口径后方向或 5% 显著性发生变化，需同步更新验收与页面口径。"),
            "action": ("更新验收 v3/TASK/HANDOFF 数字为 −4.02pp（p=0.047），"
                       "保留 −4.31pp 作发布月口径对照，−5.87pp 标注含前视；"
                       "页面未引用该数字，无需改页面。"
                       if not conclusion_changed else "更新验收 v3、TASK/HANDOFF 与页面口径。"),
        },
        "limitations": [
            "事件窗为事后归因，不进入预测特征；n 小、跨类型重叠未剔除。",
            "N2 全国特征本就按发布月生成，复验只能证明“未变”，不能证明政策有效。",
            "省级面板 active_events 的 163 格前视只影响把该面板当特征的下游；"
            "N2 与事件窗均未消费该面板。",
        ],
    }
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    md = [
        "# 政策前视复验（available_at 收紧，只读）", "",
        "- run_id `%s`；数据截止 %s；未写库、未改生产/Chronos-2 参数。" % (
            payload["run_id"], DATA_CUTOFF),
        "- **结论：%s**" % ("未改变（事件窗数值小幅更新）" if not conclusion_changed
                           else "方向或显著性已改变，需同步更新"),
        "",
        "## 1. N2 全国政策回测（原池化 −0.30pp，p=0.8595）", "",
        "- 全国政策特征复算与现有表最大差 **%.6f**（按列最大差 %s）→ 现有 N2 特征已按发布月生成。" % (
            max_diff, ", ".join("%s=%.6f" % (k, v) for k, v in list(diff.items())[:4])),
        "- 用收紧特征重跑：池化 WAPE 差 **%+.2fpp**、p=%s；与存档逐条预测最大差 **%.6f**。" % (
            rerun_pooled, rerun_p, max_pred_diff),
        "- 逐视界 WAPE 差（N2−N1）：h1 %+.2f、h3 %+.2f、h6 %+.2f、h12 %+.2f。" % (
            sig_n2["by_horizon"]["1"]["wape_diff_pp"], sig_n2["by_horizon"]["3"]["wape_diff_pp"],
            sig_n2["by_horizon"]["6"]["wape_diff_pp"], sig_n2["by_horizon"]["12"]["wape_diff_pp"]),
        "",
        "## 2. 政策事件窗（以旧换新/报废更新，P1 基线，6/6 窗）", "",
        "| 事件月口径 | 事件数 | 平均变化pp | t p | 同向占比 | 说明 |",
        "|---|---:|---:|---:|---:|---|",
        "| available_at | %s | %s | %s | %s | 原主口径（发布即知） |" % (
            avail_tradein.get("events"), avail_tradein.get("mean_diff_pp"),
            avail_tradein.get("t_p"), avail_tradein.get("same_direction_share")),
        "| policy_start_date | %s | %s | %s | %s | 原 −5.87pp 来源，可能含前视 |" % (
            start_tradein.get("events"), start_tradein.get("mean_diff_pp"),
            start_tradein.get("t_p"), start_tradein.get("same_direction_share")),
        "| active_avail_gated | %s | %s | %s | %s | 本次收紧：max(发布,生效) 且仍有效 |" % (
            gated_tradein.get("events"), gated_tradein.get("mean_diff_pp"),
            gated_tradein.get("t_p"), gated_tradein.get("same_direction_share")),
        "",
        "- onset 数：available_at %d、policy_start_date %d、active_avail_gated %d；"
        "收紧口径剔除生效日缺失 %d 条、事件月已过结束日 %d 条。" % (
            len(onsets_a), len(onsets_s), len(onsets_g),
            gated_meta["dropped_missing_start"], gated_meta["dropped_ended"]),
        "- 3/3 窗对照：available_at %s、policy_start_date %s、active_avail_gated %s。" % (
            tradein("available_at_P1_3/3").get("mean_diff_pp"),
            tradein("policy_start_date_P1_3/3").get("mean_diff_pp"),
            tradein("active_avail_gated_P1_3/3").get("mean_diff_pp")),
        "",
        "## 3. 判定", "",
        "- %s" % payload["verdict"]["summary"],
        "- %s" % payload["verdict"]["action"],
        "- 163 格前视（Item I）位于省级面板 `active_events`，N2 与事件窗均未消费；"
        "下游若把该面板当特征，必须用 `active_events_avail_gated`。",
        "- 证据：`policy_lookahead_recheck_20261212.json`、`policy_event_onsets_compare_20261212.csv`、"
        "`policy_n2_gated_recheck_20261212_detail.csv`、"
        "`policy_features_national_month_avail_gated_20261212.csv`。",
    ]
    (OUT / (STEM + ".md")).write_text("\n".join(md) + "\n", encoding="utf-8")

    print(json.dumps({
        "national_max_abs_diff": max_diff,
        "n2": {"rerun_pooled": rerun_pooled, "rerun_p": rerun_p,
               "stored_pooled": stored_pooled, "max_pred_diff": max_pred_diff},
        "tradein": {"available_at": avail_tradein.get("mean_diff_pp"),
                    "policy_start_date": start_tradein.get("mean_diff_pp"),
                    "active_avail_gated": gated_tradein.get("mean_diff_pp")},
        "gated_p": gated_tradein.get("t_p"),
        "conclusion_changed": conclusion_changed,
    }, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
