# -*- coding: utf-8 -*-
"""CHRONOS-016/017 第二阶段补充：B0/N1/N2、省级 MVP、C1/C2 对照、汇总差异。

运行（项目根目录）：
  ../Scripts/python.exe -B forecast-engine/experiments/2026-12-national-multifactor/backtests/stage2b_n2n3_mvp.py --task n2n3
  ... --task mvp / c2 / aggregate / c1 / all

口径与边界：
- B0 = 历史销量 LightGBM 基线（月份/季节/滞后/滚动/同比，旧称 N1）。
- N1 = B0 + 政策/购置税乘数（events.csv usable=yes，仅 2024-08~11，滞后一月）。
  评估窗 2025-01~2026-11 无可用事件，N1 结果标未验证，不得解释为政策效应。
- N2 = N1 + 全国汽油价格特征（发改委口径月末有效价，元/吨；无现成 92# 元/升月均价）。
  预测期油价按随机游走持平（只用起点及以前已知价），不使用目标月实际油价。
- C1 = 生产 Chronos-2 原样零样本回测（不重训、不改参数）。
- C2 = 现有份额法近似对照（省份额 × 目标月全国实际值，oracle 锚），非 routing-v4 四类全链路。
- 不改生产代码、生产表、生产默认模型。
"""
import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402

OIL_NAMES = ["oil_level", "oil_mom", "oil_yoy", "oil_roll3", "oil_roll12"]
POLICY_NAMES = ["policy_mult_lag1"]


def _nan():
    return float("nan")


def next_ym(ym):
    year, month = map(int, ym.split("-"))
    year, month = divmod(year * 12 + month - 1 + 1, 12)
    return "%04d-%02d" % (year, month + 1)


def load_oil_monthly(months):
    """全国汽油月末有效价（元/吨）。无 92# 元/升月均价，使用发改委口径代理。"""
    path = rb.FORECAST_ROOT / "share-files" / "tasks" / "CHRONOS-009" / "data" / "exo_series_point.csv"
    frame = pd.read_csv(path, encoding="utf-8-sig")
    gas = frame[frame["item"] == "gasoline"].copy()
    gas["dt"] = pd.to_datetime(gas["obs_date"])
    gas = gas.sort_values("dt")
    gas["ym"] = gas["dt"].dt.strftime("%Y-%m")
    month_last = gas.groupby("ym")["price_yuan_per_ton"].last()
    full = [str(p) for p in pd.period_range("2013-03", "2026-11", freq="M")]
    month_last = month_last.reindex(full).ffill()
    values = [float(month_last[ym]) if ym in month_last.index and pd.notna(month_last[ym])
              else _nan() for ym in months]
    return values, path, month_last


def load_policy_monthly(months):
    """可用政策事件乘数（按 scope），返回 all/ice/nev 三条月序列。"""
    path = rb.FORECAST_ROOT / "data" / "events.csv"
    frame = pd.read_csv(path, encoding="utf-8-sig", comment="#")
    usable = frame[(frame["usable"] == "yes") & frame["date_start"].notna()]
    series = {scope: [1.0] * len(months) for scope in ("all", "ice", "nev")}
    covered = []
    for _, row in usable.iterrows():
        start = str(row["date_start"])[:7]
        end = str(row["date_end"])[:7] if pd.notna(row["date_end"]) else start
        scope = row["scope"] if row["scope"] in series else "all"
        factor = float(row["mult_base"])
        for i, ym in enumerate(months):
            if start <= ym <= end:
                series[scope][i] *= factor
                covered.append(ym)
    return series, path, int(len(usable)), sorted(set(covered))


def _mean_ok(values):
    arr = np.asarray(values, dtype=float)
    return float(np.nanmean(arr)) if np.isfinite(arr).any() else _nan()


def ext_vector(values, pos, months, oil, policy, use_policy, cap=None, use_oil=True):
    row = rb.feature_vector(values, pos, months)
    cap = pos - 1 if cap is None else cap
    if use_oil and cap >= 0 and not math.isnan(oil[cap]):
        row.append(oil[cap])
        row.append(oil[cap] / oil[cap - 1] - 1.0
                   if cap >= 1 and oil[cap - 1] and not math.isnan(oil[cap - 1]) else _nan())
        row.append(oil[cap] / oil[cap - 12] - 1.0
                   if cap >= 12 and oil[cap - 12] and not math.isnan(oil[cap - 12]) else _nan())
        row.append(_mean_ok(oil[max(0, cap - 2):cap + 1]))
        row.append(_mean_ok(oil[max(0, cap - 11):cap + 1]))
    else:
        row.extend([_nan()] * len(OIL_NAMES))
    if use_policy:
        row.append(policy[cap] if cap >= 0 else 1.0)
    return row


def fit_ext(values, origin, months, params, oil, policy, use_policy, use_oil=True):
    x = np.asarray([ext_vector(values, p, months, oil, policy, use_policy, use_oil=use_oil)
                    for p in range(rb.FEATURE_MIN_HIST, origin + 1)], dtype=float)
    y = np.asarray(values[rb.FEATURE_MIN_HIST:origin + 1], dtype=float)
    model = rb.lgb.LGBMRegressor(**params)
    model.fit(x, y)
    return model, len(y)


def predict_ext(model, values, origin, max_horizon, months, oil, policy, use_policy, use_oil=True):
    hist = [float(v) for v in values[:origin + 1]]
    preds = []
    for k in range(1, max_horizon + 1):
        pos = origin + k
        cap = min(pos - 1, origin)
        x = np.asarray([ext_vector(hist, pos, months, oil, policy, use_policy, cap, use_oil)],
                       dtype=float)
        yhat = max(float(model.predict(x)[0]), 1.0)
        preds.append(yhat)
        hist.append(yhat)
    return preds


