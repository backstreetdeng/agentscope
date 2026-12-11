# -*- coding: utf-8 -*-
"""CHRONOS-016/017 12/22—25 批次：省级分组稳定性、全国-省级协调、B0 起点敏感性。

运行（forecast-engine 目录）：
  .../Scripts/python.exe -B experiments/2026-12-national-multifactor/backtests/stage2c_groups_coord_sensitivity.py --task all

边界：
- 不改生产代码、生产表、Chronos-2 参数；只读现有回测明细与数据。
- 协调校准只用目标月之前的信息：滚动 12 月份额 × 全国 B0 预测；
  偏差修正只用更早起点的历史实际/预测比，不使用目标月实际值。
- 分组与可交付判定阈值在脚本内冻结：可用省、P1 h1 WAPE <= 20% 且不比 P0 差 1pp 以上。
"""
import argparse
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
import sys  # noqa: E402
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402

REGION = {
    "北京": "东部", "天津": "东部", "河北": "东部", "上海": "东部", "江苏": "东部",
    "浙江": "东部", "福建": "东部", "山东": "东部", "广东": "东部", "海南": "东部",
    "山西": "中部", "安徽": "中部", "江西": "中部", "河南": "中部", "湖北": "中部", "湖南": "中部",
    "内蒙古": "西部", "广西": "西部", "重庆": "西部", "四川": "西部", "贵州": "西部",
    "云南": "西部", "西藏": "西部", "陕西": "西部", "甘肃": "西部", "青海": "西部",
    "宁夏": "西部", "新疆": "西部",
    "辽宁": "东北", "吉林": "东北", "黑龙江": "东北",
}

DELIVER_WAPE_MAX = 20.0
DELIVER_DELTA_VS_P0_MAX = 1.0


def next_ym(ym):
    year, month = map(int, ym.split("-"))
    year, month = divmod(year * 12 + month - 1 + 1, 12)
    return "%04d-%02d" % (year, month + 1)


def load_province_backtest():
    path = rb.TASK_ROOT / "CHRONOS-017" / "outputs" / "backtest_province_P0_P1_20261211.csv"
    return pd.read_csv(path, encoding="utf-8-sig"), path


def load_quality():
    path = rb.TASK_ROOT / "CHRONOS-017" / "outputs" / "province_data_quality_20261210.csv"
    return pd.read_csv(path, encoding="utf-8-sig"), path


def assign_size(monthly_mean):
    """按省月均销量排序：前 10 大、次 10 中、其余 11 小。"""
    order = sorted(monthly_mean, key=lambda p: monthly_mean[p], reverse=True)
    label = {}
    for rank, province in enumerate(order):
        label[province] = "大" if rank < 10 else ("中" if rank < 20 else "小")
    return label


