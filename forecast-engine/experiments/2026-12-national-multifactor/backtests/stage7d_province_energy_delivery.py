# -*- coding: utf-8 -*-
"""CHRONOS-017 省级四类交付切换：TD_A → BU_recon（混合回退，只读生成）。

任务来源：2026-12-13 交接记录（HANDOFF/上一会话）记载的用户 Agent Inbox 指令——
省级四类交付由固定份额 TD_A 切换为 BU_recon，省级总量维持 A_share 不动，
无样本格回退份额法。原话未在本脚本内保存，归属以交接记录为准，执行口径如下。

口径（不新增总量模型）：
- 省级总量锚：沿用既有交付 `delivery_province_multihorizon_20261211.csv` 的
  `allocation_A_value`（h1=B0 份额分配、h3/6/12=N0 份额分配），总量层不改。
- 类级交付：四类分别跨省池化 LightGBM（省编码 + 截至起点前 12 月类份额），
  起点 2026-11，递归 h=1/3/6/12；再逐省/视界缩放到该省 A_share 总量。
- 回退：该省该类全历史无正样本（无样本格）→ A_share 总量 × 滚动 12 月类份额
  （即原 TD_A 该格），标 `share_fallback`；其余格标 `bu_recon`。
- 恒等：每省每视界四类加总按最大余数法取整，精确等于该省 A_share 总量锚；
  无样本格参与同一分配，不单独破坏恒等。

切换前后对照：读取 stage7c 回测明细（24 起点，2023-12~2025-11），
按 大/中/小/受限 × 视界给出 TD_A 与 BU_recon 的类级 WAPE 差，并给出逐省改善/变差。

产物（CHRONOS-017/outputs/）：
  province_energy_delivery_20261213.csv/json/md
  province_energy_switch_20261213.csv/md

运行（forecast-engine 目录）：
  ../Scripts/python.exe -B experiments/2026-12-national-multifactor/backtests/stage7d_province_energy_delivery.py
"""
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent))
import rolling_backtest as rb  # noqa: E402

import lightgbm as lgb  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
STEM = "province_energy_delivery_20261213"
SWITCH_STEM = "province_energy_switch_20261213"
DETAIL_STEM = "province_energy_hierarchy_20261213_detail.csv"
DELIVERY_TOTAL = "delivery_province_multihorizon_20261211.csv"
P2_CELLS = "province_energy_p2_20261214.csv"
TIER_CSV = "province_tier_20261213.csv"
HORIZONS = list(rb.HORIZONS)
MAX_H = max(HORIZONS)
CLASSES = [("ice", "燃油"), ("bev", "纯电"),
           ("phev_incl_erev", "插混含增程"), ("hev", "油电混动")]
CLASS_PARAMS = dict(objective="regression", n_estimators=200, learning_rate=0.05,
                    num_leaves=15, min_child_samples=8, subsample=0.9,
                    colsample_bytree=0.9, random_state=42, verbose=-1)
CUTOFF = None  # main 填充（数据最后月）
RUN_ID = "prov-energy-delivery-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")


def add_months(ym, n):
    year, month = map(int, ym.split("-"))
    year, month = divmod(year * 12 + month - 1 + n, 12)
    return "%04d-%02d" % (year, month + 1)


def class_frames(df, months):
    return {column: (df.pivot(index="ym", columns="province", values=column)
                     .sort_index().reindex(months))
            for column, _label in CLASSES}


def cumulative(frames, provinces):
    return {column: {p: np.concatenate([[0.0], np.cumsum(
        frames[column][p].to_numpy(dtype=float))]) for p in provinces}
        for column, _label in CLASSES}


def class_share(cum_class, cum_prov, province, column, end, window=12):
    lo = max(0, end - window + 1)
    total = float(cum_prov[province][end + 1] - cum_prov[province][lo])
    if total <= 0:
        return 0.0
    return float(cum_class[column][province][end + 1]
                 - cum_class[column][province][lo]) / total


def class_features(values, pos, months, code, share):
    return rb.feature_vector(values, pos, months) + [float(code), float(share)]


