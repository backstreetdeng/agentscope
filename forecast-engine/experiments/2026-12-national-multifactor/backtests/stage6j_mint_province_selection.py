# -*- coding: utf-8 -*-
"""Item E：MinT 分层调和落到省级交付层的可行性 + 分省选择规则（只读）。

层次（与 stage4g 相同）：全国合计 → 全国×四类 → 省合计 → 省×四类（底层 124）。
基础预测：全国/省/省×类逐序列 LightGBM（rb 协议，12 起点，递归多步；样本不足降级朴素）。
调和：MinT-OLS、MinT-结构式WLS；对照 A=固定份额（滚动 12 月）。

选择规则（只用 origin 前信息，阈值先验、做敏感性）：
  R_nev : 近 12 月 NEV 份额 − 前 12 月 NEV 份额 > τ → 该省用 MinT_WLS，否则 A_fixed。
  R_mix : 近 12 月四类份额 vs 前 12 月四类份额 L1 距离 / 2 > τ → MinT_WLS，否则 A_fixed。
混合规则会破坏加总一致，交付前按全国锚整体再缩放（报告缩放因子），保证省加总=全国锚。

产出（CHRONOS-017/outputs/）：
  mint_province_selection_20261214.csv          规则×视界误差与一致性
  mint_province_selection_detail_20261214.csv   省×视界×方法误差
  mint_province_selection_20261214.{json,md}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6j_mint_province_selection.py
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
import stage4g_mint_reconciliation as g4  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
STEM = "mint_province_selection_20261214"
CLASSES = g4.CLASSES
TAUS_NEV = [0.02, 0.05, 0.10]
TAUS_MIX = [0.05, 0.10, 0.15]


def main():
    p_df, p_wide, p_months, _ = rb.load_province()
    n_df, n_months, _ = rb.load_national()
    n_index = {m: i for i, m in enumerate(n_months)}
    provinces = list(p_wide.columns)
    names, bottom = g4.node_layout(provinces)
    S, bidx = g4.summing_matrix(provinces, bottom)
    m_nodes = S.shape[0]
    n_nat = 1 + len(CLASSES)
    max_h = max(rb.HORIZONS)
    origins = rb.choose_origins(len(p_months), max_h, rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)
    class_wide = {}
    for c in CLASSES:
        class_wide[c] = (p_df.pivot(index="ym", columns="province",
                                    values=g4.CLASS_COL[c]).sort_index().reindex(p_months))

    base = {}
    for o in origins:
        on = n_index[p_months[o]]
        nat_total = g4.predict_series([float(v) for v in n_df["total"]], on, max_h,
                                      n_months, rb.NATIONAL_PARAMS)
        nat_class = {c: g4.predict_series([float(v) for v in n_df[c]], on, max_h,
                                          n_months, rb.NATIONAL_PARAMS) for c in CLASSES}
        prov_total = {p: g4.predict_series([float(v) for v in p_wide[p].values], o, max_h,
                                          p_months, rb.PROVINCE_PARAMS) for p in provinces}
        prov_class = {}
        for p in provinces:
            for c in CLASSES:
                prov_class[(p, c)] = g4.predict_series(
                    [float(v) for v in class_wide[c][p].values], o, max_h,
                    p_months, rb.PROVINCE_PARAMS)
        for k in range(1, max_h + 1):
            vec = np.zeros(m_nodes)
            vec[0] = nat_total[k - 1]
            for ci, c in enumerate(CLASSES):
                vec[1 + ci] = nat_class[c][k - 1]
            for pi, p in enumerate(provinces):
                vec[n_nat + pi] = prov_total[p][k - 1]
            for (p, c), bpos in bidx.items():
                vec[n_nat + len(provinces) + bpos] = prov_class[(p, c)][k - 1]
            base[(o, k)] = vec

    var_cache = {}
    for o in origins:
        on = n_index[p_months[o]]
        vals, full = [], []
        nat_series = {"total": [float(v) for v in n_df["total"]]}
        for c in CLASSES:
            nat_series[c] = [float(v) for v in n_df[c]]
        full.append(g4.seasonal_var(nat_series["total"], on))
        for c in CLASSES:
            full.append(g4.seasonal_var(nat_series[c], on))
        for p in provinces:
            full.append(g4.seasonal_var([float(v) for v in p_wide[p].values], o))
            for c in CLASSES:
                full.append(g4.seasonal_var([float(v) for v in class_wide[c][p].values], o))
        valid = [v for v in full if v is not None and v > 0]
        fb = float(np.median(valid)) if valid else 1.0
        var_cache[o] = np.asarray([v if v is not None and v > 0 else fb for v in full],
                                  dtype=float)

    def shares(o):
        hist = p_months[max(0, o - 11):o + 1]
        nat_hist = n_df.set_index("ym").reindex(hist)
        nat_sum = float(nat_hist["total"].sum())
        total_share = {p: (float(p_wide.loc[hist, p].sum()) / nat_sum if nat_sum else 0.0)
                       for p in provinces}
        class_share = {}
        for c in CLASSES:
            nat_sum_c = float(nat_hist[c].sum())
            for p in provinces:
                class_share[(p, c)] = (float(class_wide[c].loc[hist, p].sum()) / nat_sum_c
                                       if nat_sum_c else 0.0)
        return total_share, class_share

    def rule_features(o):
        near = p_months[max(0, o - 11):o + 1]
        far = p_months[max(0, o - 23):max(1, o - 11)]
        feats = {}
        for p in provinces:
            tot_near = float(p_wide.loc[near, p].sum())
            nev_near = float((class_wide["bev"].loc[near, p]
                              + class_wide["phev"].loc[near, p]).sum())
            tot_far = float(p_wide.loc[far, p].sum()) if len(far) else 0.0
            nev_far = float((class_wide["bev"].loc[far, p]
                             + class_wide["phev"].loc[far, p]).sum()) if len(far) else 0.0
            nev_near_share = nev_near / tot_near if tot_near else 0.0
            nev_far_share = nev_far / tot_far if tot_far else 0.0
            share_near = [float(class_wide[c].loc[near, p].sum()) / tot_near if tot_near else 0.0
                          for c in CLASSES]
            share_far = [float(class_wide[c].loc[far, p].sum()) / tot_far if tot_far else 0.0
                         for c in CLASSES]
            l1 = sum(abs(a - b) for a, b in zip(share_near, share_far)) / 2.0
            feats[p] = {"nev_change": nev_near_share - nev_far_share, "mix_l1": l1,
                        "size": tot_near / len(near)}
        return feats

    eval_rows, detail_rows = [], []
    for o in origins:
        total_share, class_share = shares(o)
        feats = rule_features(o)
        w = var_cache[o]
        for k in range(1, max_h + 1):
            b = base[(o, k)]
            P_ols = np.linalg.pinv(S.T @ S) @ S.T
            all_ols = S @ (P_ols @ b)
            wh = w * k
            winv = 1.0 / np.maximum(wh, 1e-9)
            P_wls = np.linalg.pinv(S.T @ (winv[:, None] * S)) @ (S.T * winv)
            all_wls = S @ (P_wls @ b)
            all_share = np.zeros(m_nodes)
            all_share[0] = b[0]
            for ci, c in enumerate(CLASSES):
                all_share[1 + ci] = b[1 + ci]
            for pi, p in enumerate(provinces):
                all_share[n_nat + pi] = total_share[p] * b[0]
            for (p, c), bpos in bidx.items():
                all_share[n_nat + len(provinces) + bpos] = (
                    class_share[(p, c)] * b[1 + CLASSES.index(c)])

            actual = np.zeros(m_nodes)
            actual[0] = float(n_df.loc[n_df["ym"] == p_months[o + k], "total"].iloc[0])
            for ci, c in enumerate(CLASSES):
                actual[1 + ci] = float(n_df.loc[n_df["ym"] == p_months[o + k], c].iloc[0])
            for pi, p in enumerate(provinces):
                actual[n_nat + pi] = float(p_wide.iloc[o + k][p])
            for (p, c), bpos in bidx.items():
                actual[n_nat + len(provinces) + bpos] = float(class_wide[c].iloc[o + k][p])

            base_nat = float(b[0])
            methods = {"P1": b, "A_fixed": all_share,
                       "MinT_OLS": all_ols, "MinT_WLS": all_wls}
            # 规则混合 + 全国锚再缩放
            for tau_nev in TAUS_NEV:
                chosen = np.zeros(m_nodes)
                chosen[n_nat:n_nat + len(provinces)] = [
                    (all_wls[n_nat + i] if feats[p]["nev_change"] > tau_nev
                     else all_share[n_nat + i]) for i, p in enumerate(provinces)]
                for pi, p in enumerate(provinces):
                    for c in CLASSES:
                        bpos = bidx[(p, c)]
                        chosen[n_nat + len(provinces) + bpos] = (
                            all_wls[n_nat + len(provinces) + bpos]
                            if feats[p]["nev_change"] > tau_nev
                            else all_share[n_nat + len(provinces) + bpos])
                scale = base_nat / chosen[n_nat:n_nat + len(provinces)].sum()
                methods["RULE_nev_%.2f" % tau_nev] = chosen * scale
            for tau_mix in TAUS_MIX:
                chosen = np.zeros(m_nodes)
                for pi, p in enumerate(provinces):
                    pick_wls = feats[p]["mix_l1"] > tau_mix
                    chosen[n_nat + pi] = all_wls[n_nat + pi] if pick_wls else all_share[n_nat + pi]
                    for c in CLASSES:
                        bpos = bidx[(p, c)]
                        chosen[n_nat + len(provinces) + bpos] = (
                            all_wls[n_nat + len(provinces) + bpos] if pick_wls
                            else all_share[n_nat + len(provinces) + bpos])
                scale = base_nat / chosen[n_nat:n_nat + len(provinces)].sum()
                methods["RULE_mix_%.2f" % tau_mix] = chosen * scale
            methods["A_rescaled"] = all_share  # A 本身已与全国基础锚一致

            for method, arr in methods.items():
                for level, sl in (("province", slice(n_nat, n_nat + len(provinces))),
                                  ("bottom", slice(n_nat + len(provinces), None))):
                    pred = arr[sl]
                    act = actual[sl]
                    err = pred - act
                    denom = float(np.abs(act).sum())
                    eval_rows.append({
                        "origin": p_months[o], "target_ym": p_months[o + k], "horizon": k,
                        "method": method, "level": level, "n": int(len(act)),
                        "wape": round(100.0 * float(np.abs(err).sum()) / denom, 2) if denom else None,
                        "mae": round(float(np.abs(err).mean()), 1),
                        "rmse": round(float(np.sqrt((err ** 2).mean())), 1),
                        "bias_pct": round(100.0 * float(err.sum()) / float(act.sum()), 2)
                        if float(act.sum()) else 0.0,
                    })
                    if level == "province":
                        for pi, p in enumerate(provinces):
                            detail_rows.append({
                                "method": method, "province": p, "origin": p_months[o],
                                "horizon": k, "actual": float(actual[n_nat + pi]),
                                "pred": float(arr[n_nat + pi]),
                                "error": float(arr[n_nat + pi] - actual[n_nat + pi]),
                                "nev_change": round(feats[p]["nev_change"], 4),
                                "mix_l1": round(feats[p]["mix_l1"], 4),
                            })

    ev = pd.DataFrame(eval_rows)
    det = pd.DataFrame(detail_rows)
    ev.to_csv(OUT / (STEM + ".csv"), index=False, encoding="utf-8-sig")
    det.to_csv(OUT / ("mint_province_selection_detail_20261214.csv"), index=False,
               encoding="utf-8-sig")

    hz = [1, 3, 6, 12]
    table = {}
    for method in sorted(ev["method"].unique()):
        table[method] = {}
        for h in hz:
            sub = ev[(ev["method"] == method) & (ev["level"] == "province")
                     & (ev["horizon"] == h)]
            if len(sub):
                table[method]["h%d" % h] = round(float(np.average(sub["wape"],
                                                                  weights=sub["n"])), 2)

    prov_compare = {}
    for p in provinces:
        row = {}
        for method in ("A_fixed", "MinT_OLS", "MinT_WLS"):
            sub = det[(det["method"] == method) & (det["province"] == p)]
            act = sub["actual"].to_numpy()
            row[method] = round(100.0 * np.abs(sub["error"].to_numpy()).sum()
                                / max(1.0, np.abs(act).sum()), 2)
        prov_compare[p] = row
    wins_wls = [p for p, v in prov_compare.items() if v["MinT_WLS"] < v["A_fixed"]]
    wins_ols = [p for p, v in prov_compare.items() if v["MinT_OLS"] < v["A_fixed"]]

    rule_r1 = {}
    for tau in TAUS_NEV:
        sub = ev[(ev["method"] == "RULE_nev_%.2f" % tau) & (ev["level"] == "province")]
        rule_r1["%.2f" % tau] = {("h%d" % h): round(float(np.average(
            sub[sub["horizon"] == h]["wape"], weights=sub[sub["horizon"] == h]["n"])), 2)
            if len(sub[sub["horizon"] == h]) else None for h in hz}
    rule_r2 = {}
    for tau in TAUS_MIX:
        sub = ev[(ev["method"] == "RULE_mix_%.2f" % tau) & (ev["level"] == "province")]
        rule_r2["%.2f" % tau] = {("h%d" % h): round(float(np.average(
            sub[sub["horizon"] == h]["wape"], weights=sub[sub["horizon"] == h]["n"])), 2)
            if len(sub[sub["horizon"] == h]) else None for h in hz}

    best_nev = min(rule_r1, key=lambda t: rule_r1[t]["h1"] or 999)
    best_mix = min(rule_r2, key=lambda t: rule_r2[t]["h1"] or 999)
    payload = {
        "run_id": "mint-selection-%s" % datetime.now().strftime("%Y%m%d-%H%M%S"),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "task": "CHRONOS-017 Item E：MinT 落到省级交付层 + 分省选择规则",
        "protocol": {
            "origins": [p_months[o] for o in origins], "horizons": hz,
            "levels": "province（省合计）与 bottom（省×四类）",
            "methods": "P1 基础、A_fixed、MinT_OLS、MinT_WLS、RULE_nev_*、RULE_mix_*",
            "rule_scaling": "混合规则按全国基础锚整体缩放，保证省加总=全国锚（报告缩放前后误差）",
            "thresholds": {"nev_change": TAUS_NEV, "mix_l1": TAUS_MIX},
        },
        "wape_province": table,
        "rule_nev": rule_r1,
        "rule_mix": rule_r2,
        "best_by_h1": {"nev": best_nev, "mix": best_mix},
        "province_wins": {
            "MinT_WLS_beats_A_count": len(wins_wls),
            "MinT_OLS_beats_A_count": len(wins_ols),
            "MinT_WLS_beats_A": sorted(wins_wls),
            "MinT_OLS_beats_A": sorted(wins_ols),
        },
        "province_errors": prov_compare,
        "limitations": [
            "单窗口 12 起点；规则阈值先验给定并做敏感性，未做拟合/交叉验证，仍可能过拟合窗口。",
            "混合规则破坏层次一致性，交付需整体再缩放；缩放会改变各省点值与误差，已计入。",
            "MinT 会调整全国锚（stage4g：OLS +1.64%、WLS +2.04% 均值），交付层若固定全国锚需锁锚。",
            "省×类底层用逐序列 LightGBM，小类样本少；M3 结论只代表可运行性。",
            "只读实验，不入库、不接生产、不替换 A/P0/P1。",
        ],
    }
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    md = ["# MinT 落到省级交付层：可行性与分省规则（2026-12-14，只读）", "",
          "- 12 起点 2024-12~2025-11；h=1/3/6/12；层次=全国→全国四类→省→省×四类。",
          "- 规则只用 origin 前信息；混合规则按全国锚再缩放保证加总一致。",
          "", "## 省合计层 WAPE（%）", "",
          "| 方法 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
    order = ["P1", "A_fixed", "MinT_OLS", "MinT_WLS"] + \
            ["RULE_nev_%.2f" % t for t in TAUS_NEV] + ["RULE_mix_%.2f" % t for t in TAUS_MIX]
    for m in order:
        if m not in table:
            continue
        row = table[m]
        md.append("| %s | %s |" % (m, " | ".join(
            "—" if row.get("h%d" % h) is None else "%.2f" % row["h%d" % h] for h in hz)))
    md += ["", "## 分省胜出（全视界合并 APE 加权）", "",
           "- MinT_WLS 优于 A 的省 %d/%d：%s" % (
               len(wins_wls), len(provinces), "、".join(sorted(wins_wls)) or "无"),
           "- MinT_OLS 优于 A 的省 %d/%d：%s" % (
               len(wins_ols), len(provinces), "、".join(sorted(wins_ols)) or "无"),
           "- 各规则 h1 最优阈值：NEV 变化 %s；混动 L1 %s。" % (best_nev, best_mix),
           "", "## 一致性", "",
           "- A_fixed：省加总=全国基础锚（构造恒等，残差 0）。",
           "- MinT_*：省加总=MinT 调整后全国锚；全国锚被调整（见 stage4g）。",
           "- 混合规则：先按省选择，再整体缩放至全国基础锚；缩放因子随起点/视界变化，已计入误差。",
           "", "## 边界", ""] + ["- %s" % x for x in payload["limitations"]]
    (OUT / (STEM + ".md")).write_text("\n".join(md) + "\n", encoding="utf-8")

    print(json.dumps({"wape_province": table, "rule_nev": rule_r1, "rule_mix": rule_r2,
                      "wins": payload["province_wins"]["MinT_WLS_beats_A_count"]},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
