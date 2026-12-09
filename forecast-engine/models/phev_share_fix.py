# -*- coding: utf-8 -*-
"""全国「插混+增程合计」份额修复（影子方案，开关默认关闭）。

方案 H（2026-12-03 验证，验证窗 2024-01~2025-06、28 格）：
- 插混合计份额 = Chronos-2 对「合并插混 / 总盘」的预测（2012 起长序列，取末 120 月）；
- 总盘 = 生产 M2 的 total（P10/P50/P90 原样保留，不改口径）；
- 插混合计 = 总盘 × Chronos 份额；
- 闭合：保持 M2 总盘不变，把插混合计的变化量从 bev/hev/ice 中吸收。
  闭合口径由 FORECAST_NATIONAL_CLOSURE 单独控制（默认 prop）：
    prop       原口径：bev/hev/ice 按存量同比例缩放；
    fuel_first 燃油优先：纯电不动，油混与燃油按存量分摊，燃油承担其余全部；
               仅当燃油+油混不足时才动用纯电。

开关：环境变量 FORECAST_NATIONAL_PHEV_SHARE_FIX
- 未设置、空值、0/false/off/no → 关闭（默认，输出与现有生产逐格一致）；
- 1/true/on/yes → 开启。

闭合开关：环境变量 FORECAST_NATIONAL_CLOSURE
- 未设置、空值、prop/proportional → prop（默认，与既有输出逐格一致）；
- fuel_first/fuel/ice_first → 燃油优先吸收差额。

约束（下游五类拆分时保证）：
- 插混合计 = 插电式(不含增程) + 增程；
- 插电式不得为负；
- 增程 ≤ 插混合计。
拆分份额沿用生产增程份额外推（province.routing.share_extrapolate），本模块只改合计。
"""
from __future__ import annotations

import os

import numpy as np
import pandas as pd

ENV = "FORECAST_NATIONAL_PHEV_SHARE_FIX"
CLOSURE_ENV = "FORECAST_NATIONAL_CLOSURE"
CLOSURE_PROPORTIONAL = "prop"
CLOSURE_FUEL_FIRST = "fuel_first"
Q = (0.1, 0.5, 0.9)
CYCLE_CAP = 120          # Chronos 输入回看上限（月）
SHARE_MIN, SHARE_MAX = 0.0, 0.999
_PIPE = None


def enabled():
    """开关默认关闭；仅显式 1/true/on/yes 开启。"""
    return os.environ.get(ENV, "").strip().lower() in ("1", "true", "on", "yes")


def closure_mode():
    """闭合口径：默认 prop（原按比例压 bev/hev/ice）；显式 fuel_first 燃油优先。"""
    value = os.environ.get(CLOSURE_ENV, "").strip().lower()
    if value in ("fuel_first", "fuel", "ice_first"):
        return CLOSURE_FUEL_FIRST
    return CLOSURE_PROPORTIONAL


def close_others(bev, hev, ice, old_comb, new_comb, mode=None):
    """吸收「插混合计」变化量，返回配平后的 (bev, hev, ice)。

    mode=prop：原口径，bev/hev/ice 按存量同比例缩放；
    mode=fuel_first：燃油优先——纯电不动；油混与燃油按存量比例分摊变化量
    （油混存量小故只小动），燃油承担其余全部；仅当燃油+油混不足才动用纯电。
    两种口径都保持 bev+hev+ice+new_comb = bev+hev+ice+old_comb。
    """
    bev, hev, ice = float(bev), float(hev), float(ice)
    old_comb, new_comb = float(old_comb), float(new_comb)
    if mode is None:
        mode = closure_mode()
    if mode == CLOSURE_FUEL_FIRST:
        delta = new_comb - old_comb
        pool = hev + ice
        if delta >= 0.0:
            take = min(delta, pool)
            if pool > 0.0:
                hev -= take * (hev / pool)
                ice -= take * (ice / pool)
            bev -= delta - take
        else:
            add = -delta
            if pool > 0.0:
                hev += add * (hev / pool)
                ice += add * (ice / pool)
            else:
                bev += add
        return max(bev, 0.0), max(hev, 0.0), max(ice, 0.0)

    other_sum = bev + hev + ice
    factor = ((old_comb + other_sum - new_comb) / other_sum) if other_sum > 0 else 0.0
    factor = max(0.0, factor)
    return bev * factor, hev * factor, ice * factor


def _model_dir():
    engine = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(engine, "_models", "amazon__chronos-2")


def _pipe():
    """延迟加载 Chronos-2；开关关闭时不会被调用，生产默认路径不依赖该模型。"""
    global _PIPE
    if _PIPE is None:
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        from chronos import Chronos2Pipeline
        _PIPE = Chronos2Pipeline.from_pretrained(_model_dir())
    return _PIPE


