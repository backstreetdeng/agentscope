# -*- coding: utf-8 -*-
"""分省 × 动力路由（生产接入，开关默认开启；口径 five_class_v1）。

五类互斥：ice 燃油 / bev 纯电 / phev 插混（不含增程）/ erev 增程 / hev 油电混动。
增程 = `is_erev='是'`；插混 = 原 phev 总量 − 增程；五类合计 = 省总量。

背景：CHRONOS-008 T008 给出按动力 × 视界的模型路由，T010 给出训练窗口，
T016（五类拆分）按独立动力重跑后接线。默认走路由；显式设置
FORECAST_PROVINCE_ROUTING=0/false/off/no 时回退旧路径（静态结构近 12 月均值，
四类口径），旧路径输出与接入前逐字节一致。

开关：环境变量 FORECAST_PROVINCE_ROUTING
- 未设置、空值、1/true/on/yes → 启用路由（默认）
- 0/false/off/no → 关闭路由，回退旧路径
（`python run_province.py --routing` 仅强制当前进程打开，等价于默认）。

路由（只决定省内动力结构模型；插混、增程各自独立切换点）：
- ice（传统燃料）：全部份额
- bev（纯电）：全部绝对量
- hev（油电混动）：全部绝对量
- phev（插混，不含增程）：h<=6 份额、h=12 绝对量
- erev（增程）：h<=6 份额、h=12 绝对量（五类口径重跑后的自身切换点）

窗口：默认 58 个月（2022-01 起全部可用明细）；ice@h=12 与小省@h=12 用 24 个月。
小省 = 近 12 月五类合计占全国 < 2%（与 CHRONOS-008 T010 同定义）。

两个模型（全国水平仍取生产全国预测，保证总量口径）：
- share 份额：省总量预测 × 五类归一化 logit 份额外推（近 W 月拟合，斜率 ±0.06/月）
- abs 绝对量：省该动力近 W 月相对份额（比值均值）× 全国同动力 P50
  其中全国插混/增程的锚 = 全国 phev_p50 按增程份额外推拆分为 phev_ex 与 erev，
  两者之和恒等于全国 phev_p50。
最后逐省逐月等比例归位到省总量，保证 五类和 == 省总量、分省加总 == 全国。

样本不足：增程近 24 月月均 <300 辆的省（当前仅西藏）仍输出独立序列，
在 meta 标为「样本不足/参考值」，不合并回插混。
"""
from __future__ import annotations

import math
import os
from datetime import datetime

import pandas as pd

from ingest.ingest_province import load_province_wide
from province import five_class

ROUTING_ENV = "FORECAST_PROVINCE_ROUTING"
PTS = ["ice", "bev", "phev", "hev", "erev"]
HISTORY_START = "2022-01"
HISTORY_MONTHS = 58
SHORT_WINDOW = 24
SMALL_PROVINCE_SHARE = 0.02
SHARE_SLOPE_CAP = 0.06
SHARE_EPS = 0.001
MODEL_VERSION = "routing-v2-five-class"
EREV_SAMPLE_MIN = 300.0


def routing_enabled():
    """开关默认开启；仅显式 0/false/off/no 关闭（未设置或空值也算开启）。"""
    value = os.environ.get(ROUTING_ENV, "").strip().lower()
    return value not in ("0", "false", "off", "no")


def route_of(pt, horizon):
    """该格用哪种结构模型：share / abs（五类各自切换点）。"""
    if pt in ("bev", "hev"):
        return "abs"
    if pt == "ice":
        return "share"
    if pt == "phev":
        return "share" if horizon <= 6 else "abs"
    if pt == "erev":
        return "share" if horizon <= 6 else "abs"
    raise ValueError("未定义路由的动力类型: %s" % pt)


def window_of(pt, horizon, small):
    """该格的回看窗口（月）：ice@h12 与小省@h12 用 24，其余默认 58。"""
    if horizon == 12 and (pt == "ice" or small):
        return SHORT_WINDOW
    return HISTORY_MONTHS