def run_groups(run_id, generated_at):
    detail, detail_path = load_province_backtest()
    quality, quality_path = load_quality()
    qmap = {str(r["省份"]): r for _, r in quality.iterrows()}
    months = quality["月均销量"].astype(float)
    size_map = assign_size({str(p): float(months.iloc[i]) for i, p in enumerate(quality["省份"])})

    h1 = detail[detail.horizon == 1]
    rows = []
    for province, group in h1.groupby("entity"):
        province = str(province)
        item = {
            "province": province,
            "region": REGION.get(province, "未分组"),
            "size_group": size_map.get(province, "未分组"),
            "tier": str(group["tier"].iloc[0]),
            "monthly_mean": float(qmap[province]["月均销量"]) if province in qmap else None,
            "cv": float(qmap[province]["变异系数CV"]) if province in qmap else None,
        }
        for model in ("P0", "P1"):
            sub = group[group.model == model]
            metrics = rb.metric_block(sub)
            item[model + "_wape_pct"] = metrics["wape_pct"]
            item[model + "_mae"] = metrics["mae"]
            item[model + "_bias_pct"] = metrics["bias_pct"]
            ape = (sub["abs_error"] / sub["actual"]).replace([np.inf, -np.inf], np.nan).dropna()
            if len(ape):
                p10, p50, p90 = np.percentile(ape, [10, 50, 90])
                item[model + "_ape_p10_pct"] = round(100 * float(p10), 2)
                item[model + "_ape_median_pct"] = round(100 * float(p50), 2)
                item[model + "_ape_p90_pct"] = round(100 * float(p90), 2)
            else:
                item[model + "_ape_p10_pct"] = None
                item[model + "_ape_median_pct"] = None
                item[model + "_ape_p90_pct"] = None
        item["delta_p1_minus_p0_pp"] = (
            round(item["P1_wape_pct"] - item["P0_wape_pct"], 2)
            if item["P1_wape_pct"] is not None and item["P0_wape_pct"] is not None else None)
        deliver = (item["tier"] == "可用" and item["P1_wape_pct"] is not None
                   and item["P1_wape_pct"] <= DELIVER_WAPE_MAX
                   and item["delta_p1_minus_p0_pp"] is not None
                   and item["delta_p1_minus_p0_pp"] <= DELIVER_DELTA_VS_P0_MAX)
        item["deliverable"] = int(deliver)
        if deliver:
            reason = "可用省；P1 h1 WAPE <= %.0f%% 且不比 P0 差 %.1fpp 以上" % (
                DELIVER_WAPE_MAX, DELIVER_DELTA_VS_P0_MAX)
        elif item["tier"] != "可用":
            reason = "受限省，仅参考；不进入可交付清单"
        elif item["P1_wape_pct"] is None:
            reason = "指标不可计算"
        elif item["P1_wape_pct"] > DELIVER_WAPE_MAX:
            reason = "P1 WAPE %.1f%% 高于 %.0f%% 门槛" % (item["P1_wape_pct"], DELIVER_WAPE_MAX)
        else:
            reason = "P1 相对 P0 劣化 %+.2fpp，超过 %.1fpp 容忍" % (
                item["delta_p1_minus_p0_pp"], DELIVER_DELTA_VS_P0_MAX)
        item["deliver_reason"] = reason
        rows.append(item)

    frame = pd.DataFrame(rows).sort_values("P1_wape_pct", ascending=False)

    def group_summary(key):
        summary = []
        for name, sub in frame.groupby(key):
            provinces = list(sub["province"])
            mask = h1.entity.isin(provinces)
            entry = {"group": name, "provinces": len(provinces)}
            for model in ("P0", "P1"):
                metrics = rb.metric_block(h1[mask & (h1.model == model)])
                entry[model + "_wape_pct"] = metrics["wape_pct"]
                entry[model + "_bias_pct"] = metrics["bias_pct"]
            summary.append(entry)
        return summary

    region_summary = group_summary("region")
    size_summary = group_summary("size_group")
    deliverable = frame[frame.deliverable == 1]["province"].tolist()
    restricted = frame[frame.tier == "受限"]["province"].tolist()

    payload = {
        "run_id": run_id, "generated_at": generated_at, "git_commit": rb.git_commit(),
        "task": "CHRONOS-017", "stage": "第三阶段 T202/T301 省级分组稳定性与可交付清单",
        "protocol": {
            "source": str(detail_path.relative_to(rb.PROJECT_ROOT)),
            "horizon": 1, "origins": int(h1.origin.nunique()),
            "origin_months": sorted(h1.origin.unique()),
            "criteria": {
                "deliverable": ("tier=可用 且 P1 h1 WAPE <= %.0f%% 且 P1-P0 <= %.1fpp"
                                % (DELIVER_WAPE_MAX, DELIVER_DELTA_VS_P0_MAX)),
                "error_interval": "逐省逐起点 APE 的 P10/P50/P90（12 起点）",
                "region": "东部10/中部6/西部12/东北3（国家统计局口径）",
                "size": "按省月均销量降序：前10大、次10中、其余11小",
            },
        },
        "quality_source": str(quality_path.relative_to(rb.PROJECT_ROOT)),
        "summary": {
            "provinces": int(len(frame)),
            "deliverable": deliverable,
            "deliverable_count": len(deliverable),
            "restricted": restricted,
            "region": region_summary,
            "size": size_summary,
        },
        "notes": [
            "分组只用于解释误差结构，不改变省级 MVP 的逐省输出与 tier 判定。",
            "受限 4 省（上海、宁夏、青海、西藏）不进入可交付清单，保留参考值。",
            "WAPE 来自同任务 12 起点 h1 回测，不是 2026-12 单月真实精度。",
            "消费方：CHRONOS-017 TASK.md 与本报告；不改生产路由。",
        ],
    }
    return frame, payload