def _metrics_table(detail, models):
    out = {}
    for series in rb.SERIES:
        out[series] = {}
        for model in models:
            out[series][model] = {}
            for h in rb.HORIZONS:
                sub = detail[(detail.entity == series) & (detail.model == model)
                             & (detail.horizon == h)]
                out[series][model][str(h)] = rb.metric_block(sub)
    return out


def _delta(table, models):
    deltas = {}
    for series in rb.SERIES:
        deltas[series] = {}
        for name, (left, right) in models.items():
            deltas[series][name] = {}
            for h in rb.HORIZONS:
                lv = table[series][left][str(h)]["wape_pct"]
                rv = table[series][right][str(h)]["wape_pct"]
                deltas[series][name][str(h)] = round(lv - rv, 2) if lv is not None and rv is not None else None
    return deltas


def run_n2n3(run_id, generated_at):
    df, months, path = rb.load_national()
    oil, oil_path, oil_month = load_oil_monthly(months)
    policy, policy_path, n_policy, policy_covered = load_policy_monthly(months)
    origins = rb.choose_origins(len(months), max(rb.HORIZONS), rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)
    records = []
    for series in rb.SERIES:
        values = [float(v) for v in df[series]]
        pol = policy["ice"] if series == "ice" else (
            policy["nev"] if series in ("bev", "phev", "hev") else policy["all"])
        for o in origins:
            naive = rb.predict_naive(values, o, max(rb.HORIZONS))
            b0, _ = rb.fit_lgbm(values, o, months, rb.NATIONAL_PARAMS)
            p_b0 = rb.predict_lgbm(b0, values, o, max(rb.HORIZONS), months)
            m1, _ = fit_ext(values, o, months, rb.NATIONAL_PARAMS, oil, pol, True, use_oil=False)
            p1 = predict_ext(m1, values, o, max(rb.HORIZONS), months, oil, pol, True, use_oil=False)
            m2, _ = fit_ext(values, o, months, rb.NATIONAL_PARAMS, oil, pol, True, use_oil=True)
            p2 = predict_ext(m2, values, o, max(rb.HORIZONS), months, oil, pol, True, use_oil=True)
            for k in rb.HORIZONS:
                target_ym = months[o + k]
                actual = float(values[o + k])
                for model_name, pred in (("N0", naive[k - 1]), ("B0", p_b0[k - 1]),
                                         ("N1", p1[k - 1]), ("N2", p2[k - 1])):
                    records.append({
                        "run_id": run_id, "scope": "national", "entity": series,
                        "tier": "全国", "model": model_name, "origin": months[o],
                        "target_ym": target_ym, "horizon": k,
                        "actual": actual, "prediction": pred,
                        "error": pred - actual, "abs_error": abs(pred - actual),
                        "sq_error": (pred - actual) ** 2, "downgraded": 0,
                    })
    detail = pd.DataFrame(records)
    table = _metrics_table(detail, ["N0", "B0", "N1", "N2"])
    deltas = _delta(table, {"B0_minus_N0": ("B0", "N0"), "N1_minus_B0": ("N1", "B0"),
                            "N2_minus_B0": ("N2", "B0"), "N2_minus_N1": ("N2", "N1")})
    pooled = {}
    for series in rb.SERIES:
        pooled[series] = {}
        for model in ("N0", "B0", "N1", "N2"):
            pooled[series][model] = rb.metric_block(
                detail[(detail.entity == series) & (detail.model == model)])

    n2_delta = deltas["total"]["N2_minus_B0"]["1"]
    n1_delta = deltas["total"]["N1_minus_B0"]["1"]
    payload = {
        "run_id": run_id, "generated_at": generated_at, "git_commit": rb.git_commit(),
        "task": "CHRONOS-016", "stage": "第三阶段 T201—T204（B0/N1/N2）",
        "naming": {
            "B0": "全国 LightGBM 历史销量基线（旧称 N1）",
            "N1": "B0 + 政策/购置税；评估窗无可用事件，结果不可识别，标未验证",
            "N2": "N1 + 全国油价；政策层为空，等价于油价敏感性",
            "deprecated": "旧「N3 = N2 + 政策乘数」作废，评估窗无事件，不代表政策效应",
        },
        "protocol": {
            "evaluation": "rolling_origin_time_series", "random_split": False,
            "horizons": list(rb.HORIZONS), "origins": len(origins),
            "origin_months": [months[o] for o in origins],
            "min_train_months": rb.MIN_TRAIN_MONTHS,
            "same_window": "N0/B0/N1/N2 使用完全相同起点与目标月",
            "metrics": "WAPE 主指标；另记 MAE/RMSE/Bias/Bias%",
        },
        "data": {
            "file": "forecast-engine/data/retail_monthly.csv", "sha256": rb.sha256_of(path),
            "rows": int(len(df)), "first_month": months[0], "last_month": months[-1],
            "data_cutoff": months[-1],
            "oil_file": str(oil_path.relative_to(rb.PROJECT_ROOT)),
            "oil_sha256": rb.sha256_of(oil_path),
            "oil_definition": ("国家发改委口径汽油最高零售价（元/吨），月末有效价；"
                               "无现成 92# 元/升月均价，按全国汽油价格代理；"
                               "预测期按随机游走持平，不使用目标月实际油价。"),
            "oil_last_months": {k: round(float(v), 1) for k, v in oil_month.tail(6).items()},
            "policy_file": str(policy_path.relative_to(rb.PROJECT_ROOT)),
            "policy_sha256": rb.sha256_of(policy_path),
            "policy_usable_events": n_policy,
            "policy_covered_months": policy_covered,
            "policy_definition": ("external_data.exo_event_multiplier 导出 events.csv 中 usable=yes 的 "
                                  "12 条（2024-08~11，all/ice/nev 三 scope），乘数滞后一月进入特征；"
                                  "评估窗 2025-01~2026-11 无可用事件。"),
        },
        "models": {
            "N0": {"name": "national_seasonal_naive", "rule": "y[t-12]"},
            "B0": {"name": "national_lgbm", "features": rb.FEATURE_NAMES,
                   "params": rb.NATIONAL_PARAMS, "note": "历史销量基线（旧称 N1）"},
            "N1": {"name": "national_lgbm_policy", "features": rb.FEATURE_NAMES + POLICY_NAMES,
                   "params": rb.NATIONAL_PARAMS,
                   "note": "B0+政策/购置税；政策乘数仅 2024-08~11 可用，评估窗无事件，标未验证"},
            "N2": {"name": "national_lgbm_policy_oil",
                   "features": rb.FEATURE_NAMES + OIL_NAMES + POLICY_NAMES,
                   "params": rb.NATIONAL_PARAMS,
                   "note": "N1+油价；油价只用起点及以前已知值，预测期随机游走持平"},
        },
        "origins_detail": rb.origin_detail(origins, months),
        "metrics": {"by_series_horizon": table, "by_series_pooled": pooled,
                    "delta_pp": deltas},
        "verdict": {
            "n1_vs_b0_h1": ("N1 与 B0 在 total h1 差值 %+.2fpp；评估窗无政策事件，"
                            "该差值不构成政策效应证据，N1 标未验证" % (n1_delta or 0.0)),
            "n2_vs_b0_h1": ("N2 %s B0（total h1 WAPE 差值 %+.2fpp），只解释为油价敏感性" %
                            ("优于" if n2_delta is not None and n2_delta < 0 else "不优于",
                             n2_delta or 0.0)),
            "deprecated_n3": "旧 N3（N2+政策）作废：评估窗无事件，与旧 N2 逐格相同，不代表政策效应。",
            "next_stage_condition": ("B0/N1/N2 同窗可比、无未来信息；模型优劣按数字保留。"
                                     "政策层需补 2025 年后可用事件与发布时间后才可评估。"),
        },
        "notes": [
            "B0 为历史销量 LightGBM 基线（旧称 N1）；N1=B0+政策，N2=N1+油价。",
            "N2 的油价口径是发改委全国汽油价格（元/吨），不是省级 92# 元/升月均价；两者不可混用。",
            "油价特征取目标月前一月月末价；预测步内沿用起点已知价，避免未来信息。",
            "政策乘数只覆盖 2024-08~11；评估窗无事件，N1 与 B0 的差异不得解释为政策效果。",
            "12 个起点、单一时间窗；未做显著性检验。",
            "消费方：CHRONOS-016 TASK.md 与政策补数评估；不改生产表与默认模型。",
        ],
    }
    return detail, payload