def share_extrapolate(values, totals, lo, i, target, cap=SHARE_SLOPE_CAP):
    """logit 线性拟合份额并外推到 target（相对序列下标），返回未归一化份额。"""
    xs, zs, last = [], [], None
    for t in range(lo, i + 1):
        if totals[t] <= 0:
            continue
        share = values[t] / totals[t]
        last = share
        share = min(max(share, SHARE_EPS), 1 - SHARE_EPS)
        xs.append(t)
        zs.append(math.log(share / (1 - share)))
    if len(xs) < 3:
        return last if last is not None else 0.0
    n = len(xs)
    mx, mz = sum(xs) / n, sum(zs) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = (sum((x - mx) * (z - mz) for x, z in zip(xs, zs)) / sxx
             if sxx > 1e-12 else 0.0)
    slope = max(min(slope, cap), -cap)
    z = mz + slope * (target - mx)
    z = max(min(z, 8.0), -8.0)
    return 1.0 / (1.0 + math.exp(-z))


def _month_gap(start, end):
    """end - start 的月数（YYYY-MM）。"""
    y0, m0 = int(start[:4]), int(start[5:7])
    y1, m1 = int(end[:4]), int(end[5:7])
    return (y1 * 12 + m1) - (y0 * 12 + m0)


def _load_history():
    """取近 58 个月分省 × 五类历史（本地物化序列），返回 (months, provinces, frames)。"""
    data = five_class.load_local()
    months = [m for m in data["months"] if m >= HISTORY_START][-HISTORY_MONTHS:]
    provinces = list(data["provinces"])
    frames = {pt: data["frames"][pt].reindex(index=months, columns=provinces)
              .fillna(0.0).astype(float) for pt in PTS}

    # 恒等式守卫：五类合计必须等于省总量（SQLite 生产源），否则拒绝启用路由
    total = (load_province_wide("total")
             .reindex(index=months, columns=provinces).fillna(0.0).astype(float))
    diff = float((sum(frames[pt] for pt in PTS) - total).abs().values.max())
    if diff > 0.5:
        raise ValueError("五类合计与省总量不一致（max|diff|=%.2f），拒绝启用五类路由" % diff)
    return months, provinces, frames


def _small_provinces(frames, provinces):
    """近 12 月五类合计占全国 < 2% 的省份集合。"""
    totals = sum(frames[pt] for pt in PTS)
    recent = totals.tail(12).sum()
    national = float(recent.sum())
    if national <= 0:
        return set()
    return {p for p in provinces if float(recent.get(p, 0.0)) / national < SMALL_PROVINCE_SHARE}


