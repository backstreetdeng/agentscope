# -*- coding: utf-8 -*-
"""CHRONOS-014 系别份额预测（两窗版）

主窗：full58 = 2022-01~2026-10（58 个月，近五年实际可用全历史），h1/h3/h6/h12。
对照：recent28 = 2024-07~2026-10（28 个月，政策稳定窗），h1/h3/h6；h12 起点不足，不输出。

2026-11-30 口径更正：不再把 28 个月称为“用户口径”，主窗改为 full58。
"""
import json
import os
import warnings

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTDIR = os.environ.get("TASK_OUT", os.path.join(ROOT, "outputs"))
DATA = os.environ.get(
    "TASK_DATA",
    r"C:\Users\legio\WorkBuddy\2026-11-19-11-07-28\catarc-sales\月度零售销量数据_2022-01至2026-10_含车型系别.csv",
)

SERIES_ALL = ["自主", "德系", "日系", "美系", "韩系", "其他", "合资自主", "英系", "法系"]
SERIES = ["自主", "德系", "日系", "美系"]
MIN_SAMPLE = {1: 12, 3: 12, 6: 8, 12: 6}
MIN_MONTHLY = 300
WAPE_LIMIT = {1: 30.0, 3: 30.0, 6: 40.0, 12: 50.0}
FROZEN_BASE = {1: "naive", 3: "seasonal", 6: "seasonal", 12: "seasonal"}
H_ALL = [1, 3, 6, 12]

WIN_LABEL = {
    "full58": "长窗（2022-01~2026-10，58个月，主窗）",
    "recent28": "政策稳定窗（2024-07~2026-10，28个月，对照）",
}
WIN_MAIN = "full58"
WIN_STABLE = "recent28"
H12_CAVEAT = ("h12 冻结季节基线 = s_t，与 h1 naive 同值；过门槛只说明回测起点足够，"
              "不等于具备一年期预测能力")