def render_groups_md(payload, frame):
    lines = [
        "# 省级分组稳定性与可交付清单（CHRONOS-017 T202/T301）", "",
        "- run_id：`%s`；生成时间：%s；Git commit `%s`" % (
            payload["run_id"], payload["generated_at"], payload["git_commit"]),
        "- 口径：12 起点 h1；可交付判据：%s。" % payload["protocol"]["criteria"]["deliverable"], "",
        "## 区域汇总", "",
        "| 区域 | 省数 | P0 WAPE% | P1 WAPE% | P1 Bias% |",
        "|---|---:|---:|---:|---:|",
    ]
    for row in payload["summary"]["region"]:
        lines.append("| %s | %d | %s | %s | %s |" % (
            row["group"], row["provinces"], row["P0_wape_pct"], row["P1_wape_pct"],
            row["P1_bias_pct"]))
    lines += ["", "## 规模分组", "",
              "| 规模 | 省数 | P0 WAPE% | P1 WAPE% | P1 Bias% |", "|---|---:|---:|---:|---:|"]
    for row in payload["summary"]["size"]:
        lines.append("| %s | %d | %s | %s | %s |" % (
            row["group"], row["provinces"], row["P0_wape_pct"], row["P1_wape_pct"],
            row["P1_bias_pct"]))
    lines += ["", "## 逐省 h1 与误差区间", "",
              "| 省份 | 区域 | 规模 | 判定 | P0 WAPE% | P1 WAPE% | 差值(pp) | P1 APE P10~P90% | 可交付 | 说明 |",
              "|---|---|---|---|---:|---:|---:|---|---:|---|"]
    for row in frame.itertuples():
        interval = ("%.1f~%.1f" % (row.P1_ape_p10_pct, row.P1_ape_p90_pct)
                    if pd.notna(row.P1_ape_p10_pct) else "n/a")
        lines.append("| %s | %s | %s | %s | %s | %s | %+.2f | %s | %d | %s |" % (
            row.province, row.region, row.size_group, row.tier, row.P0_wape_pct,
            row.P1_wape_pct, row.delta_p1_minus_p0_pp, interval, row.deliverable,
            row.deliver_reason))
    lines += ["", "## 结论", "",
              "- 可交付（P1）%d 省：%s。" % (
                  payload["summary"]["deliverable_count"],
                  "、".join(payload["summary"]["deliverable"])),
              "- 受限 4 省单列参考：%s。" % "、".join(payload["summary"]["restricted"]),
              "- 分组差异只用于误差解释；不改省级 MVP 输出与 tier。", ""]
    return "\n".join(lines)


