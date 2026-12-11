# -*- coding: utf-8 -*-
"""CHRONOS-016/017 12/26—28：模型筛选、DM 检验与 bootstrap 区间。

运行（forecast-engine 目录）：
  .../Scripts/python.exe -B experiments/2026-12-national-multifactor/backtests/stage2e_selection_significance.py

边界：只读既有回测明细与指标；不改生产代码、模型参数与服务接口。
DM：损失差 d=绝对误差(模型1)-绝对误差(模型2)，对 h 做 Newey-West + HLN 小样本修正；
     全国以起点为单位（n=12），省级以起点×省聚合后的 12 个起点为单位。
bootstrap：按单元重采样（全国重采样起点，省级重采样省份），2000 次，5%~95% 分位。
"""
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
import stage2c_groups_coord_sensitivity as sc  # noqa: E402

OUT16 = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
OUT17 = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
RNG_SEED = 42
N_BOOT = 2000


def load_csv(name):
    path = OUT16 / name if (OUT16 / name).is_file() else OUT17 / name
    return pd.read_csv(path, encoding="utf-8-sig")


def load_json(name):
    path = OUT16 / name if (OUT16 / name).is_file() else OUT17 / name
    return json.loads(path.read_text(encoding="utf-8"))


def national_errors():
    frames = []
    for name, models in (("backtest_national_N0_B0_20261211.csv", {"N0", "B0"}),
                         ("backtest_national_B0_N1_N2_20261211.csv", {"N2"}),
                         ("backtest_national_C1_20261211.csv", {"C1"})):
        frame = load_csv(name)
        frame = frame[(frame.entity == "total") & (frame.model.isin(models))]
        frames.append(frame[["model", "origin", "horizon", "actual", "abs_error"]])
    return pd.concat(frames, ignore_index=True)


def province_errors():
    frames = []
    p0p1 = load_csv("backtest_province_P0_P1_20261211.csv")
    p0p1 = p0p1[p0p1.model.isin({"P0", "P1"})]
    frames.append(p0p1[["model", "entity", "origin", "horizon", "actual", "abs_error"]])
    coord = load_csv("coordination_national_province_20261211.csv")
    coord = coord.assign(model=coord["model"].map({"A_share": "A", "B_share_bias": "B"}))
    frames.append(coord[["model", "entity", "origin", "horizon", "actual", "abs_error"]])
    chronos = load_csv("backtest_province_chronos2_20261211.csv")
    frames.append(chronos[["model", "entity", "origin", "horizon", "actual", "abs_error"]])
    return pd.concat(frames, ignore_index=True)


def wape(frame):
    denom = frame["actual"].abs().sum()
    return 100.0 * frame["abs_error"].sum() / denom if denom > 0 else float("nan")


