# -*- coding: utf-8 -*-
"""CHRONOS-015 阶段一：140 个插混+增程参考值格的「族层 vs 拆分层」两层误差诊断。

冻结件：outputs/diag_protocol.md（判据 diag-140-1，先冻结后跑数）
只读：复用生产 F_C 回测缓存，不改生产默认、不跑新模型。

分解恒等式：
    log(pred_pt / act_pt) = log(fam_pred / fam_act) + log(split_pred / split_act)
fam = phev + erev；split_pt = pt / fam。

用法（在 forecast-engine 目录下）：
    python share-files/tasks/CHRONOS-015/tools/diag_140.py
"""
from __future__ import annotations

import json
import math
import statistics
import sys
from pathlib import Path

import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
FE = TASK_DIR.parents[2]
T010 = TASK_DIR.parent / "CHRONOS-010"
sys.path.insert(0, str(FE))
sys.path.insert(0, str(T010 / "tools"))

import erev_ab_backtest as base  # noqa: E402
import phev_floor_backtest as floor  # noqa: E402

OUT = TASK_DIR / "outputs"
FC_TABLE = T010 / "outputs" / "availability_production_five_class_fc.csv"
REF_TABLE = T010 / "outputs" / "erev_ab" / "reference_cells.csv"
PTS = base.PTS
EVAL_H = base.EVAL_H
FAM_PTS = ("phev", "erev")