def run_coordination(run_id, generated_at):
    nat, months_n, nat_path = rb.load_national()
    _, wide, months_p, prov_path = rb.load_province()
    origins = rb.choose_origins(len(months_p), max(rb.HORIZONS), rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)
    origin_months = [months_p[o] for o in origins]
    nat_idx = {ym: i for i, ym in enumerate(months_n)}
    nat_values = [float(v) for v in nat["total"]]
    nat_total = nat.set_index("ym")["total"].astype(float)

    forecasts = {}
    for o in origins:
        o_n = nat_idx[months_p[o]]
        model, _ = rb.fit_lgbm(nat_values, o_n, months_n, rb.NATIONAL_PARAMS)
        forecasts[months_p[o]] = [float(x) for x in rb.predict_lgbm(
            model, nat_values, o_n, max(rb.HORIZONS), months_n)]

    history = {(p, h): [] for p in wide.columns for h in rb.HORIZONS}
    records = []
    origin_rows = []
    for o in origins:
        lo = max(0, o - 11)
        denom = float(nat_total.reindex(months_p[lo:o + 1]).sum())
        origin_ym = months_p[o]
        sum_a = {h: 0.0 for h in rb.HORIZONS}
        sum_b = {h: 0.0 for h in rb.HORIZONS}
        for province in wide.columns:
            share = float(wide[province].iloc[lo:o + 1].sum()) / denom if denom > 0 else 0.0
            for h in rb.HORIZONS:
                actual = float(wide[province].iloc[o + h])
                pred_a = share * forecasts[origin_ym][h - 1]
                ratios = [r for r in history[(province, h)] if r is not None]
                ratio = float(np.median(ratios)) if len(ratios) >= 2 else 1.0
                ratio = min(max(ratio, 0.5), 2.0)
                pred_b = pred_a * ratio
                history[(province, h)].append(actual / pred_a if pred_a > 0 else None)
                sum_a[h] += pred_a
                sum_b[h] += pred_b
                for model_name, pred in (("A_share", pred_a), ("B_share_bias", pred_b)):
                    records.append({
                        "run_id": run_id, "scope": "province", "entity": province,
                        "tier": "受限" if province in rb.RESTRICTED else "可用",
                        "model": model_name, "origin": origin_ym,
                        "target_ym": months_p[o + h],
                        "horizon": h, "actual": actual, "prediction": pred,
                        "error": pred - actual, "abs_error": abs(pred - actual),
                        "sq_error": (pred - actual) ** 2, "downgraded": 0,
                    })
        origin_rows.append({
            "origin": origin_ym, "target_ym": months_p[o + 1],
            "national_b0_pred": round(forecasts[origin_ym][0], 0),
            "province_sum_A": round(sum_a[1], 0),
            "province_sum_B": round(sum_b[1], 0),
            "province_actual_sum": round(float(wide.iloc[o + 1].sum()), 0),
            "gap_A": round(sum_a[1] - forecasts[origin_ym][0], 0),
        })
    detail = pd.DataFrame(records)

    metrics = {}
    for model_name in ("A_share", "B_share_bias"):
        metrics[model_name] = {str(h): rb.metric_block(
            detail[(detail.model == model_name) & (detail.horizon == h)])
            for h in rb.HORIZONS}
        for tier in ("可用", "受限"):
            metrics[model_name]["tier_" + tier] = rb.metric_block(
                detail[(detail.model == model_name) & (detail.tier == tier)
                       & (detail.horizon == 1)])
    p0p1 = {}
    p0p1_path = rb.TASK_ROOT / "CHRONOS-017" / "outputs" / "backtest_province_P0_P1_20261211.json"
    if p0p1_path.is_file():
        ref = json.loads(p0p1_path.read_text(encoding="utf-8"))
        p0p1 = {m: {str(h): ref["metrics"]["pooled_by_horizon"][m][str(h)]
                    for h in rb.HORIZONS} for m in ("P0", "P1")}

    # 2026-12 预测：全国 B0 + 最近 12 月份额；B 用 12 个回测起点的历史比值中位数
    origin = len(months_p) - 1
    o_n = nat_idx[months_p[origin]]
    model, _ = rb.fit_lgbm(nat_values, o_n, months_n, rb.NATIONAL_PARAMS)
    months_n_ext = months_n + [next_ym(months_n[-1])]
    nat_b0_202612 = float(rb.predict_lgbm(model, nat_values, o_n, 1, months_n_ext)[0])
    lo = max(0, origin - 11)
    denom = float(nat_total.reindex(months_p[lo:origin + 1]).sum())
    forecast_rows = []
    for province in wide.columns:
        share = float(wide[province].iloc[lo:origin + 1].sum()) / denom if denom > 0 else 0.0
        ratios = [r for r in history[(province, 1)] if r is not None]
        ratio = float(np.median(ratios)) if len(ratios) >= 2 else 1.0
        ratio = min(max(ratio, 0.5), 2.0)
        forecast_rows.append({
            "province": province, "share": share,
            "pred_A": share * nat_b0_202612, "pred_B": share * nat_b0_202612 * ratio,
            "bias_ratio": ratio, "tier": "受限" if province in rb.RESTRICTED else "可用",
        })
    forecast = pd.DataFrame(forecast_rows)
    sum_a_raw = float(forecast["pred_A"].sum())
    sum_b_raw = float(forecast["pred_B"].sum())
    forecast["pred_A"] = forecast["pred_A"].round(0)
    forecast["pred_B"] = forecast["pred_B"].round(0)

    agg_path = rb.TASK_ROOT / "CHRONOS-016" / "outputs" / "aggregate_national_vs_province_20261211.json"
    agg = json.loads(agg_path.read_text(encoding="utf-8")) if agg_path.is_file() else {}
    national_n2 = agg.get("national_forecast", {}).get("N2")
    p1_sum = agg.get("province_sum_forecast")

    payload = {
        "run_id": run_id, "generated_at": generated_at, "git_commit": rb.git_commit(),
        "task": "CHRONOS-016/017", "stage": "第五阶段 T402 全国-省级协调校准",
        "protocol": {
            "horizon": 1, "origins": len(origin_months), "origin_months": origin_months,
            "share": "省份额=该省最近12月总量/全国最近12月实际总量；份额之和=1",
            "national_forecast": "全国 B0 LightGBM 在起点只用历史数据的 h=1 预测（非目标月实际值）",
            "A_share": "滚动份额 × 全国 B0 预测",
            "B_share_bias": ("A × 该省该视界更早起点的实际/预测比中位数"
                             "（>=2 个历史起点；无则 1.0；截断 0.5~2.0）"),
            "no_target_actual": "校准只用起点及以前信息，不使用目标月实际值",
        },
        "data": {
            "national_file": str(nat_path.relative_to(rb.PROJECT_ROOT)),
            "province_file": str(prov_path.relative_to(rb.PROJECT_ROOT)),
            "national_sha256": rb.sha256_of(nat_path),
            "province_sha256": rb.sha256_of(prov_path),
        },
        "metrics": {"coordination": metrics, "P0_P1_reference": p0p1},
        "by_origin": origin_rows,
        "forecast_2026_12": {
            "national_b0": round(nat_b0_202612, 0),
            "share_sum_A": round(sum_a_raw, 0),
            "share_sum_B": round(sum_b_raw, 0),
            "province_sum_P1": p1_sum,
            "national_N2": national_n2,
            "gap_before_P1_vs_N2": round(p1_sum - national_n2, 0) if p1_sum and national_n2 else None,
            "gap_after_A_vs_N2": (round(nat_b0_202612 - national_n2, 0)
                                  if national_n2 else None),
            "gap_after_B_vs_N2": (round(sum_b_raw - national_n2, 0)
                                  if national_n2 else None),
            "per_province": json.loads(forecast.to_json(orient="records")),
        },
        "verdict": {
            "consistency": "A 的省加总恒等于全国 B0 预测（份额和为 1），聚合一致性由构造保证。",
            "accuracy": "A/B 的省级 WAPE 与 P0/P1 同窗对比见 metrics；不据此替换省级 MVP。",
            "deployability": ("A 可部署：只用历史份额与全国预测；B 可部署但依赖历史比值稳定性，"
                              "需持续监控比值漂移。"),
            "limit": "本校准不解决全国与省级模型谁更准的问题，只把两者差异归零或显式量化。",
        },
        "notes": [
            "份额分母为全国实际总量；重叠 59 月省级加总与全国实际差 0，故份额之和为 1。",
            "偏差修正使用更早起点的实际/预测比，时间上不使用目标月实际值。",
            "2026-12 的 P1 加总与全国 N2 取自既有 aggregate 产物，仅作对比，不改其数值。",
            "消费方：CHRONOS-016/017 TASK.md；不改生产路由与接口。",
        ],
    }
    return detail, payload, forecast