def fit_class_pooled(frames, cum_class, cum_prov, provinces, column, origin, months):
    rows, targets = [], []
    for code, province in enumerate(provinces):
        values = [float(v) for v in frames[column][province].to_numpy()]
        for p in range(rb.FEATURE_MIN_HIST, origin + 1):
            share = class_share(cum_class, cum_prov, province, column, p - 1)
            rows.append(class_features(values, p, months, code, share))
            targets.append(values[p])
    model = lgb.LGBMRegressor(**CLASS_PARAMS)
    model.fit(np.asarray(rows, dtype=float), np.asarray(targets, dtype=float),
              categorical_feature=[len(rb.FEATURE_NAMES)])
    return model, len(targets)


def predict_class_pooled(model, frames, cum_class, cum_prov, province, column,
                         code, origin, months, ext_months):
    hist = [float(v) for v in frames[column][province].to_numpy()[:origin + 1]]
    share = class_share(cum_class, cum_prov, province, column, origin)
    preds = []
    for k in range(1, MAX_H + 1):
        pos = origin + k
        x = np.asarray([class_features(hist, pos, ext_months, code, share)], dtype=float)
        yhat = max(float(model.predict(x)[0]), 0.0)
        preds.append(yhat)
        hist.append(yhat)
    return preds


def largest_remainder(raw, target):
    """把 raw 分配成整数，和精确等于 target（target 亦为整数）。"""
    keys = list(raw)
    target = int(round(target))
    values = {k: max(float(raw[k]), 0.0) for k in keys}
    total = sum(values.values())
    if target <= 0:
        return {k: 0 for k in keys}
    if total <= 0:
        # 无任何信号：全部记到最后一个格，保持恒等
        out = {k: 0 for k in keys}
        out[keys[-1]] = target
        return out
    scaled = {k: values[k] * target / total for k in keys}
    floors = {k: int(math.floor(scaled[k])) for k in keys}
    remainder = target - sum(floors.values())
    order = sorted(keys, key=lambda k: scaled[k] - floors[k], reverse=True)
    for i in range(remainder):
        floors[order[i % len(order)]] += 1
    return floors


def wape_frame(frame):
    return rb.metric_block(frame)