def load_ref_cells(av):
    ref = {}
    for _, r in av.iterrows():
        if r["powertrain"] not in FAM_PTS:
            continue
        for h in EVAL_H:
            if not bool(r["usable_h%d" % h]):
                ref[(r["powertrain"], r["province"], h)] = {
                    "avg24": float(r["avg_monthly_24m"]),
                    "n_eff": int(r["n_eff_h%d" % h]),
                    "wape_fc": float(r["wape_h%d" % h]),
                    "limit": float(base.WAPE_LIMIT[h]),
                }
    return ref


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    av = pd.read_csv(FC_TABLE)
    ref = load_ref_cells(av)
    assert len(ref) == 140, "参考值格数应为 140，实际 %d" % len(ref)
    cat = {}
    if REF_TABLE.exists():
        rc = pd.read_csv(REF_TABLE)
        cat = {(r.powertrain, r.province, int(r.horizon)): r.category
               for _, r in rc.iterrows()}

    months, provinces, wide, nat, total = base.load_panel(base.PANEL)
    cache, origins, _ = base.build_cache(months, provinces, wide, nat, total)
    nat_comb = [nat["phev"][k] + nat["erev"][k] for k in range(len(months))]
    for item in cache:
        item["naive_comb"] = nat_comb[item["i"]]
        for ph in item["per_h"]:
            for c in ph["cells"].values():
                c["naive_comb"] = nat_comb[item["i"]]
    print("origins:", len(origins), months[0], "~", months[-1])

    points = []
    for item in cache:
        i = item["i"]
        for ph in item["per_h"]:
            h = ph["h"]
            for p in provinces:
                cell = ph["cells"][p]
                for pt in FAM_PTS:
                    key = (pt, p, h)
                    if key not in ref:
                        continue
                    raw = floor.predictions(cell, h, 0.5, True, "P")
                    whole = sum(raw.values())
                    f = cell["target"] / whole if whole > 0 else 1.0
                    pred_pt = raw[pt] * f
                    fam_raw = raw["phev"] + raw["erev"]
                    fam_fin = fam_raw * f
                    act_pt = wide[pt][p][i + h]
                    fam_act = wide["phev"][p][i + h] + wide["erev"][p][i + h]
                    if act_pt <= 0 or fam_act <= 0 or fam_raw <= 0 or fam_fin <= 0:
                        continue
                    split_pred = raw[pt] / fam_raw
                    split_act = act_pt / fam_act
                    act_total = sum(wide[k][p][i + h] for k in PTS)
                    if split_pred <= 0 or split_act <= 0 or act_total <= 0:
                        continue
                    fam_share_pred = fam_fin / cell["target"] if cell["target"] > 0 else 0.0
                    fam_share_act = fam_act / act_total
                    if fam_share_pred <= 0:
                        continue
                    f_act_total = act_total / whole if whole > 0 else 1.0
                    points.append({
                        "powertrain": pt, "province": p, "horizon": h,
                        "origin": item["ym"], "target_ym": months[i + h],
                        "e_fam": abs(math.log(fam_fin / fam_act)),
                        "e_fam_raw": abs(math.log(fam_raw / fam_act)),
                        "e_split": abs(math.log(split_pred / split_act)),
                        "signed_log_fam": math.log(fam_fin / fam_act),
                        "signed_log_split": math.log(split_pred / split_act),
                        "e_total": abs(math.log(cell["target"] / act_total)),
                        "signed_log_total": math.log(cell["target"] / act_total),
                        "e_fam_share": abs(math.log(fam_share_pred / fam_share_act)),
                        "signed_log_fam_share": math.log(fam_share_pred / fam_share_act),
                        "log_f": math.log(f) if f > 0 else 0.0,
                        "fam_pred": fam_fin, "fam_act": fam_act,
                        "split_pred": split_pred, "split_act": split_act,
                        "pred_pt": pred_pt, "act_pt": act_pt,
                        "abs_err_fam": abs(fam_fin - fam_act),
                        "abs_err_pt": abs(pred_pt - act_pt),
                        "abs_err_o_family": abs(fam_act * split_pred - act_pt),
                        "abs_err_o_split": abs(fam_fin * split_act - act_pt),
                        "abs_err_o_total": abs(raw[pt] * f_act_total - act_pt),
                        "abs_err_o_fam_share": abs(cell["target"] * fam_share_act * split_pred
                                                   - act_pt),
                    })
    pts = pd.DataFrame(points)
    assert len(pts) > 0

    rows = []
    for key, meta in ref.items():
        pt, p, h = key
        d = pts[(pts.powertrain == pt) & (pts.province == p) & (pts.horizon == h)]
        act = float(d["act_pt"].sum())
        fam_act_sum = float(d["fam_act"].sum())
        fam_pred_sum = float(d["fam_pred"].sum())
        wape = 100.0 * float(d["abs_err_pt"].sum()) / act if act > 0 else None
        fam_wape = 100.0 * float(d["abs_err_fam"].sum()) / fam_act_sum if fam_act_sum > 0 else None
        split_mad = 100.0 * float((d["split_pred"] - d["split_act"]).abs().mean()) if len(d) else None
        med_fam = float(d["e_fam"].median()) if len(d) else None
        med_fam_raw = float(d["e_fam_raw"].median()) if len(d) else None
        med_split = float(d["e_split"].median()) if len(d) else None
        denom = (med_fam or 0.0) + (med_split or 0.0)
        share_fam = (med_fam / denom) if denom > 0 else 0.5
        w_o_family = 100.0 * float(d["abs_err_o_family"].sum()) / act if act > 0 else None
        w_o_split = 100.0 * float(d["abs_err_o_split"].sum()) / act if act > 0 else None
        w_o_total = 100.0 * float(d["abs_err_o_total"].sum()) / act if act > 0 else None
        w_o_fam_share = 100.0 * float(d["abs_err_o_fam_share"].sum()) / act if act > 0 else None
        sample_ok = bool(meta["avg24"] >= base.MIN_MONTHLY and meta["n_eff"] >= base.MIN_SAMPLE[h])

        def usable(w):
            return bool(sample_ok and w is not None and w <= base.WAPE_LIMIT[h])

        rows.append({
            "powertrain": pt, "province": p, "horizon": h,
            "category": cat.get(key, ""), "n_valid": int(len(d)),
            "avg24": round(meta["avg24"], 1), "n_eff": meta["n_eff"],
            "wape_fc": round(meta["wape_fc"], 2), "wape_check": round(wape, 2) if wape is not None else None,
            "med_fam": round(med_fam, 4) if med_fam is not None else None,
            "med_fam_raw": round(med_fam_raw, 4) if med_fam_raw is not None else None,
            "med_split": round(med_split, 4) if med_split is not None else None,
            "share_fam": round(share_fam, 4),
            "dominant": "fam" if share_fam > 0.5 else "split",
            "fam_wape": round(fam_wape, 2) if fam_wape is not None else None,
            "split_mad_pp": round(split_mad, 2) if split_mad is not None else None,
            "signed_med_log_fam": round(float(d["signed_log_fam"].median()), 4) if len(d) else None,
            "signed_med_log_split": round(float(d["signed_log_split"].median()), 4) if len(d) else None,
            "med_total": round(float(d["e_total"].median()), 4) if len(d) else None,
            "med_fam_share": round(float(d["e_fam_share"].median()), 4) if len(d) else None,
            "signed_med_log_total": round(float(d["signed_log_total"].median()), 4) if len(d) else None,
            "med_abs_log_f": round(float(d["log_f"].abs().median()), 4) if len(d) else None,
            "wape_o_family": round(w_o_family, 2) if w_o_family is not None else None,
            "wape_o_split": round(w_o_split, 2) if w_o_split is not None else None,
            "wape_o_total": round(w_o_total, 2) if w_o_total is not None else None,
            "wape_o_fam_share": round(w_o_fam_share, 2) if w_o_fam_share is not None else None,
            "usable_o_family": usable(w_o_family),
            "usable_o_split": usable(w_o_split),
            "usable_o_total": usable(w_o_total),
            "usable_o_fam_share": usable(w_o_fam_share),
        })
    cells = pd.DataFrame(rows).sort_values(["powertrain", "horizon", "province"])

    # 基线复现核对
    chk = (cells["wape_fc"] - cells["wape_check"]).abs().max()

    def agg(d):
        return {
            "n": int(len(d)),
            "n_fam": int((d["dominant"] == "fam").sum()),
            "share_fam_cells": round(float((d["dominant"] == "fam").mean()), 4),
            "median_med_fam": round(float(d["med_fam"].median()), 4),
            "median_med_split": round(float(d["med_split"].median()), 4),
            "median_med_total": round(float(d["med_total"].median()), 4),
            "median_med_fam_share": round(float(d["med_fam_share"].median()), 4),
            "median_share_fam": round(float(d["share_fam"].median()), 4),
            "o_family_usable": int(d["usable_o_family"].sum()),
            "o_split_usable": int(d["usable_o_split"].sum()),
            "o_total_usable": int(d["usable_o_total"].sum()),
            "o_fam_share_usable": int(d["usable_o_fam_share"].sum()),
        }

    summary = {
        "task": "CHRONOS-015 phase1", "protocol": "diag-140-1",
        "origins": len(origins), "month_range": [months[0], months[-1]],
        "n_cells": int(len(cells)), "wape_reproduce_max_diff": round(float(chk), 4),
        "overall": agg(cells),
        "by_powertrain": {pt: agg(cells[cells.powertrain == pt])
                          for pt in FAM_PTS},
        "by_horizon": {("h%d" % h): agg(cells[cells.horizon == h])
                       for h in EVAL_H},
        "by_powertrain_horizon": {pt: {("h%d" % h): agg(cells[(cells.powertrain == pt)
                                                             & (cells.horizon == h)])
                                       for h in EVAL_H} for pt in FAM_PTS},
        "by_category": {},
        "by_province": [],
        "renorm": {
            "median_med_abs_log_f": round(float(cells["med_abs_log_f"].median()), 4),
            "cells_abs_log_f_gt_005": int((cells["med_abs_log_f"] > 0.05).sum()),
            "median_med_fam_minus_raw": round(
                float((cells["med_fam"] - cells["med_fam_raw"]).median()), 4),
        },
        "oracle": {
            "o_family_usable": int(cells["usable_o_family"].sum()),
            "o_split_usable": int(cells["usable_o_split"].sum()),
            "o_total_usable": int(cells["usable_o_total"].sum()),
            "o_fam_share_usable": int(cells["usable_o_fam_share"].sum()),
            "o_family_by_pt": {pt: int(cells[cells.powertrain == pt]["usable_o_family"].sum())
                               for pt in FAM_PTS},
            "o_split_by_pt": {pt: int(cells[cells.powertrain == pt]["usable_o_split"].sum())
                              for pt in FAM_PTS},
            "o_family_by_h": {("h%d" % h): int(cells[cells.horizon == h]["usable_o_family"].sum())
                              for h in EVAL_H},
            "o_split_by_h": {("h%d" % h): int(cells[cells.horizon == h]["usable_o_split"].sum())
                             for h in EVAL_H},
            "o_total_by_h": {("h%d" % h): int(cells[cells.horizon == h]["usable_o_total"].sum())
                             for h in EVAL_H},
            "o_fam_share_by_h": {("h%d" % h): int(cells[cells.horizon == h]["usable_o_fam_share"].sum())
                                 for h in EVAL_H},
            "o_total_by_pt": {pt: int(cells[cells.powertrain == pt]["usable_o_total"].sum())
                              for pt in FAM_PTS},
            "o_fam_share_by_pt": {pt: int(cells[cells.powertrain == pt]["usable_o_fam_share"].sum())
                                  for pt in FAM_PTS},
        },
    }
    for c in ["样本不足", "归一化位移", "锚误差", "精度不达标"]:
        d = cells[cells.category == c]
        if len(d):
            summary["by_category"][c] = agg(d)
    for p, d in cells.groupby("province"):
        summary["by_province"].append({
            "province": p, "n": int(len(d)),
            "n_fam": int((d["dominant"] == "fam").sum()),
            "median_share_fam": round(float(d["share_fam"].median()), 4),
            "median_med_fam": round(float(d["med_fam"].median()), 4),
            "median_med_split": round(float(d["med_split"].median()), 4),
            "median_med_total": round(float(d["med_total"].median()), 4),
            "median_med_fam_share": round(float(d["med_fam_share"].median()), 4),
        })
    summary["by_province"].sort(key=lambda r: (-r["n"], r["province"]))

    # 判定（按冻结规则）
    o = summary["overall"]
    d_ratio = o["share_fam_cells"]
    fam_bigger = o["median_med_fam"] > o["median_med_split"]
    if d_ratio >= 0.60 and fam_bigger:
        verdict = "总量主导（族层）"
    elif d_ratio <= 0.40 and not fam_bigger:
        verdict = "拆分主导"
    else:
        verdict = "分层分裂（需按动力×视界拆开）"
    robust = []
    for pt in FAM_PTS:
        s = summary["by_powertrain"][pt]["share_fam_cells"]
        robust.append((d_ratio >= 0.60 and s >= 0.60) or (d_ratio <= 0.40 and s <= 0.40))
    oracle_ok = ((verdict.startswith("总量") and summary["oracle"]["o_family_usable"]
                  > summary["oracle"]["o_split_usable"])
                 or (verdict == "拆分主导" and summary["oracle"]["o_split_usable"]
                     > summary["oracle"]["o_family_usable"]))
    if not (all(robust) and oracle_ok):
        verdict_raw = verdict
        verdict = verdict_raw + "（稳健性未全过）"
    summary["verdict"] = {
        "rule": "D>=60% 且 M_fam>M_split → 总量主导；D<=40% 且 M_split>M_fam → 拆分主导；否则分层分裂",
        "D_family_dominant": d_ratio,
        "M_fam": o["median_med_fam"], "M_split": o["median_med_split"],
        "verdict": verdict,
        "robust_by_powertrain": bool(all(robust)),
        "oracle_direction_ok": bool(oracle_ok),
    }

    cells.to_csv(OUT / "diag_140_cells.csv", index=False, encoding="utf-8-sig")
    pts.to_csv(OUT / "diag_140_points.csv", index=False, encoding="utf-8-sig")
    (OUT / "diag_140_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({k: summary[k] for k in ("n_cells", "wape_reproduce_max_diff",
                                              "overall", "oracle", "renorm", "verdict")},
                     ensure_ascii=False, indent=2))
    print("by_powertrain:", json.dumps(summary["by_powertrain"], ensure_ascii=False))
    print("by_horizon:", json.dumps(summary["by_horizon"], ensure_ascii=False))
    print("by_category:", json.dumps(summary["by_category"], ensure_ascii=False))


if __name__ == "__main__":
    main()