def render_coordination_md(payload, forecast):
    c = payload["metrics"]["coordination"]
    ref = payload["metrics"]["P0_P1_reference"]
    f = payload["forecast_2026_12"]
    lines = [
        "# 全国-省级协调校准回测（CHRONOS-016/017 T402）", "",
        "- run_id：`%s`；生成时间：%s；Git commit `%s`" % (
            payload["run_id"], payload["generated_at"], payload["git_commit"]),
        "- 协议：%d 起点（%s~%s），h=1/3/6/12；A=滚动 12 月份额×全国 B0 的多步预测；"
        "B=A×该视界更早起点的实际/预测比中位数。" % (
            payload["protocol"]["origins"], payload["protocol"]["origin_months"][0],
            payload["protocol"]["origin_months"][-1]), "",
        "## 省级精度（同窗 12 起点，逐视界）", "",
        "| 模型 | h | WAPE% | MAE | RMSE | Bias% |", "|---|---:|---:|---:|---:|---:|",
    ]
    for name, label in (("A_share", "A 份额×全国B0"), ("B_share_bias", "B 份额+偏差修正")):
        for h in rb.HORIZONS:
            m = c[name][str(h)]
            lines.append("| %s | %d | %s | %s | %s | %s |" % (
                label, h, m["wape_pct"], m["mae"], m["rmse"], m["bias_pct"]))
    if ref:
        for name, label in (("P0", "P0 季节朴素（参考）"), ("P1", "P1 LightGBM（参考）")):
            for h in rb.HORIZONS:
                m = ref[name][str(h)]
                lines.append("| %s | %d | %s | %s | %s | %s |" % (
                    label, h, m["wape_pct"], m["mae"], m["rmse"], m["bias_pct"]))
    lines += ["", "## h1 分组（可用/受限）", "",
              "| 模型 | 可用省 WAPE% | 受限省 WAPE% |", "|---|---:|---:|"]
    for name, label in (("A_share", "A 份额×全国B0"), ("B_share_bias", "B 份额+偏差修正")):
        lines.append("| %s | %s | %s |" % (
            label, c[name]["tier_可用"]["wape_pct"], c[name]["tier_受限"]["wape_pct"]))
    lines += ["", "## 2026-12 汇总差（校准前/后）", "",
              "| 口径 | 值 |", "|---|---:|",
              "| 全国 B0 预测 | %.0f |" % f["national_b0"],
              "| 全国 N2（政策+油价） | %s |" % f["national_N2"],
              "| 省级 P1 加总（校准前） | %.0f |" % f["province_sum_P1"],
              "| 校准前差（P1−N2） | %.0f |" % f["gap_before_P1_vs_N2"],
              "| A 加总 | %.0f |" % f["share_sum_A"],
              "| 校准后差 A（A−N2） | %.0f |" % f["gap_after_A_vs_N2"],
              "| B 加总 | %.0f |" % f["share_sum_B"],
              "| 校准后差 B（B−N2） | %.0f |" % f["gap_after_B_vs_N2"], "",
              "## 逐起点聚合差（A−全国B0）", "",
              "| 起点 | 目标月 | 全国B0 | A 加总 | 实际加总 | A−B0 |", "|---|---|---:|---:|---:|---:|"]
    for row in payload["by_origin"]:
        lines.append("| %s | %s | %.0f | %.0f | %.0f | %.0f |" % (
            row["origin"], row["target_ym"], row["national_b0_pred"], row["province_sum_A"],
            row["province_actual_sum"], row["gap_A"]))
    lines += ["", "## 2026-12 逐省校准（前 10，按 A 降序）", "",
              "| 省份 | 份额 | A | B | 偏差比 | 判定 |", "|---|---:|---:|---:|---:|---|"]
    for row in sorted(f["per_province"], key=lambda r: r["pred_A"], reverse=True)[:10]:
        lines.append("| %s | %.4f | %.0f | %.0f | %.3f | %s |" % (
            row["province"], row["share"], row["pred_A"], row["pred_B"],
            row["bias_ratio"], row["tier"]))
    lines += ["", "## 结论", "",
              "- %s" % payload["verdict"]["consistency"],
              "- %s" % payload["verdict"]["accuracy"],
              "- %s" % payload["verdict"]["deployability"],
              "- %s" % payload["verdict"]["limit"], ""]
    return "\n".join(lines)