def main():
    global CUTOFF
    df, wide, months, path = rb.load_province()
    origin = len(months) - 1
    CUTOFF = months[-1]
    ext_months = months + [add_months(months[-1], k) for k in range(1, MAX_H + 1)]
    frames = class_frames(df, months)
    provinces = list(wide.columns)
    cum_class = cumulative(frames, provinces)
    cum_prov = {p: np.concatenate([[0.0], np.cumsum(wide[p].to_numpy(dtype=float))])
                for p in provinces}

    # 省级总量锚（A_share）与省质量标记
    total_rows = pd.read_csv(OUT / DELIVERY_TOTAL, encoding="utf-8-sig")
    total_rows = total_rows[total_rows["scope"] == "province"]
    a_total = {(str(r["entity"]), int(r["horizon"])): float(r["allocation_A_value"])
               for _, r in total_rows.iterrows()}
    tier_rows = pd.read_csv(OUT / TIER_CSV, encoding="utf-8-sig")
    tier_map = {str(r["省份"]): r for _, r in tier_rows.iterrows()}
    p2_rows = pd.read_csv(OUT / P2_CELLS, encoding="utf-8-sig")
    p2_tier = {(str(r["province"]), str(r["column"])): (str(r["tier"]), str(r["tier_reason"]))
               for _, r in p2_rows.iterrows()}

    # 1) 池化四类模型（起点 2026-11）
    pooled = {}
    train_rows = 0
    for column, _label in CLASSES:
        model, train_rows = fit_class_pooled(frames, cum_class, cum_prov, provinces,
                                             column, origin, months)
        for code, province in enumerate(provinces):
            pooled[(province, column)] = predict_class_pooled(
                model, frames, cum_class, cum_prov, province, column, code,
                origin, months, ext_months)

    # 2) 交付格：BU_recon + 无样本 share_fallback，逐省按最大余数对齐 A_share
    records = []
    gap_cells = 0.0
    for province in provinces:
        shares = {column: class_share(cum_class, cum_prov, province, column, origin)
                  for column, _ in CLASSES}
        history_sum = {column: float(frames[column][province].sum()) for column, _ in CLASSES}
        # 无样本 = 全历史无正样本；不可用 = P2 质量闸（零值多/规模小/WAPE>35%）
        fallback = {column: (history_sum[column] <= 0
                             or p2_tier.get((province, column), ("不可用", ""))[0] == "不可用")
                    for column, _ in CLASSES}
        for h in HORIZONS:
            a_val = a_total[(province, h)]
            bu = {column: pooled[(province, column)][h - 1] for column, _ in CLASSES}
            raw, methods, scales = {}, {}, {}
            nonfb = [c for c, _ in CLASSES if not fallback[c]]
            bu_sum = sum(bu[c] for c in nonfb)
            fb_share = sum(shares[c] for c, _ in CLASSES if fallback[c])
            all_fallback = (not nonfb) or bu_sum <= 0 or fb_share >= 1 - 1e-12
            if all_fallback:
                for column, _ in CLASSES:
                    raw[column] = a_val * shares[column]
                    methods[column] = "share_fallback"
                    scales[column] = None
            else:
                scale = a_val * (1.0 - fb_share) / bu_sum
                for column, _ in CLASSES:
                    if fallback[column]:
                        raw[column] = a_val * shares[column]
                        methods[column] = "share_fallback"
                        scales[column] = None
                    else:
                        raw[column] = bu[column] * scale
                        methods[column] = "bu_recon"
                        scales[column] = round(scale, 6)
            values = largest_remainder(raw, a_val)
            td_raw = {column: a_val * shares[column] for column, _ in CLASSES}
            td_values = largest_remainder(td_raw, a_val)
            gap_cells = max(gap_cells, abs(sum(values.values()) - a_val))
            for column, label in CLASSES:
                tier, reason = p2_tier.get((province, column), ("不可用", "无分类质量记录"))
                records.append({
                    "scope": "province_energy", "province": province,
                    "energy_class": label, "column": column,
                    "forecast_month": add_months(CUTOFF, h), "horizon": h,
                    "forecast_value": int(values[column]),
                    "method": methods[column],
                    "scale_factor": scales[column],
                    "bu_raw_value": round(float(bu[column]), 3),
                    "td_a_value": int(td_values[column]),
                    "a_share_total": int(round(a_val)),
                    "share_last12": round(shares[column], 6),
                    "class_history_sum": round(history_sum[column], 3),
                    "tier": tier, "tier_reason": reason,
                    "scale_group": str(tier_map[province]["规模档"]),
                    "data_tier": str(tier_map[province]["数据判定"]),
                    "data_cutoff": CUTOFF,
                    "model": "BU_recon_hybrid",
                    "model_version": "province-energy-bu-recon-v1",
                    "experiment_id": "CHRONOS-017-BU",
                    "generation_method": (
                        "share_last12_x_a_share" if methods[column] == "share_fallback"
                        else "pooled_class_lightgbm_recursive_%d_step_recon_to_a_share" % h),
                })
    delivery = pd.DataFrame(records)

    # 3) 切换前后对照（复用 stage7c 回测明细，不重跑模型）
    detail = pd.read_csv(OUT / DETAIL_STEM, encoding="utf-8-sig")
    detail = detail[detail["model"].isin(["TD_A", "BU_recon"])]
    group_of = {}
    for province in provinces:
        tier = str(tier_map[province]["数据判定"])
        if tier == "受限":
            group_of[province] = "受限"
        else:
            group_of[province] = str(tier_map[province]["规模档"])
    detail["group"] = detail["entity"].map(group_of)

    def wape_block(sub):
        block = wape_frame(sub)
        return block["wape_pct"]

    tier_horizon = []
    for group in ("大", "中", "小", "受限"):
        for h in HORIZONS:
            row = {"group": group, "horizon": h}
            for model, key in (("TD_A", "td_a"), ("BU_recon", "bu_recon")):
                sub = detail[(detail["group"] == group) & (detail["horizon"] == h)
                             & (detail["model"] == model)]
                row[key] = wape_block(sub) if len(sub) else None
            if row["td_a"] is not None and row["bu_recon"] is not None:
                row["diff_pp"] = round(row["bu_recon"] - row["td_a"], 2)
            tier_horizon.append(row)

    switch_rows = []
    for province in provinces:
        for h in HORIZONS:
            row = {"province": province, "group": group_of[province], "horizon": h,
                   "data_tier": str(tier_map[province]["数据判定"]),
                   "scale_group": str(tier_map[province]["规模档"])}
            for model, key in (("TD_A", "td_a"), ("BU_recon", "bu_recon")):
                sub = detail[(detail["entity"] == province) & (detail["horizon"] == h)
                             & (detail["model"] == model)]
                actual = float(sub["actual"].abs().sum())
                row[key] = (round(100.0 * float(sub["abs_error"].sum()) / actual, 2)
                            if len(sub) and actual > 0 else None)
            if row["td_a"] is not None and row["bu_recon"] is not None:
                row["diff_pp"] = round(row["bu_recon"] - row["td_a"], 2)
                row["improved"] = bool(row["diff_pp"] < 0)
            else:
                row["diff_pp"] = None
                row["improved"] = None
            switch_rows.append(row)
    switch = pd.DataFrame(switch_rows)

    class_wape = {}
    for model in ("TD_A", "BU_recon"):
        class_wape[model] = {}
        for h in HORIZONS:
            sub = detail[(detail["horizon"] == h) & (detail["model"] == model)]
            class_wape[model][str(h)] = wape_block(sub)
    class_by_type = {}
    for column, label in CLASSES:
        class_by_type[label] = {}
        for model in ("TD_A", "BU_recon"):
            class_by_type[label][model] = {}
            for h in HORIZONS:
                sub = detail[(detail["class_code"] == column) & (detail["horizon"] == h)
                             & (detail["model"] == model)]
                class_by_type[label][model][str(h)] = wape_block(sub)

    counts = {
        "cells": int(len(delivery)),
        "bu_recon": int((delivery["method"] == "bu_recon").sum()),
        "share_fallback": int((delivery["method"] == "share_fallback").sum()),
        "fallback_cells": delivery[delivery["method"] == "share_fallback"][
            ["province", "energy_class", "horizon"]].to_dict(orient="records"),
    }
    # 逐视界：省加总 vs 全国锚（仅信息，允许整数取整差）
    national_anchor = {}
    national_meta = json.loads(
        (rb.TASK_ROOT / "CHRONOS-016" / "outputs"
         / "delivery_national_multihorizon_20261211.json").read_text(encoding="utf-8"))
    anchors = national_meta.get("anchors_used_for_province") or {}
    horizon_anchor_gap = {}
    for h in HORIZONS:
        sub = delivery[delivery["horizon"] == h]
        provincial_sum = int(sub.groupby("province")["forecast_value"].sum().sum())
        anchor = anchors.get(str(h))
        horizon_anchor_gap[str(h)] = {
            "province_sum": provincial_sum,
            "national_anchor": anchor,
            "gap": (provincial_sum - int(anchor)) if anchor is not None else None,
        }
        national_anchor[str(h)] = anchor

    improved_summary = {}
    for h in HORIZONS:
        sub = switch[switch["horizon"] == h]
        improved_summary[str(h)] = {
            "improved": int((sub["improved"] == True).sum()),
            "worse": int((sub["improved"] == False).sum()),
            "improved_provinces": sub.loc[sub["improved"] == True, "province"].tolist(),
            "worse_provinces": sub.loc[sub["improved"] == False, "province"].tolist(),
        }

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-017",
        "stage": "省级四类交付切换 TD_A → BU_recon（混合回退，只读）",
        "attribution": ("2026-12-13 交接记录（HANDOFF/上一会话）记载的用户 Agent Inbox 指令；"
                        "原话未随本产物保存，引用以交接记录为准"),
        "method": {
            "name": "BU_recon_hybrid",
            "description": ("四类分别跨省池化 LightGBM（省编码+12 月类份额），起点 2026-11，"
                            "递归 h1/3/6/12，再逐省缩放到 A_share 总量；"
                            "无样本格回退份额法"),
            "total_anchor": "delivery_province_multihorizon_20261211.csv allocation_A_value",
            "fallback_rule": ("该省该类全历史无正样本（class_history_sum<=0）或 P2 质量闸判「不可用」→ "
                              "A_share 总量 × 滚动 12 月类份额；其余格 bu_recon"),
            "rounding": "逐省逐视界最大余数取整，四类加总精确等于 A_share 总量锚",
            "class_params": CLASS_PARAMS,
        },
        "data": {
            "file": "forecast-engine/data/province_monthly_five_class.csv",
            "sha256": rb.sha256_of(path), "provinces": len(provinces),
            "first_month": months[0], "last_month": months[-1],
            "origin": CUTOFF, "train_rows": train_rows,
        },
        "protocol": {
            "origin": CUTOFF,
            "horizons": HORIZONS,
            "target_months": {str(h): add_months(CUTOFF, h) for h in HORIZONS},
            "total_layer_unchanged": "A_share（h1=B0 份额分配，h3/6/12=N0 份额分配）",
            "backtest_reference": "stage7c 24 起点 2023-12~2025-11（只读复用）",
        },
        "consistency": {
            "four_class_sum_max_abs_gap": gap_cells,
            "per_province_exact": gap_cells < 1e-9,
            "horizon_anchor_gap": horizon_anchor_gap,
        },
        "counts": counts,
        "tier_horizon": tier_horizon,
        "class_wape": class_wape,
        "class_by_type": class_by_type,
        "switch_vs_td_a": improved_summary,
        "files": {
            "delivery_csv": str(OUT / (STEM + ".csv")),
            "json": str(OUT / (STEM + ".json")),
            "md": str(OUT / (STEM + ".md")),
            "switch_csv": str(OUT / (SWITCH_STEM + ".csv")),
            "switch_md": str(OUT / (SWITCH_STEM + ".md")),
        },
    }

    OUT.mkdir(parents=True, exist_ok=True)
    delivery.to_csv(OUT / (STEM + ".csv"), index=False, encoding="utf-8-sig")
    switch.to_csv(OUT / (SWITCH_STEM + ".csv"), index=False, encoding="utf-8-sig")
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    # 方案说明
    md = [
        "# 省级四类交付切换：TD_A → BU_recon（混合回退）", "",
        "- run_id `%s`；数据截止 %s；起点 %s；h=%s。" % (
            RUN_ID, CUTOFF, CUTOFF, "/".join(str(h) for h in HORIZONS)),
        "- 任务来源：%s。" % payload["attribution"],
        "- 省级总量维持 A_share 不动；类级改 BU_recon，无样本格回退 12 月份额。", "",
        "## 方法与回退规则", "",
        "- 类级模型：四类分别跨省池化 LightGBM（省编码 + 截至起点前 12 月类份额），"
        "递归多步，参数 n_estimators=200/lr=0.05/num_leaves=15/min_child_samples=8。",
        "- 缩放到 A_share：逐省逐视界 `scale = A_share×(1−回退份额和)/ΣBU(非回退)`，"
        "回退格取 `A_share×滚动 12 月份额`；四类加总按最大余数取整，精确等于 A_share。",
        "- 回退判据：该省该类全历史无正样本（`class_history_sum<=0`）或 P2 质量闸判「不可用」；"
        "该省 BU 合计≤0 时整省回退。",
        "- 每格落 `method=bu_recon|share_fallback`，并保留 `td_a_value` 对照。", "",
        "## 交付计数", "",
        "- 格数 %d：bu_recon %d、share_fallback %d。" % (
            counts["cells"], counts["bu_recon"], counts["share_fallback"]),
        "- 四类加总恒等：逐省精确相等（最大差 %.1e）；逐视界省加总与全国锚见 JSON。" % (
            gap_cells), "",
        "## 切换前后：逐层 × 逐视界 WAPE%%（类级）", "",
        "| 层 | 视界 | TD_A | BU_recon | 差(pp) |", "|---|---:|---:|---:|---:|",
    ]
    for row in tier_horizon:
        md.append("| %s | h%d | %s | %s | %s |" % (
            row["group"], row["horizon"],
            "—" if row["td_a"] is None else "%.2f" % row["td_a"],
            "—" if row["bu_recon"] is None else "%.2f" % row["bu_recon"],
            "—" if row.get("diff_pp") is None else "%+.2f" % row["diff_pp"]))
    md += ["", "## 类级 WAPE%%（全 31 省合并）", "",
           "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
    for model in ("TD_A", "BU_recon"):
        md.append("| %s | %s |" % (model, " | ".join(
            "%.2f" % class_wape[model][str(h)] for h in HORIZONS)))
    md += ["", "## 逐省改善/变差（类级 WAPE，负数为改善）", ""]
    for h in HORIZONS:
        item = improved_summary[str(h)]
        md.append("- h%d：改善 %d 省、变差 %d 省；改善：%s；变差：%s。" % (
            h, item["improved"], item["worse"],
            "、".join(item["improved_provinces"]) or "无",
            "、".join(item["worse_provinces"]) or "无"))
    md += ["", "## 边界", "",
           "- 只读生成，未写库、未改 Chronos-2 参数、未重启 7860。",
           "- 受限省仍按 cell tier 标注，仅参考；总量层与 P0/P1/A 回测不变。",
           "- 回测对照来自 stage7c 24 起点，切换后交付值为 2026-12 起，二者不混作同一评估窗。"]
    (OUT / (STEM + ".md")).write_text("\n".join(md), encoding="utf-8")

    switch_md = [
        "# 省级四类切换前后对照（TD_A vs BU_recon）", "",
        "- 回测窗：24 起点 2023-12~2025-11，h=1/3/6/12；类级 WAPE，负差为 BU_recon 改善。",
        "- 分层：可用省按规模 大/中/小；受限 4 省单列。", "",
        "| 层 | 视界 | TD_A | BU_recon | 差(pp) |", "|---|---:|---:|---:|---:|",
    ]
    for row in tier_horizon:
        switch_md.append("| %s | h%d | %s | %s | %s |" % (
            row["group"], row["horizon"],
            "—" if row["td_a"] is None else "%.2f" % row["td_a"],
            "—" if row["bu_recon"] is None else "%.2f" % row["bu_recon"],
            "—" if row.get("diff_pp") is None else "%+.2f" % row["diff_pp"]))
    switch_md += ["", "## 逐省（h1）", "", "| 省 | 层 | TD_A | BU_recon | 差(pp) | 结论 |",
                  "|---|---|---:|---:|---:|---|"]
    for _, row in switch[switch["horizon"] == 1].sort_values("diff_pp").iterrows():
        switch_md.append("| %s | %s | %s | %s | %s | %s |" % (
            row["province"], row["group"],
            "—" if row["td_a"] is None else "%.2f" % row["td_a"],
            "—" if row["bu_recon"] is None else "%.2f" % row["bu_recon"],
            "—" if row["diff_pp"] is None else "%+.2f" % row["diff_pp"],
            "改善" if row["improved"] else "变差"))
    (OUT / (SWITCH_STEM + ".md")).write_text("\n".join(switch_md), encoding="utf-8")

    print(json.dumps({
        "run_id": RUN_ID,
        "counts": {k: counts[k] for k in ("cells", "bu_recon", "share_fallback")},
        "gap": gap_cells,
        "tier_horizon": tier_horizon,
        "improved": {h: (improved_summary[str(h)]["improved"],
                         improved_summary[str(h)]["worse"]) for h in HORIZONS},
        "horizon_anchor_gap": horizon_anchor_gap,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