def dm_test(loss1, loss2, horizon):
    d = np.asarray(loss1) - np.asarray(loss2)
    n = len(d)
    if n < 4:
        return None, None
    mean = float(d.mean())
    gamma0 = float(np.var(d, ddof=0))
    var = gamma0
    max_lag = min(horizon - 1, max(0, n // 4))
    for lag in range(1, max_lag + 1):
        if lag >= n:
            break
        cov = float(np.mean((d[lag:] - mean) * (d[:-lag] - mean)))
        var += 2.0 * (1.0 - lag / horizon) * cov
    if var <= 0:
        var = gamma0
    if var <= 0:
        return None, None
    stat = mean / math.sqrt(var / n)
    hln = stat * math.sqrt((n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n)
    try:
        from scipy import stats
        p_value = float(2 * (1 - stats.t.cdf(abs(hln), df=n - 1)))
    except Exception:  # noqa: BLE001
        p_value = math.erfc(abs(hln) / math.sqrt(2))
    return round(float(hln), 3), round(p_value, 4)


def bootstrap_diff(df1, df2, unit, horizon, n_boot=N_BOOT):
    a = df1[df1.horizon == horizon].groupby(unit).agg(
        actual=("actual", "sum"), err=("abs_error", "sum"))
    b = df2[df2.horizon == horizon].groupby(unit).agg(
        actual=("actual", "sum"), err=("abs_error", "sum"))
    joined = a.join(b, lsuffix="_1", rsuffix="_2", how="inner")
    if joined.empty:
        return None, None, 0
    rng = np.random.default_rng(RNG_SEED)
    n = len(joined)
    diffs = []
    for _ in range(n_boot):
        idx = rng.integers(0, n, n)
        sample = joined.iloc[idx]
        denom = sample["actual_1"].sum()
        if denom <= 0:
            continue
        w1 = 100.0 * sample["err_1"].sum() / denom
        w2 = 100.0 * sample["err_2"].sum() / denom
        diffs.append(w1 - w2)
    if not diffs:
        return None, None, n
    return (round(float(np.percentile(diffs, 5)), 2),
            round(float(np.percentile(diffs, 95)), 2), n)


def selection_table():
    rows, notes = [], []
    n0b0 = load_json("backtest_national_N0_B0_20261211.json")["metrics"]["by_series_horizon"]["total"]
    n2 = load_json("backtest_national_B0_N1_N2_20261211.json")["metrics"]["by_series_horizon"]["total"]
    c1 = load_json("backtest_national_C1_20261211.json")["metrics"]["c1_by_horizon"]
    p0p1 = load_json("backtest_province_P0_P1_20261211.json")["metrics"]["pooled_by_horizon"]
    coord = load_json("coordination_national_province_20261211.json")["metrics"]["coordination"]
    chronos = load_json("backtest_province_chronos2_20261211.json")["pooled_by_horizon"]
    national = {"N0": n0b0["N0"], "B0": n0b0["B0"], "N1": n2["N1"], "N2": n2["N2"]}
    for model, block in national.items():
        for h in rb.HORIZONS:
            m = block[str(h)]
            rows.append({"scope": "national", "model": model, "horizon": h,
                         "wape_pct": m["wape_pct"], "mae": m["mae"], "bias_pct": m["bias_pct"]})
    for h in rb.HORIZONS:
        m = c1[str(h)]
        rows.append({"scope": "national", "model": "C1", "horizon": h,
                     "wape_pct": m["wape_pct"], "mae": m["mae"], "bias_pct": m["bias_pct"]})
    for model in ("P0", "P1"):
        for h in rb.HORIZONS:
            m = p0p1[model][str(h)]
            rows.append({"scope": "province", "model": model, "horizon": h,
                         "wape_pct": m["wape_pct"], "mae": m["mae"], "bias_pct": m["bias_pct"]})
    for model, label in (("A_share", "A"), ("B_share_bias", "B")):
        for h in rb.HORIZONS:
            m = coord[model][str(h)]
            rows.append({"scope": "province", "model": label, "horizon": h,
                         "wape_pct": m["wape_pct"], "mae": m["mae"], "bias_pct": m["bias_pct"]})
    for h in rb.HORIZONS:
        m = chronos[str(h)]
        rows.append({"scope": "province", "model": "CHRONOS2", "horizon": h,
                     "wape_pct": m["wape_pct"], "mae": m["mae"], "bias_pct": m["bias_pct"]})
    return pd.DataFrame(rows), notes


def run(run_id, generated_at):
    nat = national_errors()
    prov = province_errors()

    tests = []
    pairs_nat = (("B0", "N0"), ("B0", "N2"), ("B0", "C1"), ("N0", "C1"))
    for m1, m2 in pairs_nat:
        for h in rb.HORIZONS:
            d1 = nat[(nat.model == m1) & (nat.horizon == h)].set_index("origin").sort_index()
            d2 = nat[(nat.model == m2) & (nat.horizon == h)].set_index("origin").sort_index()
            joined = d1.join(d2, lsuffix="_1", rsuffix="_2", how="inner")
            if joined.empty:
                continue
            diff = round(wape(d1.reset_index()) - wape(d2.reset_index()), 2)
            stat, p_value = dm_test(joined["abs_error_1"], joined["abs_error_2"], h)
            lo, hi, units = bootstrap_diff(
                d1.reset_index(), d2.reset_index(), "origin", h)
            tests.append({"scope": "national", "group": "", "model_1": m1, "model_2": m2,
                          "horizon": h, "wape_diff_pp": diff, "dm_stat": stat, "dm_p": p_value,
                          "boot_ci_lo_pp": lo, "boot_ci_hi_pp": hi, "units": units})

    pairs_prov = (("P1", "P0"), ("A", "P1"), ("A", "P0"), ("B", "A"),
                  ("CHRONOS2", "P1"), ("CHRONOS2", "A"))
    for m1, m2 in pairs_prov:
        for h in rb.HORIZONS:
            d1 = prov[(prov.model == m1) & (prov.horizon == h)]
            d2 = prov[(prov.model == m2) & (prov.horizon == h)]
            if d1.empty or d2.empty:
                continue
            diff = round(wape(d1) - wape(d2), 2)
            per_origin_1 = d1.groupby("origin").agg(actual=("actual", "sum"),
                                                   err=("abs_error", "sum")).sort_index()
            per_origin_2 = d2.groupby("origin").agg(actual=("actual", "sum"),
                                                   err=("abs_error", "sum")).sort_index()
            joined = per_origin_1.join(per_origin_2, lsuffix="_1", rsuffix="_2", how="inner")
            stat, p_value = dm_test(joined["err_1"], joined["err_2"], h)
            lo, hi, units = bootstrap_diff(d1, d2, "entity", h)
            tests.append({"scope": "province", "group": "", "model_1": m1, "model_2": m2,
                          "horizon": h, "wape_diff_pp": diff, "dm_stat": stat, "dm_p": p_value,
                          "boot_ci_lo_pp": lo, "boot_ci_hi_pp": hi, "units": units})

    # 分区域/分规模：A vs P1（h1）
    quality, _ = sc.load_quality()
    size_map = sc.assign_size({str(r["省份"]): float(r["月均销量"])
                               for _, r in quality.iterrows()})
    meta = {str(r["省份"]): {"region": sc.REGION.get(str(r["省份"]), "未分组"),
                             "size": size_map.get(str(r["省份"]), "未分组")}
            for _, r in quality.iterrows()}
    h1 = prov[prov.horizon == 1]
    for key in ("region", "size"):
        names = sorted({meta[p][key] for p in meta if p in set(h1.entity)})
        for name in names:
            provinces = [p for p in meta if meta[p][key] == name and p in set(h1.entity)]
            d1 = h1[(h1.model == "A") & (h1.entity.isin(provinces))]
            d2 = h1[(h1.model == "P1") & (h1.entity.isin(provinces))]
            if d1.empty or d2.empty:
                continue
            diff = round(wape(d1) - wape(d2), 2)
            lo, hi, units = bootstrap_diff(d1, d2, "entity", 1)
            tests.append({"scope": "group", "group": "%s:%s" % (key, name),
                          "model_1": "A", "model_2": "P1", "horizon": 1,
                          "wape_diff_pp": diff, "dm_stat": None, "dm_p": None,
                          "boot_ci_lo_pp": lo, "boot_ci_hi_pp": hi, "units": units})

    table, _ = selection_table()
    tests_frame = pd.DataFrame(tests)
    # 省级 h1 起点敏感性（只改变评估起点集合，不重新训练）
    origin_list = sorted(h1.origin.unique())
    subset_defs = {"base12": origin_list,
                   "drop_first3": origin_list[3:],
                   "drop_last3": origin_list[:-3],
                   "drop_both3": origin_list[3:-3]}
    origin_sensitivity = {}
    for model in ("P0", "P1", "A", "CHRONOS2"):
        origin_sensitivity[model] = {}
        for name, keep in subset_defs.items():
            block = h1[(h1.model == model) & (h1.origin.isin(keep))]
            origin_sensitivity[model][name] = {
                "n_origins": len(keep), "wape_pct": round(wape(block), 2)}
    payload = {
        "run_id": run_id, "generated_at": generated_at, "git_commit": rb.git_commit(),
        "task": "CHRONOS-016/017", "stage": "第五阶段 T401 模型筛选与显著性",
        "protocol": {
            "selection_metric": "WAPE（主），同时看 MAE/Bias%",
            "dm": "损失差=绝对误差(模型1)-绝对误差(模型2)；Newey-West + HLN 小样本修正；max_lag=min(h-1,3)",
            "dm_unit_national": "12 个起点（total 序列）",
            "dm_unit_province": "每个起点把 31 省绝对误差加总后再做 12 点 DM",
            "bootstrap": "按单元重采样：全国=起点、省级=省份；2000 次，5%~95%",
            "small_sample_warning": "n=12 检验功效低，不显著不等于无差异",
            "origin_sensitivity": "省级 h1 只改变评估起点集合（不重新训练），检验是否单点偶然",
            "no_target_actual": "所有比较只用同窗回测，不使用 2026-12 实际值",
        },
        "selection": json.loads(table.to_json(orient="records")),
        "tests": tests,
        "origin_sensitivity": origin_sensitivity,
        "notes": [
            "C1 是 Chronos-2 生产封装对照，不是新候选；省层 CHRONOS2 训练历史 179 月，P1 为 59 月。",
            "A/B 为协调校准；A 的省加总恒等于全国 B0 属构造结果，不构成精度验证。",
            "未做多重比较校正；结论按方向与区间使用，不把 p=0.05 当硬门槛。",
            "消费方：CHRONOS-016/017 TASK.md、交付包；不改生产链路。",
        ],
    }
    return table, tests_frame, payload


def main():
    run_id = "bt-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    table, tests, payload = run(run_id, generated_at)
    combined = tests.copy()
    csv_path, json_path, md_path, log_path = rb.write_outputs(
        "CHRONOS-016", "model_selection_significance", combined, payload,
        ["%s selection/significance run_id=%s" % (generated_at, run_id)])
    print("significance done: %s" % csv_path)
    print(tests.to_string(index=False))
    print("\nselection:")
    print(table.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