def origin_sets(n_months):
    base = rb.choose_origins(n_months, max(rb.HORIZONS), rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)
    return {
        "base12": base,
        "drop_first3": base[3:],
        "drop_last3": base[:-3],
        "drop_both3": base[3:-3],
        "window24": rb.choose_origins(n_months, max(rb.HORIZONS), 24, rb.MIN_TRAIN_MONTHS),
    }


def run_sensitivity(run_id, generated_at):
    df, months, path = rb.load_national()
    sets = origin_sets(len(months))
    rows = []
    for set_name, origins in sets.items():
        for series in rb.SERIES:
            values = [float(v) for v in df[series]]
            records = []
            for o in origins:
                naive = rb.predict_naive(values, o, 1)[0]
                model, _ = rb.fit_lgbm(values, o, months, rb.NATIONAL_PARAMS)
                pred = rb.predict_lgbm(model, values, o, 1, months)[0]
                actual = float(values[o + 1])
                for model_name, value in (("N0", naive), ("B0", pred)):
                    records.append({
                        "run_id": run_id, "scope": "national", "entity": series,
                        "tier": "全国", "model": model_name, "origin": months[o],
                        "target_ym": months[o + 1], "horizon": 1,
                        "actual": actual, "prediction": value,
                        "error": value - actual, "abs_error": abs(value - actual),
                        "sq_error": (value - actual) ** 2, "downgraded": 0,
                    })
            frame = pd.DataFrame(records)
            for model_name in ("N0", "B0"):
                metrics = rb.metric_block(frame[frame.model == model_name])
                rows.append({
                    "origin_set": set_name, "series": series, "model": model_name,
                    "n_origins": len(origins),
                    "first_origin": months[origins[0]], "last_origin": months[origins[-1]],
                    "wape_pct": metrics["wape_pct"], "mae": metrics["mae"],
                    "rmse": metrics["rmse"], "bias_pct": metrics["bias_pct"],
                })
    detail = pd.DataFrame(rows)
    table = {}
    for set_name in sets:
        table[set_name] = {}
        for series in rb.SERIES:
            sub = detail[(detail.origin_set == set_name) & (detail.series == series)]
            table[set_name][series] = {
                "N0": float(sub[sub.model == "N0"]["wape_pct"].iloc[0]),
                "B0": float(sub[sub.model == "B0"]["wape_pct"].iloc[0]),
            }
    base_total = table["base12"]["total"]["B0"]
    b0_values = [table[name]["total"]["B0"] for name in sets]
    payload = {
        "run_id": run_id, "generated_at": generated_at, "git_commit": rb.git_commit(),
        "task": "CHRONOS-016", "stage": "第五阶段 T401 B0 起点敏感性",
        "protocol": {
            "horizon": 1,
            "sets": {name: {"n_origins": len(o), "first_origin": months[o[0]],
                            "last_origin": months[o[-1]]} for name, o in sets.items()},
            "same_model": "每个起点重新训练 B0，参数与基准回测一致",
            "target_rule": "origin+1",
        },
        "data": {"file": str(path.relative_to(rb.PROJECT_ROOT)), "sha256": rb.sha256_of(path),
                 "first_month": months[0], "last_month": months[-1]},
        "table": table,
        "verdict": {
            "total_b0_range_pct": [min(b0_values), max(b0_values)],
            "total_b0_spread_pp": round(max(b0_values) - min(b0_values), 2),
            "base12_total_b0": base_total,
            "stable": bool(max(b0_values) - min(b0_values) <= 3.0),
            "note": ("B0 在去首尾起点与 24 起点窗口下 h1 WAPE 的波动范围；"
                     "波动 <= 3pp 视为非单点偶然。"),
        },
        "notes": [
            "同一模型、同一数据，只改变滚动起点集合；不重新调参。",
            "base12 与主回测同窗；window24 增加 12 个更早起点，训练历史相应更短。",
            "消费方：CHRONOS-016 TASK.md；不改生产模型。",
        ],
    }
    return detail, payload