def render_n2n3_md(payload):
    table = payload["metrics"]["by_series_horizon"]
    delta = payload["metrics"]["delta_pp"]
    lines = [
        "# 全国 B0/N1/N2 同口径滚动回测（CHRONOS-016 T202/T204）", "",
        "- run_id：`%s`" % payload["run_id"],
        "- 生成时间：%s" % payload["generated_at"],
        "- Git commit：`%s`" % payload["git_commit"],
        "- 协议：%d 个滚动起点（%s~%s），h=%s；N0/B0/N1/N2 同起点同目标月。" % (
            payload["protocol"]["origins"], payload["protocol"]["origin_months"][0],
            payload["protocol"]["origin_months"][-1],
            "/".join(str(h) for h in payload["protocol"]["horizons"])),
        "- 编号：B0=历史销量 LightGBM 基线（旧称 N1）；N1=B0+政策（评估窗无事件，未验证）；N2=N1+油价。",
        "- N2 油价：%s" % payload["data"]["oil_definition"],
        "- 政策：%s" % payload["data"]["policy_definition"], "",
        "## h=1 主验收（%d 起点）" % payload["protocol"]["origins"], "",
        "| 序列 | N0 WAPE% | B0 WAPE% | N1 WAPE% | N2 WAPE% | N1−B0(pp) | N2−B0(pp) |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for series in rb.SERIES:
        row = table[series]
        lines.append("| %s | %s | %s | %s | %s | %+.2f | %+.2f |" % (
            series, row["N0"]["1"]["wape_pct"], row["B0"]["1"]["wape_pct"],
            row["N1"]["1"]["wape_pct"], row["N2"]["1"]["wape_pct"],
            delta[series]["N1_minus_B0"]["1"], delta[series]["N2_minus_B0"]["1"]))
    lines += ["", "## 多步（total）", "",
              "| h | N0 WAPE% | B0 WAPE% | N1 WAPE% | N2 WAPE% | N1−B0(pp) | N2−B0(pp) |",
              "|---:|---:|---:|---:|---:|---:|---:|"]
    for h in rb.HORIZONS:
        row = table["total"]
        lines.append("| %d | %s | %s | %s | %s | %+.2f | %+.2f |" % (
            h, row["N0"][str(h)]["wape_pct"], row["B0"][str(h)]["wape_pct"],
            row["N1"][str(h)]["wape_pct"], row["N2"][str(h)]["wape_pct"],
            delta["total"]["N1_minus_B0"][str(h)], delta["total"]["N2_minus_B0"][str(h)]))
    lines += ["", "## 全部视界汇总（12 起点 × h=1/3/6/12 合并）", "",
              "| 序列 | N0 WAPE% | B0 WAPE% | N1 WAPE% | N2 WAPE% | N2 MAE |",
              "|---|---:|---:|---:|---:|---:|"]
    for series in rb.SERIES:
        row = payload["metrics"]["by_series_pooled"][series]
        lines.append("| %s | %s | %s | %s | %s | %s |" % (
            series, row["N0"]["wape_pct"], row["B0"]["wape_pct"],
            row["N1"]["wape_pct"], row["N2"]["wape_pct"], row["N2"]["mae"]))
    lines += ["", "## 结论", "",
              "- %s。" % payload["verdict"]["n1_vs_b0_h1"],
              "- %s。" % payload["verdict"]["n2_vs_b0_h1"],
              "- %s" % payload["verdict"]["deprecated_n3"],
              "- %s" % payload["verdict"]["next_stage_condition"],
              "- 油价口径与政策覆盖限制见上方数据说明；未验证项不当作结论。", ""]
    return "\n".join(lines)


def run_mvp(run_id, generated_at):
    _, wide, months, path = rb.load_province()
    tiers, tier_path = rb.load_tiers()
    quality = pd.read_csv(tier_path, encoding="utf-8-sig") if tier_path.is_file() else None
    qmap = ({str(r["省份"]): r for _, r in quality.iterrows()} if quality is not None else {})
    bt_path = rb.TASK_ROOT / "CHRONOS-017" / "outputs" / "backtest_province_P0_P1_20261211.csv"
    backtest = pd.read_csv(bt_path, encoding="utf-8-sig") if bt_path.is_file() else None
    origin = len(months) - 1
    months_ext = months + [next_ym(months[-1])]
    rows = []
    for province in wide.columns:
        values = [float(v) for v in wide[province].values]
        model, n_rows = rb.fit_lgbm(values, origin, months, rb.PROVINCE_PARAMS)
        used = "P1"
        if n_rows < rb.MIN_TRAIN_ROWS:
            pred = rb.predict_naive(values, origin, 1)[0]
            used = "P0-fallback"
        else:
            pred = rb.predict_lgbm(model, values, origin, 1, months_ext)[0]
        tier = tiers.get(str(province), "受限" if province in rb.RESTRICTED else "可用")
        if tier not in ("可用", "受限"):
            tier = "受限" if province in rb.RESTRICTED else "可用"
        metrics = None
        if backtest is not None:
            sub = backtest[(backtest.entity == province) & (backtest.model == used.split("-")[0])
                           & (backtest.horizon == 1)]
            metrics = rb.metric_block(sub) if len(sub) else None
        rows.append({
            "run_id": run_id, "experiment": "CHRONOS-017-P1", "province": province,
            "forecast_month": "2026-12", "forecast_value": round(float(pred), 0),
            "model": used, "model_version": "P1-lgbm-v1" if used == "P1" else "P0-naive-v1",
            "data_cutoff": months[-1], "train_months": origin + 1, "train_rows": n_rows,
            "coverage_months": int(qmap[province]["月份数"]) if province in qmap else None,
            "cv": float(qmap[province]["变异系数CV"]) if province in qmap else None,
            "monthly_mean": float(qmap[province]["月均销量"]) if province in qmap else None,
            "tier": tier,
            "backtest_wape_pct": metrics["wape_pct"] if metrics else None,
            "backtest_mae": metrics["mae"] if metrics else None,
            "backtest_rmse": metrics["rmse"] if metrics else None,
            "risk": ("受限省：波动高或规模偏小，预测仅参考，建议 P0 或人工校准，不作业务承诺"
                     if tier == "受限" else "可用：数据完整、回测指标见上"),
        })
    out = pd.DataFrame(rows)
    payload = {
        "run_id": run_id, "generated_at": generated_at, "git_commit": rb.git_commit(),
        "task": "CHRONOS-017", "stage": "第二阶段 T201 省级 MVP",
        "protocol": {"forecast_month": "2026-12", "horizon": 1,
                     "data_cutoff": months[-1], "origin": months[origin],
                     "model": "P1 每省独立 LightGBM；训练行数不足降级 P0",
                     "features": rb.FEATURE_NAMES, "params": rb.PROVINCE_PARAMS,
                     "backtest_reference": "backtest_province_P0_P1_20261211.csv（h=1，12 起点）"},
        "data": {"file": "forecast-engine/data/province_monthly_five_class.csv",
                 "sha256": rb.sha256_of(path), "rows": int(len(wide) * len(wide.columns)),
                 "first_month": months[0], "last_month": months[-1],
                 "total_definition": "total = ice + bev + hev + phev_incl_erev"},
        "tier_source": str(tier_path.relative_to(rb.PROJECT_ROOT)) if tier_path.is_file() else "hardcoded",
        "summary": {"provinces": int(len(out)), "p1": int((out.model == "P1").sum()),
                    "fallback": int((out.model != "P1").sum()),
                    "forecast_sum": round(float(out.forecast_value.sum()), 0),
                    "restricted": int((out.tier == "受限").sum())},
        "notes": [
            "预测月 2026-12，起点 2026-11；模型用全量 59 个月训练，能源口径为省级总量（四类合计）。",
            "受限 4 省（上海、宁夏、青海、西藏）单列 tier=受限，只作参考值，不作业务承诺。",
            "回测 WAPE/MAE/RMSE 来自同任务 12 起点 h1 回测，不是本预测月的真实精度。",
            "消费方：CHRONOS-017 TASK.md 与省级 MVP 验收；不改生产路由。",
        ],
    }
    return out, payload


def render_mvp_md(payload, frame):
    s = payload["summary"]
    lines = [
        "# 省级总量 MVP 预测（CHRONOS-017 T201）", "",
        "- run_id：`%s`" % payload["run_id"],
        "- 生成时间：%s；Git commit `%s`" % (payload["generated_at"], payload["git_commit"]),
        "- 数据：%s（sha256 `%s`，截止 %s）" % (
            payload["data"]["file"], payload["data"]["sha256"], payload["data"]["last_month"]),
        "- 预测月：2026-12；模型：P1 每省独立 LightGBM（训练不足降级 P0）；起点 2026-11。",
        "- 汇总：%d 省，P1 %d / 降级 %d，受限 %d；预测合计 %.0f 辆。" % (
            s["provinces"], s["p1"], s["fallback"], s["restricted"], s["forecast_sum"]), "",
        "| 省份 | 预测值 | 模型 | 训练月数 | 回测 WAPE% | 回测 MAE | 回测 RMSE | CV | 判定 | 风险说明 |",
        "|---|---:|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for row in frame.sort_values("forecast_value", ascending=False).itertuples():
        lines.append("| %s | %.0f | %s | %d | %s | %s | %s | %s | %s | %s |" % (
            row.province, row.forecast_value, row.model, row.train_months,
            row.backtest_wape_pct, row.backtest_mae, row.backtest_rmse,
            ("%.3f" % row.cv) if pd.notna(row.cv) else "n/a", row.tier, row.risk))
    lines += ["", "## 说明", ""] + ["- " + n for n in payload["notes"]]
    return "\n".join(lines) + "\n"


def run_c2(run_id, generated_at):
    nat, nat_months, _ = rb.load_national()
    _, wide, months, path = rb.load_province()
    nat_total = nat.set_index("ym")["total"].astype(float)
    origins = rb.choose_origins(len(months), max(rb.HORIZONS), rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)
    nat_origin_values = nat_total.reindex(months).astype(float)
    records = []
    for o in origins:
        lo = max(0, o - 11)
        denom = float(nat_origin_values.iloc[lo:o + 1].sum())
        shares = {p: (float(wide[p].iloc[lo:o + 1].sum()) / denom if denom > 0 else 0.0)
                  for p in wide.columns}
        target_ym = months[o + 1]
        anchor = float(nat_total.loc[target_ym])
        for p in wide.columns:
            pred = shares[p] * anchor
            actual = float(wide[p].iloc[o + 1])
            records.append({
                "run_id": run_id, "scope": "province", "entity": p,
                "tier": "受限" if p in rb.RESTRICTED else "可用", "model": "C2",
                "origin": months[o], "target_ym": target_ym, "horizon": 1,
                "actual": actual, "prediction": pred, "error": pred - actual,
                "abs_error": abs(pred - actual), "sq_error": (pred - actual) ** 2,
                "downgraded": 0,
            })
    detail = pd.DataFrame(records)
    pooled = rb.metric_block(detail)
    per_province = {p: rb.metric_block(detail[detail.entity == p]) for p in wide.columns}
    payload = {
        "run_id": run_id, "generated_at": generated_at, "git_commit": rb.git_commit(),
        "task": "CHRONOS-017", "stage": "第二阶段 T103 C2 近似对照",
        "protocol": {"evaluation": "share_method_oracle_anchor", "horizon": 1,
                     "origins": len(origins), "origin_months": [months[o] for o in origins],
                     "random_split": False,
                     "features": "省份额=近12月省级总量/全国总量均值；锚=目标月全国实际值",
                     "note": "省份额=近12月均值；锚=目标月全国实际值（oracle），不是可部署预测；"
                             "routing-v4 四类全链路未跑，标未验证。"},
        "data": {"file": "forecast-engine/data/province_monthly_five_class.csv",
                 "sha256": rb.sha256_of(path), "data_cutoff": months[-1]},
        "metrics": {"pooled": pooled, "per_province": per_province},
        "verdict": {"c2_vs_p0_p1": "C2 仅 h1、oracle 锚；与 P0/P1 同起点可比但精度上限不可直接当业务精度。",
                    "routing_v4": "未验证：未运行生产 routing-v4 四类全链路回测。"},
        "notes": ["C2 使用目标月全国实际值作锚，属 oracle 上界，不可作为部署精度。",
                  "未改生产路由、未重启服务。"],
    }
    return detail, payload


def render_c2_md(payload):
    pooled = payload["metrics"]["pooled"]
    lines = [
        "# 省级 C2 份额法对照回测（CHRONOS-017 T103 近似）", "",
        "- run_id：`%s`；生成时间：%s" % (payload["run_id"], payload["generated_at"]),
        "- 协议：h=1，%d 个滚动起点（%s~%s）；省份额=近 12 月均值，锚=目标月全国实际值（oracle）。" % (
            payload["protocol"]["origins"], payload["protocol"]["origin_months"][0],
            payload["protocol"]["origin_months"][-1]),
        "- 数据截止：%s" % payload["data"]["data_cutoff"], "",
        "| 口径 | WAPE% | MAE | RMSE | Bias% |", "|---|---:|---:|---:|---:|",
        "| C2 份额法（oracle 锚） | %s | %s | %s | %s |" % (
            pooled["wape_pct"], pooled["mae"], pooled["rmse"], pooled["bias_pct"]), "",
    ]
    ref_path = rb.TASK_ROOT / "CHRONOS-017" / "outputs" / "backtest_province_P0_P1_20261211.json"
    if ref_path.is_file():
        ref = json.loads(ref_path.read_text(encoding="utf-8"))["metrics"]["pooled_by_horizon"]
        lines += ["## 与 P0/P1 同窗 h=1 对比", "",
                  "| 模型 | WAPE% | MAE | RMSE |", "|---|---:|---:|---:|",
                  "| P0 季节朴素 | %s | %s | %s |" % (
                      ref["P0"]["1"]["wape_pct"], ref["P0"]["1"]["mae"], ref["P0"]["1"]["rmse"]),
                  "| P1 LightGBM | %s | %s | %s |" % (
                      ref["P1"]["1"]["wape_pct"], ref["P1"]["1"]["mae"], ref["P1"]["1"]["rmse"]),
                  "| C2 份额法（oracle） | %s | %s | %s |" % (
                      pooled["wape_pct"], pooled["mae"], pooled["rmse"]), ""]
    lines += ["## 结论", "",
        "- %s" % payload["verdict"]["c2_vs_p0_p1"],
        "- %s" % payload["verdict"]["routing_v4"],
        "- 受限 4 省照常计算，不据此宣称可用。", "",
    ]
    return "\n".join(lines)


def run_c1(run_id, generated_at):
    sys.path.insert(0, str(rb.PROJECT_ROOT))
    detail = None
    payload = None
    try:
        from integrations import chronos2_forecast as cf
        from integrations.chronos2_data import read_workbook
        from integrations.forecast_labels import NATIONAL, FOUR_TYPES
        wb = read_workbook()
        result = cf.calculate(wb, {"operation": "backtest", "province": NATIONAL,
                                   "energy": FOUR_TYPES, "horizon": 12}, cf.model())
        records = result["backtest"]["records"]
        _, months, _ = rb.load_national()
        origins = rb.choose_origins(len(months), max(rb.HORIZONS), rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)
        keep_origins = {months[o] for o in origins}
        rows = []
        for r in records:
            if r["origin"] in keep_origins and r["horizon"] in rb.HORIZONS:
                rows.append({
                    "run_id": run_id, "scope": "national", "entity": "total", "tier": "全国",
                    "model": "C1", "origin": r["origin"], "target_ym": r["month"],
                    "horizon": r["horizon"], "actual": r["actual"], "prediction": r["p50"],
                    "error": r["p50"] - r["actual"], "abs_error": abs(r["p50"] - r["actual"]),
                    "sq_error": (r["p50"] - r["actual"]) ** 2, "downgraded": 0,
                    "p10": r["p10"], "p90": r["p90"], "seasonal_naive": r["seasonal_naive"],
                })
        detail = pd.DataFrame(rows)
        c1 = {str(h): rb.metric_block(detail[detail.horizon == h]) for h in rb.HORIZONS}
        naive = {}
        for h in rb.HORIZONS:
            sub = detail[detail.horizon == h]
            naive[str(h)] = round(100 * float(
                (sub["seasonal_naive"] - sub["actual"]).abs().sum() / sub["actual"].sum()), 2)
        payload = {
            "run_id": run_id, "generated_at": generated_at, "git_commit": rb.git_commit(),
            "task": "CHRONOS-016", "stage": "第二阶段 T104 C1 Chronos-2 对照",
            "protocol": {"model": "Chronos-2 生产原样（零样本，不重训）", "horizons": list(rb.HORIZONS),
                         "origins": len(keep_origins), "origin_months": sorted(keep_origins),
                         "same_window": "与 N0/B0/N2 的 12 个起点同窗"},
            "model": {"name": "amazon/chronos-2", "revision": "unknown",
                      "method": "预训练零样本推理，未改参数与权重",
                      "input": "全国四类合计月度序列（179 月），零样本递归 12 步"},
            "metrics": {"c1_by_horizon": c1, "seasonal_naive_wape_pct": naive},
            "verdict": {"c1_available": True,
                        "note": "C1 与 N0/B0/N2 同窗对比见报告；不据此切换生产模型。"},
            "notes": ["工作簿全国四类合计与 retail_monthly.csv 同源同截止月。",
                      "Chronos-2 权重与参数未改；区间覆盖率仅作参考。"],
        }
    except Exception as exc:  # noqa: BLE001
        detail = pd.DataFrame()
        payload = {
            "run_id": run_id, "generated_at": generated_at, "git_commit": rb.git_commit(),
            "task": "CHRONOS-016", "stage": "第二阶段 T104 C1 Chronos-2 对照",
            "status": "unavailable", "error": "%s: %s" % (type(exc).__name__, str(exc)[:500]),
            "verdict": {"c1_available": False, "note": "C1 未验证：模型或依赖不可用，详见 error。"},
            "notes": ["未改 Chronos-2 代码、权重或依赖。"],
        }
    return detail, payload


def render_c1_md(payload):
    lines = ["# 全国 C1 Chronos-2 同窗对照（CHRONOS-016 T104）", "",
             "- run_id：`%s`；生成时间：%s" % (payload["run_id"], payload["generated_at"]),
             "- 模型：%s" % payload["protocol"]["model"]]
    if payload.get("status") == "unavailable":
        lines += ["", "**未验证**：%s" % payload.get("error", ""), ""]
        return "\n".join(lines)
    lines += ["- 同窗起点：%d 个（%s~%s）" % (
        payload["protocol"]["origins"], payload["protocol"]["origin_months"][0],
        payload["protocol"]["origin_months"][-1]), ""]
    ref_path = rb.TASK_ROOT / "CHRONOS-016" / "outputs" / "backtest_national_B0_N1_N2_20261211.json"
    if ref_path.is_file():
        ref = json.loads(ref_path.read_text(encoding="utf-8"))["metrics"]["by_series_horizon"]["total"]
        lines += ["| h | N0 WAPE% | B0 WAPE% | N2 WAPE% | C1 WAPE% | C1−B0(pp) | C1−N2(pp) |",
                  "|---:|---:|---:|---:|---:|---:|---:|"]
        for h in rb.HORIZONS:
            c1 = payload["metrics"]["c1_by_horizon"][str(h)]["wape_pct"]
            n0, n1, n2 = (ref["N0"][str(h)]["wape_pct"], ref["B0"][str(h)]["wape_pct"],
                          ref["N2"][str(h)]["wape_pct"])
            lines.append("| %d | %s | %s | %s | %s | %+.2f | %+.2f |" % (
                h, n0, n1, n2, c1, c1 - n1, c1 - n2))
    else:
        lines += ["| h | C1 WAPE% | 季节朴素 WAPE% |", "|---:|---:|---:|"]
        for h in rb.HORIZONS:
            lines.append("| %d | %s | %s |" % (
                h, payload["metrics"]["c1_by_horizon"][str(h)]["wape_pct"],
                payload["metrics"]["seasonal_naive_wape_pct"][str(h)]))
    lines += ["", "| h | C1 MAE | C1 RMSE | C1 Bias% |", "|---:|---:|---:|---:|"]
    for h in rb.HORIZONS:
        m = payload["metrics"]["c1_by_horizon"][str(h)]
        lines.append("| %d | %s | %s | %s |" % (h, m["mae"], m["rmse"], m["bias_pct"]))
    lines += ["", "- %s" % payload["verdict"]["note"], ""]
    return "\n".join(lines)


def run_aggregate(run_id, generated_at):
    nat, months_n, _ = rb.load_national()
    _, wide, months_p, _ = rb.load_province()
    mvp_path = rb.TASK_ROOT / "CHRONOS-017" / "outputs" / "province_mvp_20261211.csv"
    mvp = pd.read_csv(mvp_path, encoding="utf-8-sig")
    nat_total = nat.set_index("ym")["total"].astype(float)

    # 口径与覆盖：省级加总 vs 全国实际
    overlap = [m for m in months_p if m in nat_total.index]
    prov_sum = wide.sum(axis=1).reindex(overlap).astype(float)
    diff = (prov_sum - nat_total.reindex(overlap)).abs()
    coverage = {"overlap_months": len(overlap), "max_abs_diff": float(diff.max()),
                "months_with_diff_gt_0": int((diff > 0).sum()),
                "last_month_diff": float(abs(prov_sum.iloc[-1] - nat_total.loc[overlap[-1]]))}

    # 2026-12 全国 N0/B0/N2 预测（全量训练，h=1）
    origin = len(months_n) - 1
    months_ext = months_n + [next_ym(months_n[-1])]
    nat_values = {c: [float(v) for v in nat[c]] for c in rb.SERIES}
    oil, _, _ = load_oil_monthly(months_n)
    policy, _, _, _ = load_policy_monthly(months_n)
    nat_pred = {}
    for model_name in ("N0", "B0", "N2"):
        if model_name == "N0":
            nat_pred[model_name] = float(rb.predict_naive(nat_values["total"], origin, 1)[0])
        elif model_name == "B0":
            model, _ = rb.fit_lgbm(nat_values["total"], origin, months_n, rb.NATIONAL_PARAMS)
            nat_pred[model_name] = float(rb.predict_lgbm(model, nat_values["total"], origin, 1,
                                                         months_ext)[0])
        else:
            model, _ = fit_ext(nat_values["total"], origin, months_n, rb.NATIONAL_PARAMS,
                               oil, policy["all"], True)
            nat_pred[model_name] = float(predict_ext(model, nat_values["total"], origin, 1,
                                                     months_ext, oil, policy["all"], True)[0])
    prov_sum_pred = float(mvp["forecast_value"].sum())
    gap = prov_sum_pred - nat_pred["N2"]

    # h1 回测：省级 P1 加总 vs 全国 B0 同窗
    nat_detail_path = rb.TASK_ROOT / "CHRONOS-016" / "outputs" / "backtest_national_B0_N1_N2_20261211.csv"
    prov_detail_path = rb.TASK_ROOT / "CHRONOS-017" / "outputs" / "backtest_province_P0_P1_20261211.csv"
    backtest_rows = []
    if nat_detail_path.is_file() and prov_detail_path.is_file():
        nd = pd.read_csv(nat_detail_path, encoding="utf-8-sig")
        pd_ = pd.read_csv(prov_detail_path, encoding="utf-8-sig")
        nd = nd[(nd.entity == "total") & (nd.horizon == 1)]
        p1 = pd_[(pd_.model == "P1") & (pd_.horizon == 1)]
        for origin_ym, group in p1.groupby("origin"):
            nat_row = nd[(nd.origin == origin_ym) & (nd.model == "B0")]
            if nat_row.empty:
                continue
            actual_prov = float(group["actual"].sum())
            pred_prov = float(group["prediction"].sum())
            actual_nat = float(nat_row["actual"].iloc[0])
            pred_nat = float(nat_row["prediction"].iloc[0])
            backtest_rows.append({
                "origin": origin_ym, "target_ym": group["target_ym"].iloc[0],
                "province_pred_sum": round(pred_prov, 0),
                "national_b0_pred": round(pred_nat, 0),
                "province_actual_sum": round(actual_prov, 0),
                "national_actual": round(actual_nat, 0),
                "gap_pred": round(pred_prov - pred_nat, 0),
                "gap_actual": round(actual_prov - actual_nat, 0),
            })
    backtest = pd.DataFrame(backtest_rows)
    payload = {
        "run_id": run_id, "generated_at": generated_at, "git_commit": rb.git_commit(),
        "task": "CHRONOS-016/017", "stage": "第五阶段 T402 汇总差异",
        "forecast_month": "2026-12",
        "national_forecast": {k: round(v, 0) for k, v in nat_pred.items()},
        "province_sum_forecast": round(prov_sum_pred, 0),
        "gap": {"value": round(gap, 0),
                "pct_of_national_n2": round(100 * gap / nat_pred["N2"], 2) if nat_pred["N2"] else None,
                "n2_minus_b0": round(nat_pred["N2"] - nat_pred["B0"], 0),
                "province_models_minus_national_b0": round(prov_sum_pred - nat_pred["B0"], 0)},
        "decomposition": {
            "coverage_gap": 0.0,
            "caliber_gap": 0.0,
            "model_error_gap": round(gap, 0),
            "explanation": ("31/31 省全覆盖；省级四类合计与全国实际在 %d 个重叠月最大差 %.1f，"
                            "口径差计 0；剩余差异全部归为模型误差（省级 P1 加总 − 全国 N2）。"
                            % (coverage["overlap_months"], coverage["max_abs_diff"])),
        },
        "coverage_check": coverage,
        "backtest_h1": (json.loads(backtest.to_json(orient="records")) if len(backtest) else []),
        "notes": ["2026-12 全国 N2 为全量训练后 h=1 预测；省级为 P1 全量训练后 2026-12 预测。",
                  "国家级编号：B0=历史销量 LightGBM；N1=B0+政策（评估窗无事件，未验证）；N2=N1+油价。",
                  "省级加总与全国预测的差异只作诊断，不改变任何生产输出。",
                  "N2−B0 代表政策+油价特征的边际影响；不是因果估计。"],
    }
    return backtest, payload


def render_aggregate_md(payload):
    g = payload["gap"]
    c = payload["coverage_check"]
    lines = ["# 全国 vs 省级汇总差异（CHRONOS-016/017 T402）", "",
             "- run_id：`%s`；生成时间：%s" % (payload["run_id"], payload["generated_at"]),
             "- 预测月：2026-12（全国 N2 与省级 P1 均全量训练后 h=1）", "",
             "| 口径 | 预测值 |", "|---|---:|",
             "| 全国 N0 季节朴素 | %.0f |" % payload["national_forecast"]["N0"],
             "| 全国 B0 LightGBM | %.0f |" % payload["national_forecast"]["B0"],
             "| 全国 N2（B0+政策+油价） | %.0f |" % payload["national_forecast"]["N2"],
             "| 31 省 P1 加总 | %.0f |" % payload["province_sum_forecast"],
             "| 差额（省加总−全国N2） | %.0f（%.2f%%） |" % (g["value"], g["pct_of_national_n2"]), "",
             "## 来源拆分", "",
             "| 来源 | 差异 | 说明 |", "|---|---:|---|",
             "| 覆盖 | 0 | 31/31 省全覆盖 |",
             "| 口径 | 0 | 重叠 %d 月省级加总与全国实际最大差 %.1f |" % (
                 c["overlap_months"], c["max_abs_diff"]),
             "| 模型误差 | %.0f | 省级 P1 加总 − 全国 N2 |" % payload["decomposition"]["model_error_gap"], "",
             "- 全国 N2−B0 边际影响（政策+油价）：%.0f 辆。" % g["n2_minus_b0"],
             "- 省级模型相对全国 B0：%.0f 辆。" % g["province_models_minus_national_b0"], "",
             "## h1 回测（同窗 12 起点）", "",
             "| 起点 | 目标月 | 省加总预测 | 全国B0预测 | 省加总实际 | 全国实际 | 预测差 | 实际差 |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for row in payload["backtest_h1"]:
        lines.append("| %s | %s | %.0f | %.0f | %.0f | %.0f | %.0f | %.0f |" % (
            row["origin"], row["target_ym"], row["province_pred_sum"], row["national_b0_pred"],
            row["province_actual_sum"], row["national_actual"], row["gap_pred"], row["gap_actual"]))
    lines += ["", "## 说明", ""] + ["- " + n for n in payload["notes"]]
    return "\n".join(lines) + "\n"


def write_and_report(task, stem, detail, payload, renderer, log_lines):
    csv_path, json_path, md_path, log_path = rb.write_outputs(task, stem, detail, payload, log_lines)
    md_path.write_text(renderer(payload), encoding="utf-8")
    print("%s done: %s" % (stem, csv_path))
    return csv_path, json_path, md_path


def main(argv=None):
    parser = argparse.ArgumentParser(description="B0/N1/N2、省级 MVP、C1/C2、汇总差异")
    parser.add_argument("--task", default="all",
                        choices=["all", "n2n3", "mvp", "c1", "c2", "aggregate"])
    args = parser.parse_args(argv)
    run_id = "bt-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    if args.task in ("all", "n2n3"):
        detail, payload = run_n2n3(run_id, generated_at)
        write_and_report("CHRONOS-016", "backtest_national_B0_N1_N2", detail, payload,
                         render_n2n3_md, ["%s n2n3 run_id=%s" % (generated_at, run_id)])
    if args.task in ("all", "mvp"):
        frame, payload = run_mvp(run_id, generated_at)
        csv_path, json_path, md_path, log_path = rb.write_outputs(
            "CHRONOS-017", "province_mvp", frame, payload, ["%s mvp run_id=%s" % (generated_at, run_id)])
        md_path.write_text(render_mvp_md(payload, frame), encoding="utf-8")
        print("mvp done: %s" % csv_path)
    if args.task in ("all", "c2"):
        detail, payload = run_c2(run_id, generated_at)
        write_and_report("CHRONOS-017", "backtest_province_C2", detail, payload,
                         render_c2_md, ["%s c2 run_id=%s" % (generated_at, run_id)])
    if args.task in ("all", "c1"):
        detail, payload = run_c1(run_id, generated_at)
        csv_path, json_path, md_path, log_path = rb.write_outputs(
            "CHRONOS-016", "backtest_national_C1", detail, payload,
            ["%s c1 run_id=%s" % (generated_at, run_id)])
        md_path.write_text(render_c1_md(payload), encoding="utf-8")
        print("c1 done: %s" % csv_path)
    if args.task in ("all", "aggregate"):
        detail, payload = run_aggregate(run_id, generated_at)
        csv_path, json_path, md_path, log_path = rb.write_outputs(
            "CHRONOS-016", "aggregate_national_vs_province", detail, payload,
            ["%s aggregate run_id=%s" % (generated_at, run_id)])
        md_path.write_text(render_aggregate_md(payload), encoding="utf-8")
        print("aggregate done: %s" % csv_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