def add_months(ym, h):
    y, m = map(int, ym.split("-"))
    m2 = (m - 1) + h
    return "%04d-%02d" % (y + m2 // 12, m2 % 12 + 1)


def cell_backtest(y, h, base):
    n = len(y)
    err = act = 0.0
    n_eff = 0
    for i in range(12, n - h):
        a = y[i + h]
        if a <= 0:
            continue
        if base == "naive":
            pred = y[i]
        else:
            j = i + h - 12
            if j < 0:
                continue
            pred = y[j]
        if not np.isfinite(pred):
            continue
        n_eff += 1
        act += a
        err += abs(pred - a)
    wape = 100.0 * err / act if act > 0 else None
    return wape, n_eff


def build():
    df = pd.read_csv(DATA, encoding="utf-8-sig")
    df.columns = [c.strip() for c in df.columns]
    df = df[df["使用省份"].notna()].copy()
    df["年月"] = df["年月"].astype(str).str.strip()
    df["使用省份"] = df["使用省份"].astype(str).str.strip()
    df["车型系别"] = df["车型系别"].astype(str).str.strip()
    df["数量"] = pd.to_numeric(df["数量"].astype(str).str.replace(",", ""), errors="coerce").fillna(0)
    agg = df.groupby(["使用省份", "年月", "车型系别"], as_index=False)["数量"].sum()
    months_all = sorted(agg["年月"].unique())
    provs = sorted(agg["使用省份"].unique())
    wide = agg.pivot_table(index=["使用省份", "年月"], columns="车型系别",
                           values="数量", aggfunc="sum").fillna(0.0)
    for s in SERIES_ALL:
        if s not in wide:
            wide[s] = 0.0
    wide = wide[SERIES_ALL].reset_index().rename(columns={"使用省份": "province", "年月": "ym"})
    tot = wide[SERIES_ALL].sum(axis=1)
    for s in SERIES_ALL:
        wide[s + "__share"] = np.where(tot > 0, 100.0 * wide[s] / np.maximum(tot, 1e-9), 0.0)
    by_prov = {p: wide[wide["province"] == p].set_index("ym").reindex(months_all).fillna(0.0)
               for p in provs}
    share, sales = {p: {} for p in provs}, {p: {} for p in provs}
    for p in provs:
        for s in SERIES:
            share[p][s] = by_prov[p][s + "__share"].to_numpy(float)
            sales[p][s] = by_prov[p][s].to_numpy(float)
    nat_sales = {s: np.zeros(len(months_all)) for s in SERIES_ALL}
    for p in provs:
        for s in SERIES_ALL:
            nat_sales[s] += by_prov[p][s].to_numpy(float)
    nat_tot = np.sum([nat_sales[s] for s in SERIES_ALL], axis=0)
    nat_share = {s: np.where(nat_tot > 0, 100.0 * nat_sales[s] / np.maximum(nat_tot, 1e-9), 0.0)
                 for s in SERIES}
    return {
        "months_all": months_all, "provs": provs, "share": share, "sales": sales,
        "nat_share": nat_share, "key": "series", "series_list": SERIES,
        "windows": {"full58": None, "recent28": -28}, "dimension": "系别",
    }


def certify(ctx):
    cert_detail = {}
    months_all = ctx["months_all"]
    iym = {m: i for i, m in enumerate(months_all)}
    for wname, offset in ctx["windows"].items():
        wmonths = months_all if offset is None else months_all[offset:]
        idxs = [iym[m] for m in wmonths]
        for h in H_ALL:
            base = FROZEN_BASE[h]
            for p in ctx["provs"]:
                for s in ctx["series_list"]:
                    y = ctx["share"][p][s][idxs]
                    q = ctx["sales"][p][s][idxs]
                    avg24 = float(np.mean(q[-24:]))
                    sample_short = avg24 < MIN_MONTHLY
                    wape, n_eff = cell_backtest(y, h, base)
                    usable = bool((not sample_short) and n_eff >= MIN_SAMPLE[h]
                                  and wape is not None and wape <= WAPE_LIMIT[h])
                    cert_detail[(wname, h, p, s)] = {
                        "wape": wape, "n_eff": n_eff, "avg24": round(avg24, 1),
                        "sample_short": sample_short, "usable": usable, "baseline": base,
                    }
    return cert_detail


def forecast(ctx, cert_detail):
    months_all = ctx["months_all"]
    origin_idx = len(months_all) - 1
    origin_ym = months_all[origin_idx]
    avg24_full = {(p, s): float(np.mean(ctx["sales"][p][s][-24:]))
                  for p in ctx["provs"] for s in ctx["series_list"]}
    raw = {}
    for wname, offset in ctx["windows"].items():
        for h in H_ALL:
            if wname == WIN_STABLE and h == 12:
                continue
            base = FROZEN_BASE[h]
            target_idx = origin_idx + h
            for p in list(ctx["provs"]) + ["NATIONAL"]:
                for s in ctx["series_list"]:
                    if p == "NATIONAL":
                        in_scope, fallback, series, bt_usable = True, False, ctx["nat_share"][s], True
                    else:
                        in_scope = avg24_full[(p, s)] >= MIN_MONTHLY
                        fallback = not in_scope
                        series = ctx["nat_share"][s] if fallback else ctx["share"][p][s]
                        bt_usable = cert_detail[(wname, h, p, s)]["usable"]
                    pred = series[origin_idx] if base == "naive" else series[target_idx - 12]
                    pred = float(np.clip(pred, 0.0, 100.0))
                    raw[(wname, p, s, h)] = {
                        "province": p, "series": s, "origin_ym": origin_ym, "h": h,
                        "target_ym": add_months(origin_ym, h),
                        "share_forecast_raw": round(pred, 4),
                        "baseline_used": base, "window_used": wname,
                        "in_scope": bool(in_scope), "fallback_flag": bool(fallback),
                        "backtest_usable": bool(bt_usable),
                    }
    tol = 1e-6
    raw_sum, adj = {}, []
    for (w, p, h) in sorted({(w, p, h) for (w, p, s, h) in raw}):
        ss = sum(raw[(w, p, s, h)]["share_forecast_raw"] for s in ctx["series_list"])
        raw_sum[(w, p, h)] = ss
        factor = (100.0 / ss) if ss > 100.0 + tol else 1.0
        adjusted = bool(factor < 1.0)
        if adjusted:
            adj.append({"window": w, "province": p, "h": h, "raw_sum": round(ss, 4),
                        "factor": round(factor, 6)})
        for s in ctx["series_list"]:
            rec = raw[(w, p, s, h)]
            rec["share_forecast"] = round(rec["share_forecast_raw"] * factor, 4)
            rec["coherent_adjusted"] = adjusted
        sr = sum(raw[(w, p, s, h)]["share_forecast"] for s in ctx["series_list"])
        if sr > 100.0:
            smax = max(ctx["series_list"], key=lambda s: raw[(w, p, s, h)]["share_forecast"])
            raw[(w, p, smax, h)]["share_forecast"] = round(
                raw[(w, p, smax, h)]["share_forecast"] - (sr - 100.0), 4)
    for (w, p, s, h), rec in raw.items():
        if p == "NATIONAL":
            rec.update({"backtest_wape": None, "n_eff": None, "avg24": None, "sample_short": False})
        else:
            d = cert_detail[(w, h, p, s)]
            rec.update({"backtest_wape": None if d["wape"] is None else round(d["wape"], 4),
                        "n_eff": d["n_eff"], "avg24": d["avg24"],
                        "sample_short": bool(d["sample_short"])})
    return raw, raw_sum, adj, origin_ym


def forecast_frame(raw, ctx):
    rows = []
    for (w, p, s, h), rec in raw.items():
        row = dict(rec)
        row["window_label"] = WIN_LABEL[w]
        row["is_main_window"] = (w == WIN_MAIN)
        row["forecast_status"] = "available"
        row["h12_caveat"] = H12_CAVEAT if h == 12 else ""
        rows.append(row)
    df = pd.DataFrame(rows)
    cols = ["province", "series", "origin_ym", "h", "target_ym", "share_forecast",
            "share_forecast_raw", "baseline_used", "window_used", "window_label",
            "is_main_window", "in_scope", "fallback_flag", "backtest_usable",
            "backtest_wape", "n_eff", "avg24", "sample_short", "coherent_adjusted",
            "forecast_status", "h12_caveat"]
    df = df[cols]
    df["__w"] = df["window_used"].map({WIN_MAIN: 0, WIN_STABLE: 1})
    return df.sort_values(["__w", "province", "series", "h"]).drop(columns="__w").reset_index(drop=True)


def comparison_frame(raw, cert_detail, ctx, origin_ym):
    rows = []
    for p in list(ctx["provs"]) + ["NATIONAL"]:
        for s in ctx["series_list"]:
            for h in H_ALL:
                long_r, stab_r = raw.get((WIN_MAIN, p, s, h)), raw.get((WIN_STABLE, p, s, h))
                if p == "NATIONAL":
                    long_c = {"usable": True, "wape": None, "n_eff": None, "avg24": None, "sample_short": False}
                    stab_c = {"usable": (h != 12), "wape": None, "n_eff": None, "avg24": None, "sample_short": False}
                else:
                    long_c, stab_c = cert_detail[(WIN_MAIN, h, p, s)], cert_detail[(WIN_STABLE, h, p, s)]
                if h == 12:
                    # 稳定窗 h12 只有约4个起点，WAPE 不具解释力，置空避免误读
                    stab_c = dict(stab_c)
                    stab_c["wape"] = None
                fl = long_r["share_forecast"] if long_r else None
                fs = stab_r["share_forecast"] if stab_r else None
                diff = None if (fl is None or fs is None) else round(fl - fs, 4)
                ul, us = bool(long_c["usable"]), bool(stab_c["usable"])
                status = ("both" if ul and us else "long_only" if ul else "stable_only" if us else "neither")
                note = []
                if h == 12 and not us:
                    note.append("政策稳定窗 h12 有效起点约4<6，不可用")
                if h == 12:
                    note.append(H12_CAVEAT)
                if p == "NATIONAL":
                    note.append("全国参考行，不参与可用格统计")
                if status == "long_only":
                    note.append("仅长窗可用")
                elif status == "stable_only":
                    note.append("仅稳定窗可用")
                if long_c["sample_short"]:
                    note.append("薄省走全国份额 fallback")
                rows.append({
                    "dimension": ctx["dimension"],
                    "scope": "national_reference" if p == "NATIONAL" else "province",
                    "province": p, "structure": s, "horizon": h,
                    "target_ym": add_months(origin_ym, h),
                    "forecast_long": fl, "forecast_stable": fs, "forecast_diff": diff,
                    "baseline_used": FROZEN_BASE[h],
                    "usable_long": ul, "usable_stable": us, "usable_status": status,
                    "wape_long": None if long_c["wape"] is None else round(long_c["wape"], 4),
                    "wape_stable": None if stab_c["wape"] is None else round(stab_c["wape"], 4),
                    "wape_diff": (None if (long_c["wape"] is None or stab_c["wape"] is None)
                                  else round(long_c["wape"] - stab_c["wape"], 4)),
                    "n_eff_long": long_c["n_eff"], "n_eff_stable": stab_c["n_eff"],
                    "avg24": long_c["avg24"], "sample_short": bool(long_c["sample_short"]),
                    "note": "；".join(note),
                })
    df = pd.DataFrame(rows)
    return df.sort_values(["scope", "province", "structure", "horizon"]).reset_index(drop=True)


def comparison_summary(cmp, dimension):
    prov = cmp[cmp["scope"] == "province"]
    out = {"dimension": dimension, "cells_total": int(len(prov)), "by_horizon": {}}
    for h in H_ALL:
        sub = prov[prov["horizon"] == h]
        both = sub[(sub.usable_long) & (sub.usable_stable)]
        wd = both["wape_diff"].dropna()
        fd = both["forecast_diff"].dropna()
        out["by_horizon"][str(h)] = {
            "stable_usable": int(sub["usable_stable"].sum()),
            "long_usable": int(sub["usable_long"].sum()),
            "both": int(len(both)),
            "long_only": int(((sub.usable_long) & (~sub.usable_stable)).sum()),
            "stable_only": int(((~sub.usable_long) & (sub.usable_stable)).sum()),
            "neither": int(((~sub.usable_long) & (~sub.usable_stable)).sum()),
            "long_only_cells": [f"{r['province']}/{r['structure']}" for _, r in
                                sub[(sub.usable_long) & (~sub.usable_stable)].iterrows()],
            "stable_only_cells": [f"{r['province']}/{r['structure']}" for _, r in
                                  sub[(~sub.usable_long) & (sub.usable_stable)].iterrows()],
            "wape_diff_median_pp": round(float(wd.median()), 4) if len(wd) else None,
            "forecast_diff_max_abs": round(float(fd.abs().max()), 6) if len(fd) else None,
        }
    return out


def main():
    ctx = build()
    cert_detail = certify(ctx)
    raw, raw_sum, adj, origin_ym = forecast(ctx, cert_detail)
    fc = forecast_frame(raw, ctx)
    os.makedirs(OUTDIR, exist_ok=True)
    fc.to_csv(os.path.join(OUTDIR, "province_forecast_series_share.csv"),
              index=False, encoding="utf-8-sig")

    resid = []
    for (w, p, h) in sorted({(w, p, h) for (w, p, s, h) in raw if p != "NATIONAL"}):
        ss = sum(raw[(w, p, s, h)]["share_forecast"] for s in ctx["series_list"])
        resid.append({"window_used": w, "province": p, "h": h, "sum": round(ss, 4),
                      "residual": round(100.0 - ss, 4),
                      "raw_sum": round(raw_sum[(w, p, h)], 4)})
    pd.DataFrame(resid).to_csv(os.path.join(OUTDIR, "forward_share_residual.csv"),
                               index=False, encoding="utf-8-sig")

    cmp = comparison_frame(raw, cert_detail, ctx, origin_ym)
    cmp.to_csv(os.path.join(OUTDIR, "window_comparison.csv"), index=False, encoding="utf-8-sig")
    csum = comparison_summary(cmp, ctx["dimension"])

    cert = {w: {h: int(sum(1 for p in ctx["provs"] for s in ctx["series_list"]
                           if cert_detail[(w, h, p, s)]["usable"])) for h in H_ALL}
            for w in ctx["windows"]}
    summary = {
        "task": "CHRONOS-014 系别份额预测（两窗版）",
        "frozen_protocol": "outputs/formal_protocol.md",
        "match_feasibility": True,
        "origin_ym": origin_ym,
        "window_definition": {
            "main": {"key": WIN_MAIN, "label": WIN_LABEL[WIN_MAIN],
                     "definition": "2022-01~2026-10，58个月（实际可用全历史）",
                     "rationale": "按真实口径用近五年全部可用月份；h12 可回测。长窗跨 2022-03，早期段谨慎读。"},
            "comparison": {"key": WIN_STABLE, "label": WIN_LABEL[WIN_STABLE],
                           "definition": "2024-07~2026-10，28个月",
                           "rationale": "政策稳定窗，避开 2022-06 减半、2023 恢复、2024 NEV 税制变化；h12 起点不足不可用。不是用户口径。"},
        },
        "baseline_by_h": FROZEN_BASE,
        "horizon_cap": {
            "full58": "h1/h3/h6/h12（主窗）",
            "recent28": "h1/h3/h6（政策稳定窗；h12 起点约4<6，不可用）",
        },
        "h12_limitation": H12_CAVEAT,
        "breakpoint_2022_03": {
            "value": "2022-02 63.57% → 2022-03 59.52%，-4.05pp（排量序列质检）",
            "source": "CHRONOS-012/outputs/new_displacement_qc.md L107-L117",
            "rule": "禁止跨 2022-03 拼接；系别序列未做同口径断点检验，不能假定无断点。长窗 2022-01/02 按早期独立段谨慎读。",
        },
        "gates": {"MIN_SAMPLE": MIN_SAMPLE, "MIN_MONTHLY": MIN_MONTHLY, "WAPE_LIMIT": WAPE_LIMIT},
        "certification": {"counts": cert, "detail_source": "feasibility_cells.csv"},
        "window_comparison": csum,
        "included_series": SERIES,
        "excluded_series": [s for s in SERIES_ALL if s not in SERIES],
        "coherence_projection": {"n_groups_adjusted": len(adj), "detail": adj,
                                 "note": "逐系独立外推和>100时按比例下压；保留 raw 与 coherent_adjusted。"},
        "outputs": ["province_forecast_series_share.csv",
                    "forward_share_residual.csv", "window_comparison.csv"],
    }
    with open(os.path.join(OUTDIR, "formal_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print("done", cert)


if __name__ == "__main__":
    main()
