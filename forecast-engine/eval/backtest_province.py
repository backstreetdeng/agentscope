# -*- coding: utf-8 -*-
"""分省份额法回测：最近6个月，h=1。
对比：份额法(省份额x全国实际) vs 省级季节naive。按省规模分层报告MAPE。
数据来源由 ingest.ingest_province 的活动 source 决定（真实优先，回退模拟占位）。
"""
import math
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from integrations import forecast_labels  # noqa: E402
from ingest.ingest import load_wide  # noqa: E402
from ingest.ingest_province import SOURCE as PROVINCE_SOURCE  # noqa: E402
from ingest.ingest_province import load_province_wide  # noqa: E402
from province.share_method import estimate_shares, share_history  # noqa: E402

TIERS = ["大省(>=5%)", "中部(2-5%)", "小省(<2%)"]


def tier(share):
    if share >= 0.05:
        return "大省(>=5%)"
    if share >= 0.02:
        return "中部(2-5%)"
    return "小省(<2%)"


def data_status():
    return forecast_labels.data_status(PROVINCE_SOURCE)


def _mean_pct(values):
    series = pd.Series(values, dtype="float64").dropna()
    return round(100 * float(series.mean()), 2) if len(series) else None


def _num(value):
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    return round(float(value), 2)


def _agg(values):
    series = pd.Series(values).dropna()
    return round(float(series.mean()), 2) if len(series) else None


def _wape(error_sum, actual_sum):
    return round(100.0 * error_sum / actual_sum, 2) if actual_sum > 0 else None


def evaluate(verbose=True):
    nat = load_wide()
    prov = load_province_wide("total")
    if prov.empty:
        raise ValueError("分省数据尚未入库，无法回测。")
    sh = share_history(prov, nat["total"])
    eval_months = list(sh.index[-6:])

    err_share = {p: [] for p in prov.columns}
    err_naive = {p: [] for p in prov.columns}
    abs_err_share = {p: 0.0 for p in prov.columns}
    abs_err_naive = {p: 0.0 for p in prov.columns}
    abs_actual = {p: 0.0 for p in prov.columns}
    for ym in eval_months:
        actual = prov.loc[ym]
        shares = estimate_shares(sh, ym)
        pred = shares * nat.loc[ym, "total"]
        hist = prov[prov.index < ym]
        naive = hist.iloc[-12] if len(hist) >= 12 else hist.iloc[-1]
        for p in prov.columns:
            if actual[p] <= 0:
                continue
            err_share[p].append(abs(pred[p] - actual[p]) / actual[p])
            err_naive[p].append(abs(naive[p] - actual[p]) / actual[p])
            abs_err_share[p] += abs(pred[p] - actual[p])
            abs_err_naive[p] += abs(naive[p] - actual[p])
            abs_actual[p] += actual[p]

    shares_mean = sh.tail(12).mean()
    rows = []
    for p in prov.columns:
        rows.append({"province": p, "tier": tier(float(shares_mean[p])),
                     "share_mape": _mean_pct(err_share[p]),
                     "naive_mape": _mean_pct(err_naive[p]),
                     "share_wape": _wape(abs_err_share[p], abs_actual[p]),
                     "naive_wape": _wape(abs_err_naive[p], abs_actual[p])})
    rdf = pd.DataFrame(rows)

    if verbose:
        print("=" * 66)
        print("分省份额法回测：最近%d月, h=1, %d省 (source=%s)" % (
            len(eval_months), len(prov.columns), PROVINCE_SOURCE))
        print("=" * 66)
        print("%-12s %6s %14s %16s" % ("层级", "省数", "份额法MAPE", "省级naiveMAPE"))
        for t in TIERS:
            g = rdf[rdf.tier == t]
            if len(g):
                print("%-12s %6d %13.2f%% %15.2f%%" % (
                    t, len(g), g.share_mape.mean(), g.naive_mape.mean()))
        print("-" * 66)
        print("全省平均: 份额法 %.2f%% vs 省级naive %.2f%%" % (
            rdf.share_mape.mean(), rdf.naive_mape.mean()))
        print("全省 WAPE: 份额法 %.2f%% vs 省级naive %.2f%%" % (
            rdf.share_wape.mean(), rdf.naive_wape.mean()))
        print("注: 数据来源 %s；误差只反映最近 %d 个月样本。" % (PROVINCE_SOURCE, len(eval_months)))
    return rdf


def summarize(rdf, origins=6):
    tiers = []
    for name in TIERS:
        group = rdf[rdf.tier == name]
        if len(group):
            tiers.append({"tier": name, "provinces": int(len(group)),
                          "share_mape_pct": _agg(group.share_mape),
                          "naive_mape_pct": _agg(group.naive_mape),
                          "share_wape_pct": _agg(group.share_wape),
                          "naive_wape_pct": _agg(group.naive_wape)})
    return dict(
        evaluation="province_share_backtest", horizon=1, origins=int(origins),
        provinces=int(len(rdf)), tier_summary=tiers,
        overall={"share_mape_pct": _agg(rdf.share_mape),
                 "naive_mape_pct": _agg(rdf.naive_mape),
                 "share_wape_pct": _agg(rdf.share_wape),
                 "naive_wape_pct": _agg(rdf.naive_wape)},
        rows=[{"province": row.province, "tier": row.tier,
               "share_mape_pct": _num(row.share_mape),
               "naive_mape_pct": _num(row.naive_mape),
               "share_wape_pct": _num(row.share_wape),
               "naive_wape_pct": _num(row.naive_wape)} for row in rdf.itertuples()],
        data_status=data_status(),
        note=("份额法用滚动 12 月份额乘以全国实际值；省级季节基线用上年同月直接外推。"
              "WAPE 为误差绝对值合计/真实值绝对值合计，MAPE 为逐点相对误差均值。"
              "误差只反映最近 %d 个月样本，不代表分省业务精度，也不改变任何省份的模型选择。"
              % origins),
    )


if __name__ == "__main__":
    evaluate()
