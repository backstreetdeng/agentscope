# -*- coding: utf-8 -*-
"""只读生产预测快照。

直接读取 forecast-engine/outputs 下已落盘的 forecast_{scenario}.csv 与
province_forecast_{scenario}.csv，拼装前端展示结构；不训练、不重算、
不写任何文件、不创建任务副本。
"""
from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime
from pathlib import Path

from . import forecast_labels

PROJECT = Path(__file__).resolve().parents[1]
ENGINE = PROJECT / 'forecast-engine'
OUT_DIR = ENGINE / 'outputs'
SCENARIOS = ('base', 'bull', 'bear')
POWERTRAINS = ('total', 'bev', 'phev', 'hev', 'ice')
WINDOW_MONTHS = 12
HORIZONS = (1, 3, 6, 12)


def _previous_month(ym: str) -> str:
    year, month = int(ym[:4]), int(ym[5:7])
    if month == 1:
        return '%04d-12' % (year - 1)
    return '%04d-%02d' % (year, month - 1)


def _read_rows(path: Path) -> list[dict]:
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def _file_meta(path: Path, rows: list[dict]) -> dict:
    stat = path.stat()
    return {
        'file': path.name,
        'modified_at': datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec='seconds'),
        'row_count': len(rows),
        'bytes': stat.st_size,
    }


def _read_side_meta(path: Path) -> dict:
    side = path.with_suffix('.meta.json')
    if not side.is_file():
        return {}
    try:
        value = json.loads(side.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _national(rows: list[dict]) -> dict:
    if not rows:
        raise ValueError('CSV 没有数据行')
    month_key = next(iter(rows[0]))
    window = rows[:WINDOW_MONTHS]
    totals = {name: 0.0 for name in POWERTRAINS}
    monthly, by_horizon = [], []
    running = {name: 0.0 for name in POWERTRAINS}
    for index, row in enumerate(window, 1):
        ym = row[month_key]
        item = {'ym': ym}
        for name in POWERTRAINS:
            value = float(row[name + '_p50'])
            item[name + '_p50'] = value
            totals[name] += value
            running[name] += value
        monthly.append(item)
        if index in HORIZONS:
            by_horizon.append(dict(horizon=index, ym=ym,
                                   **{name + '_p50': running[name] for name in POWERTRAINS}))
    total = totals['total']
    return {
        'year_range': {'start': window[0][month_key], 'end': window[-1][month_key], 'months': len(window)},
        'by_powertrain': {name: {'p50': totals[name]} for name in POWERTRAINS},
        'nev_penetration_pct': (100 * (totals['bev'] + totals['phev']) / total) if total else None,
        'monthly': monthly,
        'by_horizon': by_horizon,
        'first_month': window[0][month_key],
    }


def _province(scenario: str, cutoff: str) -> dict | None:
    path = OUT_DIR / ('province_forecast_%s.csv' % scenario)
    if not path.is_file():
        return None
    rows = _read_rows(path)
    if not rows:
        raise ValueError('%s 没有数据行' % path.name)
    totals: dict[str, float] = {}
    months = []
    for row in rows:
        province, ym = row['province'], row['ym']
        totals[province] = totals.get(province, 0.0) + float(row['total'])
        months.append(ym)
    grand = sum(totals.values())
    ordered = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    season = _read_side_meta(path)
    return {
        'method': '落盘分省预测（%s）按窗口累加' % path.name,
        'window': [min(months), max(months)],
        'as_of': season.get('data_cutoff') or cutoff,
        'target_year': int(max(months)[:4]),
        'province_count': len(ordered),
        'forecast_total': int(round(grand)),
        'national_p50': int(round(grand)),
        'generated_at': season.get('generated_at'),
        'rows': [{'province': province,
                  'share_pct': round(value / grand * 100, 2) if grand else None,
                  'forecast_p50': int(round(value))} for province, value in ordered],
        **_file_meta(path, rows),
    }


def _source_info() -> tuple[str, str | None]:
    source = 'SAMPLE_PLACEHOLDER'
    try:
        meta = json.loads((ENGINE / 'data/retail_monthly.meta.json').read_text(encoding='utf-8'))
        source = str(meta.get('source') or source)
    except (OSError, ValueError):
        pass
    digest = None
    sample = ENGINE / 'data/retail_monthly.csv'
    if sample.is_file():
        try:
            digest = hashlib.sha256(sample.read_bytes()).hexdigest()
        except OSError:
            digest = None
    return source, digest


def snapshot_job(scenario: str = 'base') -> dict:
    """返回与现算任务同构的只读结果；文件缺失或解析失败时抛出带提示的异常。"""
    scenario = str(scenario or 'base')
    if scenario not in SCENARIOS:
        raise ValueError('情景仅支持 base / bull / bear。')
    path = OUT_DIR / ('forecast_%s.csv' % scenario)
    if not path.is_file():
        raise FileNotFoundError('数据未生成，请先运行预测（缺少 %s）。' % path.name)
    try:
        rows = _read_rows(path)
        national = _national(rows)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError('数据未生成，请先运行预测（%s 读取失败：%s）。' % (path.name, exc))
    meta = _file_meta(path, rows)
    cutoff = _previous_month(national['first_month'])
    province = _province(scenario, cutoff)
    if province and province.get('as_of'):
        cutoff = province['as_of']
    source, digest = _source_info()
    read_at = datetime.now().astimezone().isoformat(timespec='seconds')
    snapshot = {
        'scenario': scenario,
        'national': meta,
        'province': ({key: province[key] for key in ('file', 'modified_at', 'row_count', 'bytes')}
                     if province else None),
        'data_cutoff': cutoff,
        'read_at': read_at,
        'readonly': True,
    }
    data = {
        'model_version': 'M2 生产口径（落盘快照）',
        'data_cutoff': cutoff,
        'scenario': scenario,
        'target_year': int(national['year_range']['end'][:4]),
        'year_range': national['year_range'],
        'total_p50': national['by_powertrain']['total']['p50'],
        'annual_by_powertrain': national['by_powertrain'],
        'nev_penetration_pct': national['nev_penetration_pct'],
        'monthly': national['monthly'],
        'by_horizon': national['by_horizon'],
        'adjustments': 0,
        'adjustment_chain': [],
        'interval_available': False,
        'interval_note': forecast_labels.ANNUAL_INTERVAL_NOTE,
        'interval_method': 'annual interval not calibrated; P50 only',
        'metric': 'retail',
        'metric_definition': forecast_labels.METRIC_DEFINITION,
        'unit': forecast_labels.UNIT,
        'source': source,
        'data_status': forecast_labels.data_status(source),
        'input_sha256': digest,
        'external_citation_allowed': False,
        'snapshot': snapshot,
        'province': province,
    }
    return {
        'run_id': 'snapshot-%s' % scenario,
        'status': 'completed',
        'tool': 'forecast_snapshot',
        'arguments': {'scenario': scenario},
        'message': '读取已落盘的生产预测快照，未重算。',
        'created_at': meta['modified_at'],
        'model_used': False,
        'data': data,
    }