def apply_routing(result, nat_fc, scenario):
    """result: (ym, province, total) 长表；nat_fc: 全国预测 CSV（含 {pt}_p50）。
    返回 (含五类动力的长表, 元数据 dict)。"""
    months, provinces, frames = _load_history()
    if not months:
        raise ValueError("分省历史为空，无法启用路由")
    cutoff = months[-1]
    i = len(months) - 1
    small = _small_provinces(frames, provinces)
    nat = {pt: [float(v) for v in frames[pt].sum(axis=1)] for pt in PTS}
    nat_phev_total = [nat["phev"][k] + nat["erev"][k] for k in range(len(months))]
    series = {pt: {p: [float(v) for v in frames[pt][p]] for p in provinces} for pt in PTS}
    total_series = {p: [sum(series[pt][p][k] for pt in PTS) for k in range(len(months))]
                    for p in provinces}
    total_pred = {(r.ym, r.province): float(r.total) for r in result.itertuples()}

    horizon_months = list(nat_fc.index)
    if not horizon_months:
        raise ValueError("全国预测为空")
    first_gap = _month_gap(cutoff, horizon_months[0])
    if first_gap < 1:
        raise ValueError(
            "全国预测起始月 %s 不晚于分省数据截止 %s；请先重跑 run_forecast.py 再启用路由"
            % (horizon_months[0], cutoff))

    # 全国增程份额外推：全国 phev_p50 拆成 phev_ex + erev（两者和恒等于 phev_p50）
    erev_share_nat = {}
    for k in range(len(horizon_months)):
        horizon = first_gap + k
        window = window_of("erev", horizon, False)
        lo = max(0, i - window + 1)
        share = share_extrapolate(nat["erev"], nat_phev_total, lo, i, i + horizon)
        erev_share_nat[horizon] = min(max(share, 0.0), 0.95)

    cells = []
    scales = []
    rows = []
    for k, ym in enumerate(horizon_months):
        horizon = first_gap + k
        phev_total_fc = float(nat_fc.loc[ym, "phev_p50"])
        nat_fc_erev = phev_total_fc * erev_share_nat[horizon]
        nat_fc_phev = phev_total_fc - nat_fc_erev
        for prov in provinces:
            values = {pt: series[pt][prov] for pt in PTS}
            totals = total_series[prov]
            pred = {}
            for pt in PTS:
                window = window_of(pt, horizon, prov in small)
                lo = max(0, i - window + 1)
                if route_of(pt, horizon) == "share":
                    denom = sum(share_extrapolate(values[p2], totals, lo, i, i + horizon)
                                for p2 in PTS)
                    share = (share_extrapolate(values[pt], totals, lo, i, i + horizon) / denom
                             if denom > 0 else 0.0)
                    pred[pt] = share * total_pred[(ym, prov)]
                else:
                    if pt == "erev":
                        anchor_hist, anchor_fc = nat["erev"], nat_fc_erev
                    elif pt == "phev":
                        anchor_hist, anchor_fc = nat["phev"], nat_fc_phev
                    else:
                        anchor_hist = nat[pt]
                        anchor_fc = float(nat_fc.loc[ym, "%s_p50" % pt])
                    base = (sum(anchor_hist[lo:i + 1]) / (i + 1 - lo)) if i + 1 - lo > 0 else 0.0
                    share = ((sum(values[pt][lo:i + 1]) / (i + 1 - lo)) / base
                             if base > 0 else 0.0)
                    pred[pt] = share * anchor_fc
            whole = sum(pred.values())
            target = total_pred[(ym, prov)]
            factor = target / whole if whole > 0 else 1.0
            scales.append(factor)
            rows.append(dict(ym=ym, province=prov, total=target,
                             **{pt: pred[pt] * factor for pt in PTS}))

    for pt in PTS:
        for horizon in sorted({first_gap + k for k in range(len(horizon_months))}):
            windows = {}
            for prov in provinces:
                windows.setdefault(window_of(pt, horizon, prov in small), []).append(prov)
            for window, provs in windows.items():
                lo = max(0, i - window + 1)
                cells.append({
                    "powertrain": pt,
                    "horizon": horizon,
                    "model": route_of(pt, horizon),
                    "window_months": min(window, len(months)),
                    "window_span": [months[lo], cutoff],
                    "provinces": len(provs),
                })

    erev_avg24 = {p: float(frames["erev"][p].tail(24).mean()) for p in provinces}
    erev_short = sorted(p for p in provinces if erev_avg24[p] < EREV_SAMPLE_MIN)

    meta = {
        "scenario": scenario,
        "model_version": MODEL_VERSION,
        "caliber": five_class.CALIBER,
        "caliber_note": five_class.CALIBER_NOTE,
        "comparable_with_previous": False,
        "switch": "%s（默认开启；显式 0/false/off/no 回退旧路径）" % ROUTING_ENV,
        "switch_env_value": os.environ.get(ROUTING_ENV, ""),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "data_cutoff": cutoff,
        "history_span": [months[0], cutoff],
        "history_months": len(months),
        "history_source": "本地物化五类序列 data/province_monthly_five_class.csv",
        "horizon_span": [horizon_months[0], horizon_months[-1]],
        "route": {
            "ice": "share（全部视界）",
            "bev": "absolute（全部视界）",
            "hev": "absolute（全部视界）",
            "phev": "share（h<=6）/ absolute（h=12）",
            "erev": "share（h<=6）/ absolute（h=12）",
        },
        "window_rule": {
            "default_months": HISTORY_MONTHS,
            "short_months": SHORT_WINDOW,
            "short_applies": "ice@h12 与小省@h12",
            "small_province_threshold": SMALL_PROVINCE_SHARE,
            "small_provinces": sorted(small),
        },
        "national_anchor": "全国预测 CSV 的分动力 P50（%s~%s）；插混/增程按增程份额外推拆分，"
                           "两者之和恒等于 phev_p50" % (
                               horizon_months[0], horizon_months[-1]),
        "erev_handling": {
            "independent_series": True,
            "not_merged_back": True,
            "sample_insufficient": [
                {"province": p, "avg_monthly_24m": round(erev_avg24[p], 1)}
                for p in erev_short],
            "criterion": "近 24 月月均 <%.0f 辆 → 标样本不足/参考值" % EREV_SAMPLE_MIN,
        },
        "reconcile": {
            "target": "省总量（全国总量预测 × 省份额）",
            "method": "逐省逐月等比例缩放（五类）",
            "scale_min": round(min(scales), 4),
            "scale_max": round(max(scales), 4),
            "cells_beyond_2pct": sum(1 for s in scales if abs(s - 1) > 0.02),
        },
        "cells": cells,
    }
    return pd.DataFrame(rows)[["ym", "province", "total"] + PTS], meta
