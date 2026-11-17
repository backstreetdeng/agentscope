# -*- coding: utf-8 -*-
"""W2+W5：滚动起点回测。
协议：最近12个origin，horizon=1..6月，逐月评估。
模型：M1(季节naive) / M2(LightGBM分位数) / M3(Chronos基础模型,零样本)
      / ENS(M2+M3等权集成, 对账后)。
指标：MAPE + P10-P90区间覆盖率。
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from features.build_features import COLS  # noqa: E402
from ingest.ingest import SOURCE, data_version, load_wide  # noqa: E402
from models.m1_baseline import m1_forecast  # noqa: E402
from models.m2_lgbm_quantile import M2Quantile  # noqa: E402
from reconcile.reconcile import reconcile  # noqa: E402

H = 6
N_ORIGINS = 12


def try_load_m3():
    try:
        from models.m3_chronos import M3Chronos
        return M3Chronos()
    except Exception as e:  # noqa: BLE001
        print("[M3跳过] %s" % e)
        return None


def m3_forecast_frame(m3, train, horizon):
    recs = {}
    for c in COLS:
        pred = m3.predict(train[c].values, H)
        for q in (0.1, 0.5, 0.9):
            recs[(c, q)] = pred[q]
    fc = pd.DataFrame(recs, index=horizon)
    fc.columns = pd.MultiIndex.from_tuples(fc.columns)
    return fc


def evaluate(verbose=True, include_m3=True, horizon=H, origins=N_ORIGINS, records=None):
    df = load_wide()
    n = len(df)
    start = max(24, n - origins - horizon + 1)
    idx = [i for i in range(start, n - horizon + 1)]
    if not idx:
        raise ValueError("历史长度 %d 不足以执行 %d 个起点、%d 个月回测" % (n, origins, horizon))
    models = ["m1", "m2", "m3", "ens"]
    m3 = try_load_m3() if include_m3 else None
    if m3 is None:
        models = ["m1", "m2"]
    err = {(m, c): [] for m in models for c in COLS}
    cover = {(m, c): [] for m in models if m != "m1" for c in COLS}
    abs_err = {(m, c): 0.0 for m in models for c in COLS}
    abs_actual = {(m, c): 0.0 for m in models for c in COLS}

    def _accumulate(model, c, pred_values, actual_values, p10=None, p90=None, origin=None):
        e = np.abs(pred_values - actual_values)
        err[(model, c)].extend(list(e / actual_values))
        abs_err[(model, c)] += float(e.sum())
        abs_actual[(model, c)] += float(actual_values.sum())
        if records is not None:
            for j, value in enumerate(actual_values):
                row = {"model": model, "powertrain": c, "origin": origin,
                       "month": targets[j], "horizon": j + 1,
                       "actual": float(value), "p50": float(pred_values[j])}
                if p10 is not None:
                    row["p10"], row["p90"] = float(p10[j]), float(p90[j])
                records.append(row)

    for i in idx:
        train, targets = df.iloc[:i], list(df.index[i:i + horizon])
        origin = df.index[i - 1]
        actual = df.loc[targets]
        for c in COLS:
            _accumulate("m1", c, m1_forecast(train, targets, c), actual[c].values,
                        origin=origin)
        fc2 = M2Quantile().fit(train).predict(train, targets)
        fc2, _ = reconcile(fc2)
        for c in COLS:
            _accumulate("m2", c, fc2[(c, 0.5)].values, actual[c].values,
                        fc2[(c, 0.1)].values, fc2[(c, 0.9)].values, origin)
            cover[("m2", c)] += list(
                (actual[c].values >= fc2[(c, 0.1)].values)
                & (actual[c].values <= fc2[(c, 0.9)].values))
        if m3 is not None:
            fc3 = m3_forecast_frame(m3, train, horizon)
            fc3, _ = reconcile(fc3)
            fce = (fc2 + fc3) / 2.0
            fce, _ = reconcile(fce)
            for c in COLS:
                _accumulate("m3", c, fc3[(c, 0.5)].values, actual[c].values,
                            fc3[(c, 0.1)].values, fc3[(c, 0.9)].values, origin)
                cover[("m3", c)] += list(
                    (actual[c].values >= fc3[(c, 0.1)].values)
                    & (actual[c].values <= fc3[(c, 0.9)].values))
                _accumulate("ens", c, fce[(c, 0.5)].values, actual[c].values,
                            fce[(c, 0.1)].values, fce[(c, 0.9)].values, origin)
                cover[("ens", c)] += list(
                    (actual[c].values >= fce[(c, 0.1)].values)
                    & (actual[c].values <= fce[(c, 0.9)].values))

    # WAPE 用误差绝对值与真实值绝对值之和计算；真实值合计为 0 时记为不可计算。
    wape = {(m, c): round(100.0 * abs_err[(m, c)] / abs_actual[(m, c)], 2)
            if abs_actual[(m, c)] > 0 else None
            for m in models for c in COLS}

    if verbose:
        name = {"m1": "M1季节naive", "m2": "M2 LightGBM", "m3": "M3 Chronos",
                "ens": "M2+M3集成"}
        print("=" * 82)
        print("滚动起点回测：origins=%d, horizon=%d月, 逐月评估" % (len(idx), horizon))
        if m3 is not None:
            print("M3模型: %s" % m3.model_name)
        print("=" * 82)
        head = "%-10s" % "序列" + "".join("%16s" % name[m] for m in models)
        print(head)
        for c in COLS:
            line = "%-10s" % c
            for m in models:
                line += "%15.2f%%" % (100 * np.mean(err[(m, c)]))
            print(line)
        print("-" * 82)
        line = "%-10s" % "区间覆盖"
        for m in models:
            if m != "m1":
                line += "%15.1f%%" % (100 * np.mean(cover[(m, "total")]))
        print(line + "   (total序列, 目标80%±10)")
        print("总量 WAPE: " + "，".join(
            "%s %s" % (name[m], "n/a" if wape[(m, "total")] is None else "%.2f%%" % wape[(m, "total")])
            for m in models))
        best = min(models, key=lambda m: np.mean(err[(m, "total")]))
        print("总量最优(MAPE): %s (%.2f%%)" % (
            name[best], 100 * np.mean(err[(best, "total")])))
        print("注: 数据来源 %s；结果供方法核验，不代表业务验收。" % SOURCE)
    return err, cover, wape


def summarize(err, cover, wape=None):
    """把回测误差压缩成页面可直接渲染的 JSON 结构。"""
    models = [m for m in ("m1", "m2", "m3", "ens") if any(k[0] == m for k in err)]
    series = list(COLS)
    origins = len(err[(models[0], series[0])]) // H
    version = data_version()
    wape = wape or {}
    return dict(
        evaluation="rolling_origin_backtest", horizon=H, origins=origins,
        series=series, models=models,
        source=version["source"], data_cutoff=version["data_cutoff"],
        source_sha256=version["source_sha256"],
        mape_pct={m: {c: round(100 * float(np.mean(err[(m, c)])), 2)
                      for c in series} for m in models},
        wape_pct={m: {c: wape.get((m, c)) for c in series} for m in models},
        coverage_pct={m: {c: round(100 * float(np.mean(cover[(m, c)])), 1)
                          for c in series if (m, c) in cover} for m in models},
        note=("WAPE 为误差绝对值合计/真实值绝对值合计，零真实值不参与分母；"
              "MAPE 为逐点相对误差均值；M1 季节基线不含预测区间，不参与覆盖率比较。"))


if __name__ == "__main__":
    evaluate()
