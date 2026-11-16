# -*- coding: utf-8 -*-
"""分省结构（份额法）：真实分省零售 x 全国预测，只读。

份额估计直接复用 forecast-engine/province/share_method.py：
滚动 12 月均值 x（1 + 阻尼趋势），分省加总恒等于全国。
"""
from __future__ import annotations

import importlib.util
from functools import lru_cache
from pathlib import Path

import pandas as pd

from .chronos2_data import FOUR_TYPES, read_workbook

ENGINE = Path(__file__).resolve().parents[1] / 'forecast-engine'
_SPEC = importlib.util.spec_from_file_location(
    'forecast_share_method', ENGINE / 'province' / 'share_method.py')
share_method = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(share_method)


@lru_cache(maxsize=4)
def _province_frame(source_hash: str):
    workbook = read_workbook()
    if workbook.source_hash != source_hash:
        raise ValueError('工作簿在读取过程中发生变化，请重试。')
    frame = pd.DataFrame({
        province: pd.Series(dict(workbook.series(province, FOUR_TYPES)))
        for province in workbook.provinces
    }).sort_index()
    return workbook, frame


def province_shares(national_p50=None):
    """返回 31 省份额、最近完整年度累计与（可选）2027 分省 P50。"""
    probe = read_workbook()
    workbook, frame = _province_frame(probe.source_hash)
    national = frame.sum(axis=1)
    shares = share_method.share_history(frame, national)
    target_ym = '%04d-12' % (int(workbook.last_month[:4]) + 1)
    latest = share_method.estimate_shares(shares, target_ym)

    year = workbook.last_month[:4]
    ytd_months = [ym for ym in frame.index if ym.startswith(year + '-')]
    ytd = frame.loc[ytd_months].sum()
    national_ytd = float(national.loc[ytd_months].sum())

    allocation = None
    if national_p50 is not None:
        value = int(national_p50)
        if value <= 0:
            raise ValueError('全国预测值必须为正数。')
        exact = latest * value
        base = exact.astype('int64')
        remainder = value - int(base.sum())
        if remainder:
            top = (exact - base).sort_values(ascending=False).index[:remainder]
            base.loc[top] += 1
        allocation = base

    rows = [{
        'province': province,
        'share_pct': round(float(latest[province]) * 100, 2),
        'retail_ytd': int(round(float(ytd.get(province, 0)))),
        'forecast_p50': int(allocation[province]) if allocation is not None else None,
    } for province in latest.sort_values(ascending=False).index]

    return {
        'as_of': workbook.last_month,
        'target_year': int(target_ym[:4]),
        'window': [shares.index[max(0, len(shares) - 12)], shares.index[-1]],
        'province_count': len(rows),
        'national_ytd': int(round(national_ytd)),
        'ytd_months': [ytd_months[0], ytd_months[-1]] if ytd_months else [],
        'national_p50': int(national_p50) if national_p50 is not None else None,
        'forecast_total': int(allocation.sum()) if allocation is not None else None,
        'source': workbook.source_hash,
        'method': '滚动12月份额均值×阻尼趋势（上限±10%），分省加总=全国',
        'rows': rows,
    }