def render_sensitivity_md(payload):
    p = payload["protocol"]
    lines = [
        "# 全国 B0 起点敏感性（CHRONOS-016 T401）", "",
        "- run_id：`%s`；生成时间：%s；Git commit `%s`" % (
            payload["run_id"], payload["generated_at"], payload["git_commit"]),
        "- h=1；同一 B0 模型，只改变滚动起点集合。", "",
        "| 起点集 | 起点数 | 首起点 | 末起点 |", "|---|---:|---|---|",
    ]
    for name, item in p["sets"].items():
        lines.append("| %s | %d | %s | %s |" % (
            name, item["n_origins"], item["first_origin"], item["last_origin"]))
    lines += ["", "## total h1 WAPE 稳定性", "",
              "| 起点集 | N0 WAPE% | B0 WAPE% | B0−N0(pp) |", "|---|---:|---:|---:|"]
    for name in p["sets"]:
        row = payload["table"][name]["total"]
        lines.append("| %s | %.2f | %.2f | %+.2f |" % (
            name, row["N0"], row["B0"], row["B0"] - row["N0"]))
    lines += ["", "## 分序列 B0 h1 WAPE%", "",
              "| 序列 | %s |" % " | ".join(p["sets"].keys()),
              "|---|" + "---:|" * len(p["sets"])]
    for series in ("total", "bev", "phev", "hev", "ice"):
        values = " | ".join("%.2f" % payload["table"][name][series]["B0"] for name in p["sets"])
        lines.append("| %s | %s |" % (series, values))
    v = payload["verdict"]
    lines += ["", "## 结论", "",
              "- total B0 h1 WAPE 区间 %.2f%%~%.2f%%，极差 %.2fpp；base12=%.2f%%。" % (
                  v["total_b0_range_pct"][0], v["total_b0_range_pct"][1],
                  v["total_b0_spread_pp"], v["base12_total_b0"]),
              "- %s" % ("极差 <= 3pp，结论不是单一窗口偶然。" if v["stable"]
                        else "极差 > 3pp，需按起点窗口分别表述，不能外推单一数字。"),
              "- %s" % v["note"], ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="省级分组、协调校准、B0 起点敏感性")
    parser.add_argument("--task", default="all", choices=["all", "groups", "coordination", "sensitivity"])
    args = parser.parse_args(argv)
    run_id = "bt-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    if args.task in ("all", "groups"):
        frame, payload = run_groups(run_id, generated_at)
        csv_path, json_path, md_path, log_path = rb.write_outputs(
            "CHRONOS-017", "province_group_stability", frame, payload,
            ["%s groups run_id=%s" % (generated_at, run_id)])
        md_path.write_text(render_groups_md(payload, frame), encoding="utf-8")
        print("groups done: %s" % csv_path)
    if args.task in ("all", "coordination"):
        detail, payload, forecast = run_coordination(run_id, generated_at)
        csv_path, json_path, md_path, log_path = rb.write_outputs(
            "CHRONOS-016", "coordination_national_province", detail, payload,
            ["%s coordination run_id=%s" % (generated_at, run_id)])
        md_path.write_text(render_coordination_md(payload, forecast), encoding="utf-8")
        print("coordination done: %s" % csv_path)
    if args.task in ("all", "sensitivity"):
        detail, payload = run_sensitivity(run_id, generated_at)
        csv_path, json_path, md_path, log_path = rb.write_outputs(
            "CHRONOS-016", "backtest_national_B0_origin_sensitivity", detail, payload,
            ["%s sensitivity run_id=%s" % (generated_at, run_id)])
        md_path.write_text(render_sensitivity_md(payload), encoding="utf-8")
        print("sensitivity done: %s" % csv_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