def _chronos_quantiles(targets, horizon_yms):
    """targets: dict[key]->1d array；返回 dict[key]->{q: array}。"""
    pipe = _pipe()
    keys = list(targets)
    inputs = [np.asarray(targets[k], dtype=np.float32).reshape(1, -1) for k in keys]
    quantiles, _ = pipe.predict_quantiles(
        inputs=inputs, prediction_length=len(horizon_yms), quantile_levels=list(Q))
    out = {}
    for key, arr in zip(keys, quantiles):
        values = np.asarray(arr.squeeze(0), dtype=float)
        out[key] = {q: np.maximum(values[:, i], 1.0) for i, q in enumerate(Q)}
    return out


def share_quantiles(hist4, horizon_yms, cap=CYCLE_CAP):
    """Chronos 预测合并插混/总盘的份额（逐分位数），返回 {q: array} 与原始预测。"""
    comb = np.asarray(hist4["phev"].iloc[-cap:], dtype=float)
    total = np.asarray(hist4["total"].iloc[-cap:], dtype=float)
    ch = _chronos_quantiles({"combined": comb, "total": total}, horizon_yms)
    # 份额分位数统一用总盘 P50 作分母，避免各分位分母不同导致上下界倒挂
    denom = np.maximum(ch["total"][0.5], 1.0)
    shares = {q: np.clip(ch["combined"][q] / denom, SHARE_MIN, SHARE_MAX) for q in Q}
    return shares, ch


def split_combined(combined, erev_share):
    """按增程份额把合并插混拆成 (插电式, 增程)，并强制三条约束。

    返回 (phev_ex, erev)，均与 combined 同形状、非负，且 phev_ex + erev = combined。
    """
    value = np.asarray(combined, dtype=float)
    share = np.clip(np.asarray(erev_share, dtype=float), 0.0, 1.0)
    erev = value * share
    phev_ex = value - erev
    # 浮点尾差保护：极小负值归零，并把差额还给增程
    neg = phev_ex < 0.0
    if neg.any():
        phev_ex = np.where(neg, 0.0, phev_ex)
        erev = value - phev_ex
    return phev_ex, erev


def apply_phev_share_fix(fc, hist4, shares=None):
    """对已对账的全国预测做影子修复；开关关闭时原样返回（逐格一致）。

    fc: DataFrame(index=ym, columns=MultiIndex[col, q])，含 total/bev/phev/hev/ice。
    hist4: 全国四类历史宽表（含 total/phev，2012 起），用于 Chronos 长序列。
    shares: 可选的预计算份额 {q: array}（避免重复调用 Chronos）。
    """
    if not enabled():
        return fc

    horizon = list(fc.index)
    if shares is None:
        shares, _ = share_quantiles(hist4, horizon)
    out = fc.copy()
    others = ("bev", "hev", "ice")
    mode = closure_mode()

    for k, ym in enumerate(horizon):
        for q in Q:
            total = float(out.loc[ym, ("total", q)])
            old_comb = float(out.loc[ym, ("phev", q)])
            old_vals = {c: float(out.loc[ym, (c, q)]) for c in others}
            other_sum = sum(old_vals.values())
            old_five_sum = old_comb + other_sum
            # 分量分位数并非逐格加总等于同分位总盘（生产 reconcile 只锚 P50），
            # 因此按「该分位五类原有预算」封顶，保持修复前后的分位内部闭合关系。
            new_comb = min(max(float(shares[q][k] * total), 0.0), old_five_sum)

            # 闭合：把插混合计变化量从其他三类吸收（口径见 close_others），
            # 使该分位五类和与修复前完全一致。
            bev, hev, ice = close_others(old_vals["bev"], old_vals["hev"],
                                         old_vals["ice"], old_comb, new_comb, mode)
            out.loc[ym, ("phev", q)] = new_comb
            out.loc[ym, ("bev", q)] = bev
            out.loc[ym, ("hev", q)] = hev
            out.loc[ym, ("ice", q)] = ice

    # 守卫：各分位五类和保持修复前的分位加总；P50 必须仍等于总盘（浮点级）。
    for ym in out.index:
        for q in Q:
            five_sum_after = float(out.loc[ym, ("phev", q)]) + sum(
                float(out.loc[ym, (c, q)]) for c in others)
            if q == 0.5:
                total = float(out.loc[ym, ("total", q)])
                if abs(five_sum_after - total) > 1e-6 * max(1.0, abs(total)):
                    raise ValueError("影子修复后 P50 五类和不等于总盘：%s %.6f vs %.6f"
                                     % (ym, five_sum_after, total))
    return out
