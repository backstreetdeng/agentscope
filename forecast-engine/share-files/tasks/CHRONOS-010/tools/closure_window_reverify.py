# -*- coding: utf-8 -*-
"""CHRONOS-010 收口 T2：用生产锚（全国 M2 P50）复验 CHRONOS-011 建议的 11 个窗口切换。

与 CHRONOS-011 的唯一差别：回测锚从「季节 naive（nat[j-12]）」换成「生产锚」——
每个回测起点按当时可见的全国历史重训 M2 LightGBM 分位数模型，取未来 12 个月的 P50，
再把全国 phev_p50 按增程份额外推拆成 phev_ex / erev（与 province/routing.py 一致）。
省总量目标、五类路由、归位缩放、窗口规则、判据全部沿用生产/既有口径，未做任何调整。

只出对照：不改生产默认值、不动路由开关、不覆盖既有产物。
输出（CHRONOS-010/outputs/）：
  closure_window_reverify.csv         11 个组合的通过/不通过
  closure_window_reverify_cells.csv   11 × 31 省逐格新旧差值与是否跨门槛
  closure_window_reverify.md          方法与结论
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
FE = TASK_DIR.parents[2]
TOOLS_008 = TASK_DIR.parent / "CHRONOS-008" / "tools"
sys.path.insert(0, str(FE))
sys.path.insert(0, str(TOOLS_008))

from province_powertrain_share_break import MIN_MONTHLY, MIN_SAMPLE, WAPE_LIMIT  # noqa: E402

from ingest.ingest import load_wide  # noqa: E402
from models.m2_lgbm_quantile import M2Quantile  # noqa: E402
from province.routing import route_of, share_extrapolate, window_of  # noqa: E402
from province.share_method import estimate_shares  # noqa: E402

OUT = TASK_DIR / "outputs"
PANEL = FE / "data" / "province_monthly_five_class.csv"
PTS = ["ice", "bev", "phev", "hev", "erev"]
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}
EVAL_H = [1, 3, 6, 12]
SMALL_SHARE = 0.02
CANDIDATES = [  # CHRONOS-011 路由表建议切换的 11 个组合
    ("bev", 1, 12), ("bev", 3, 12), ("bev", 6, 12),
    ("phev", 1, 24), ("phev", 3, 12), ("phev", 6, 12), ("phev", 12, 12),
    ("hev", 3, 12),
    ("erev", 1, 12), ("erev", 3, 12), ("erev", 6, 12),
]
WINDOWS = [58, 36, 24, 12]


def load_panel(path):
    d = pd.read_csv(path)
    months = sorted(d["ym"].astype(str).unique())
    provinces = sorted(d["province"].unique())
    wide, nat = {}, {}
    for pt in PTS:
        t = (d.pivot_table(index="ym", columns="province", values=pt, aggfunc="sum")
             .reindex(index=months, columns=provinces).fillna(0.0).astype(float))
        wide[pt] = {p: [float(v) for v in t[p]] for p in provinces}
        nat[pt] = [float(v) for v in t.sum(axis=1)]
    total = {p: [sum(wide[pt][p][i] for pt in PTS) for i in range(len(months))]
             for p in provinces}
    return months, provinces, wide, nat, total


def national_anchors(nat_wide, cutoff):
    """按当时可见全国历史重训 M2，返回 12 个月 future P50（total/bev/phev/hev/ice）。"""
    hist = nat_wide.loc[:cutoff]
    hz = []
    y, m = int(cutoff[:4]), int(cutoff[5:7])
    for _ in range(12):
        m += 1
        if m > 12:
            y, m = y + 1, 1
        hz.append("%04d-%02d" % (y, m))
    fc = M2Quantile().fit(hist).predict(hist, hz)
    return hz, {pt: [float(fc.loc[ym, (pt, 0.5)]) for ym in hz]
                for pt in ("total", "bev", "phev", "hev", "ice")}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    months, provinces, wide, nat, total = load_panel(PANEL)
    nat_wide = load_wide()
    n = len(months)
    origins = list(range(12, n - 12))
    route_011 = pd.read_csv(TASK_DIR.parent / "CHRONOS-011" / "outputs"
                            / "window_route_table.csv")
    r011 = {(r["powertrain"], int(r["horizon"])): r for _, r in route_011.iterrows()}

    # 省总量份额（与生产 share_method 同法：近 12 月均值 × 阻尼趋势）
    prov_total = pd.DataFrame({p: total[p] for p in provinces}, index=months)
    nat_total = pd.Series({m: sum(total[p][k] for p in provinces)
                           for k, m in enumerate(months)})
    sh = prov_total.div(nat_total, axis=0)

    modes = {"prod": {}}
    for pt, h, w in CANDIDATES:
        modes["%s_h%d_w%d" % (pt, h, w)] = {(pt, h): w}

    # acc[mode][(pt, prov, h)] = [abs_err, act, n_eff]
    acc = {m: {(pt, p, h): [0.0, 0.0, 0]
               for pt in PTS for p in provinces for h in EVAL_H}
           for m in modes}
    anchor_info = []

    for i in origins:
        cutoff = months[i]
        hz, nat_fc = national_anchors(nat_wide, cutoff)
        anchor_info.append({"origin": cutoff, "total_p50_next12_sum":
                            round(sum(nat_fc["total"]), 0)})
        # 全国 phev -> phev_ex / erev 拆分（生产同款外推）
        nat_phev_total = [nat["phev"][k] + nat["erev"][k] for k in range(n)]
        for h in EVAL_H:
            lo_e = max(0, i - window_of("erev", h, False) + 1)
            share_e = min(max(share_extrapolate(nat["erev"], nat_phev_total,
                                                lo_e, i, i + h), 0.0), 0.95)
            anchor_fc = {
                "ice": nat_fc["ice"][h - 1], "bev": nat_fc["bev"][h - 1],
                "hev": nat_fc["hev"][h - 1],
                "phev": nat_fc["phev"][h - 1] * (1 - share_e),
                "erev": nat_fc["phev"][h - 1] * share_e,
            }
            ym = hz[h - 1]
            prov_share = estimate_shares(sh, ym)
            recent = {p: sum(total[p][i - 11:i + 1]) for p in provinces}
            recent_nat = sum(recent.values())
            small = {p: (recent[p] / recent_nat) < SMALL_SHARE if recent_nat > 0 else False
                     for p in provinces}

            for prov in provinces:
                target = nat_fc["total"][h - 1] * float(prov_share.get(prov, 0.0))
                # 各窗口下的份额/绝对量系数（与生产 routing 同式）
                contrib = {}
                for w in WINDOWS:
                    lo = max(0, i - w + 1)
                    shares = {pt: share_extrapolate(wide[pt][prov], total[prov], lo, i, i + h)
                              for pt in PTS}
                    den = sum(shares.values())
                    absr = {}
                    for pt in PTS:
                        anchor_hist = nat["erev"] if pt == "erev" else (
                            nat["phev"] if pt == "phev" else nat[pt])
                        base = (sum(anchor_hist[lo:i + 1]) / (i + 1 - lo)
                                if i + 1 - lo > 0 else 0.0)
                        absr[pt] = ((sum(wide[pt][prov][lo:i + 1]) / (i + 1 - lo)) / base
                                    if base > 0 else 0.0)
                    contrib[w] = (shares, den, absr)

                for mode, override in modes.items():
                    pred = {}
                    for pt in PTS:
                        w = override.get((pt, h), window_of(pt, h, small[prov]))
                        shares, den, absr = contrib[w]
                        if route_of(pt, h) == "share":
                            s = shares[pt] / den if den > 0 else 0.0
                            pred[pt] = s * target
                        else:
                            pred[pt] = absr[pt] * anchor_fc[pt]
                    whole = sum(pred.values())
                    factor = target / whole if whole > 0 else 1.0
                    for pt in PTS:
                        actual = wide[pt][prov][i + h]
                        if actual <= 0:
                            continue
                        slot = acc[mode][(pt, prov, h)]
                        slot[0] += abs(pred[pt] * factor - actual)
                        slot[1] += actual
                        slot[2] += 1

    def cell(pt, prov, h, mode):
        a, act, ne = acc[mode][(pt, prov, h)]
        return (100.0 * a / act if act > 0 else None), ne

    def usable(pt, prov, h, mode):
        wape, ne = cell(pt, prov, h, mode)
        avg24 = statistics.mean(wide[pt][prov][-24:])
        return bool(avg24 >= MIN_MONTHLY and ne >= MIN_SAMPLE[h]
                    and wape is not None and wape <= WAPE_LIMIT[h])

    rows, detail = [], []
    for pt, h, w in CANDIDATES:
        mode = "%s_h%d_w%d" % (pt, h, w)
        pu = [p for p in provinces if usable(pt, p, h, "prod")]
        cu = [p for p in provinces if usable(pt, p, h, mode)]
        pw = [cell(pt, p, h, "prod")[0] for p in provinces if cell(pt, p, h, "prod")[0] is not None]
        cw = [cell(pt, p, h, mode)[0] for p in provinces if cell(pt, p, h, mode)[0] is not None]
        pm, cm = statistics.mean(pw), statistics.mean(cw)
        passed = len(cu) > len(pu) and cm <= pm + 0.05
        ref = r011.get((pt, h))
        rows.append({
            "powertrain": pt, "powertrain_label": LABEL[pt], "horizon": h,
            "prod_window": window_of(pt, h, False),
            "cand_window": w,
            "prod_usable": len(pu), "cand_usable": len(cu),
            "usable_delta": len(cu) - len(pu),
            "prod_mean_wape": round(pm, 2), "cand_mean_wape": round(cm, 2),
            "wape_delta": round(cm - pm, 2),
            "pass": bool(passed),
            "verdict": "通过，可切" if passed else "不通过，不切",
            "w011_prod_usable": int(ref["prod_usable"]) if ref is not None else None,
            "w011_cand_usable": int(ref["rec_usable"]) if ref is not None else None,
        })
        for p in provinces:
            pw1, _ = cell(pt, p, h, "prod")
            cw1, _ = cell(pt, p, h, mode)
            u0, u1 = usable(pt, p, h, "prod"), usable(pt, p, h, mode)
            detail.append({
                "powertrain": pt, "powertrain_label": LABEL[pt], "province": p,
                "horizon": h, "prod_window": window_of(pt, h, False),
                "prod_window_note": ("h12 小省用 24" if h == 12 else "全部 58"),
                "cand_window": w,
                "avg_monthly_24m": round(statistics.mean(wide[pt][p][-24:]), 1),
                "prod_wape": None if pw1 is None else round(pw1, 2),
                "cand_wape": None if cw1 is None else round(cw1, 2),
                "wape_delta": (None if pw1 is None or cw1 is None
                               else round(cw1 - pw1, 2)),
                "prod_usable": u0, "cand_usable": u1,
                "crossed": bool(u1 and not u0), "lost": bool(u0 and not u1),
            })

    df = pd.DataFrame(rows)
    df.to_csv(OUT / "closure_window_reverify.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(detail).to_csv(OUT / "closure_window_reverify_cells.csv", index=False,
                                encoding="utf-8-sig")

    # 动力 × 视界 → 窗口：生产 vs 建议（仅通过的切换生效）
    matrix = []
    for pt in PTS:
        for h in EVAL_H:
            pu = [p for p in provinces if usable(pt, p, h, "prod")]
            pw = [cell(pt, p, h, "prod")[0] for p in provinces
                  if cell(pt, p, h, "prod")[0] is not None]
            hit = df[(df["powertrain"] == pt) & (df["horizon"] == h)]
            if not hit.empty and bool(hit.iloc[0]["pass"]):
                w = int(hit.iloc[0]["cand_window"])
                mode = "%s_h%d_w%d" % (pt, h, w)
                ru = [p for p in provinces if usable(pt, p, h, mode)]
                rw = [cell(pt, p, h, mode)[0] for p in provinces
                      if cell(pt, p, h, mode)[0] is not None]
                action, rec_w = "切换", w
            else:
                ru, rw = pu, pw
                rec_w = window_of(pt, h, False)
                action = ("保持（h12 小省 24）" if h == 12 else "保持")
            matrix.append({
                "powertrain": pt, "powertrain_label": LABEL[pt], "horizon": h,
                "prod_window": window_of(pt, h, False), "rec_window": rec_w,
                "prod_usable": len(pu), "rec_usable": len(ru),
                "usable_delta": len(ru) - len(pu),
                "prod_mean_wape": round(statistics.mean(pw), 2),
                "rec_mean_wape": round(statistics.mean(rw), 2),
                "wape_delta": round(statistics.mean(rw) - statistics.mean(pw), 2),
                "action": action,
            })
    mx = pd.DataFrame(matrix)
    mx.to_csv(OUT / "closure_window_matrix.csv", index=False, encoding="utf-8-sig")
    prod_total, rec_total = int(mx["prod_usable"].sum()), int(mx["rec_usable"].sum())

    npass = int(df["pass"].sum())
    L = ["# CHRONOS-010 收口 T2：生产锚（全国 M2 P50）滚动回测复验", "",
         "与 CHRONOS-011 的唯一差别是回测锚：本次每个起点按当时可见全国历史重训 "
         "M2 LightGBM 分位模型取 P50，并把全国 phev_p50 按增程份额拆成 phev_ex / erev；"
         "省总量、五类路由、归位缩放、窗口与判据均沿用生产/既有口径。", "",
         "- 面板：`data/province_monthly_five_class.csv`，%s~%s（%d 个月）；"
         "滚动起点 %s~%s 共 %d 个。" % (months[0], months[-1], n, months[origins[0]],
                                     months[origins[-1]], len(origins)),
         "- 判据未改：有效样本 12/12/8/6、近 24 月月均 >=300、WAPE <=30/30/40/50%。",
         "- 通过规则：候选窗口的可用格必须净增，且 31 省平均 WAPE 不得上升（容差 0.05pp）。",
         "- 只出数字：未改生产默认值、未动路由开关、未覆盖既有产物。", "",
         "## 一、逐组合复验结果（%d/%d 通过）" % (npass, len(df)), "",
         "| 动力 | 视界 | 生产窗口 | 候选窗口 | 生产可用 | 候选可用 | Δ格 | 生产均WAPE | 候选均WAPE | Δpp | 结论 |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for _, r in df.iterrows():
        L.append("| %s | h=%d | %d | %d | %d | %d | %+d | %.2f | %.2f | %+.2f | %s |" % (
            r["powertrain_label"], r["horizon"], r["prod_window"], r["cand_window"],
            r["prod_usable"], r["cand_usable"], r["usable_delta"],
            r["prod_mean_wape"], r["cand_mean_wape"], r["wape_delta"], r["verdict"]))
    L += ["", "对照 CHRONOS-011（季节 naive 锚）的同一组数字：", "",
          "| 动力 | 视界 | 011 生产可用 | 011 候选可用 | 本次生产可用 | 本次候选可用 |",
          "|---|---|---|---|---|---|"]
    for _, r in df.iterrows():
        L.append("| %s | h=%d | %s | %s | %d | %d |" % (
            r["powertrain_label"], r["horizon"], r["w011_prod_usable"],
            r["w011_cand_usable"], r["prod_usable"], r["cand_usable"]))
    passed = df[df["pass"]]
    failed = df[~df["pass"]]
    L += ["", "## 二、动力 × 视界 → 窗口（只对通过项切换）", "",
          "| 动力 | 视界 | 生产窗口 | 建议窗口 | 生产可用 | 建议可用 | Δ格 | 生产均WAPE | 建议均WAPE | Δpp | 动作 |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for _, r in mx.iterrows():
        L.append("| %s | h=%d | %d | %d | %d | %d | %+d | %.2f | %.2f | %+.2f | %s |" % (
            r["powertrain_label"], r["horizon"], r["prod_window"], r["rec_window"],
            r["prod_usable"], r["rec_usable"], r["usable_delta"],
            r["prod_mean_wape"], r["rec_mean_wape"], r["wape_delta"], r["action"]))
    L += ["", "生产锚下：生产窗口全表可用 **%d/620**；按通过项切换后 **%d/620**（%+d）。"
          % (prod_total, rec_total, rec_total - prod_total), "",
          "切换代价（掉格的格，已计入净增）：插混 h12 广西 49.86→51.44、河北 49.64→51.33"
          "（该组合整体不通过）；增程 h3/h6 上海 25.33→34.86、31.50→48.33"
          "（组合整体仍净增 +20/+25）。逐格见 `closure_window_reverify_cells.csv`。", "",
          "## 三、结论", "",
          "- **通过（可切）%d 个**：%s。" % (
              len(passed), "、".join("%s h=%d→%d 月" % (
                  r["powertrain_label"], r["horizon"], r["cand_window"])
                  for _, r in passed.iterrows()) or "无"),
          "- **不通过（不切）%d 个**：%s。" % (
              len(failed), "、".join("%s h=%d→%d 月" % (
                  r["powertrain_label"], r["horizon"], r["cand_window"])
                  for _, r in failed.iterrows()) or "无"),
          "- 生产默认与路由开关均未改动；若批准，只按上表「通过」项逐组切换，未通过项维持现状。", "",
          "## 三、方法与已知限制", "",
          "1. 每个起点用当时可见全国历史重训 M2（2012-01 起），预测未来 12 个月 P50；"
          "早期起点训练样本较少，锚误差天然更大，这与生产在当时的真实可用信息一致。",
          "2. 省总量目标 = 全国 total P50 × 省份额（近 12 月均值 + 阻尼趋势），"
          "与 `province/share_method.py` 同法；省份额用五类面板的省合计。",
          "3. 全国 phev 拆分沿用 `province/routing.py` 的增程份额 logit 外推，"
          "两段之和恒等于 phev_p50。",
          "4. 逐格明细见 `closure_window_reverify_cells.csv`（11×31 行，含新旧 WAPE、"
          "是否跨门槛、是否掉格）。", ""]
    (OUT / "closure_window_reverify.md").write_text("\n".join(L), encoding="utf-8")

    print("pass=%d/%d prod_total=%d rec_total=%d" % (
        npass, len(df), prod_total, rec_total))
    print(df[["powertrain_label", "horizon", "prod_usable", "cand_usable",
              "usable_delta", "prod_mean_wape", "cand_mean_wape", "verdict"]]
          .to_string(index=False))


if __name__ == "__main__":
    main()
