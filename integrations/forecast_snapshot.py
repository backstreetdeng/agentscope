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

# 分省区间与可用性：只读既有产物，不训练、不重算。
# 四类口径（2026-12-04）：ice/bev/phev(含增程)/hev，与全国 M2 一致。
CLASSES = ('ice', 'bev', 'phev', 'hev')
BANDS_FILE = ENGINE / 'share-files/tasks/CHRONOS-010/outputs/interval_bands_four_class.json'
AVAIL_FILE = ENGINE / 'share-files/tasks/CHRONOS-010/outputs/availability_production_four_class.csv'
TIER_LABELS = {'point': '可出点值', 'interval': '仅区间', 'total_only': '仅合计'}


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
    series: dict[str, dict[str, dict[str, float]]] = {}
    for row in rows:
        province = row['province']
        series.setdefault(province, {})[row['ym']] = {
            name: float(row[name]) for name in CLASSES}
    months = sorted({row['ym'] for row in rows})
    window = months[:WINDOW_MONTHS]
    bands = _read_bands()
    availability = _read_availability()

    province_rows = []
    for province, monthly_map in series.items():
        monthly = [monthly_map[ym] for ym in window]
        points = {name: [item[name] for item in monthly] for name in CLASSES}
        total_by_month = [sum(item.values()) for item in monthly]
        total_p50 = sum(total_by_month)
        values, intervals_ok = _cumulative(points, total_by_month, bands)
        twelve = values[-1]
        if intervals_ok and twelve['p10'] is not None:
            twelve_p10, twelve_p90 = twelve['p10'], twelve['p90']
        else:
            twelve_p10 = twelve_p90 = None
        tier, reason, coverage, wape, sample_bad = _tier(province, points, availability)
        province_rows.append({
            'province': province,
            'share_pct': None,  # 汇总后回填
            'forecast_p50': int(round(total_p50)),
            'p10': int(round(twelve_p10)) if twelve_p10 is not None else None,
            'p90': int(round(twelve_p90)) if twelve_p90 is not None else None,
            'interval_available': twelve_p10 is not None,
            'by_horizon': [
                {'horizon': item['horizon'],
                 'p50': int(round(item['p50'])),
                 'p10': int(round(item['p10'])) if item['p10'] is not None else None,
                 'p90': int(round(item['p90'])) if item['p90'] is not None else None}
                for item in values],
            'tier': tier,
            'tier_label': TIER_LABELS[tier],
            'tier_reason': reason,
            'coverage_pct': coverage,
            'wape_h12_pct': wape,
            'sample_bad_classes': sample_bad,
        })

    grand = sum(item['forecast_p50'] for item in province_rows)
    for item in province_rows:
        item['share_pct'] = round(item['forecast_p50'] / grand * 100, 2) if grand else None
    province_rows.sort(key=lambda item: item['forecast_p50'], reverse=True)
    season = _read_side_meta(path)
    tier_counts = {key: sum(1 for item in province_rows if item['tier'] == key)
                   for key in TIER_LABELS}
    return {
        'method': '落盘分省预测（%s）按窗口累加；区间由四类误差带逐月相加' % path.name,
        'window': [window[0], window[-1]],
        'window_label': '%s~%s 滚动 12 个月' % (window[0], window[-1]),
        'as_of': season.get('data_cutoff') or cutoff,
        'target_year': int(max(window)[:4]),
        'province_count': len(province_rows),
        'forecast_total': int(round(grand)),
        'national_p50': int(round(grand)),
        'generated_at': season.get('generated_at'),
        'interval_method': '四类分动力 P10–P90 误差带逐月相加（同向叠加，偏保守）',
        'interval_source': str(BANDS_FILE.relative_to(PROJECT)),
        'availability_source': str(AVAIL_FILE.relative_to(PROJECT)),
        'tier_counts': tier_counts,
        'rows': province_rows,
        **_file_meta(path, rows),
    }


def _read_bands() -> dict:
    try:
        value = json.loads(BANDS_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    bands = value.get('bands') if isinstance(value, dict) else None
    return bands if isinstance(bands, dict) else {}


def _read_availability() -> dict[tuple[str, str], dict]:
    if not AVAIL_FILE.is_file():
        return {}
    try:
        rows = _read_rows(AVAIL_FILE)
    except (OSError, ValueError):
        return {}
    return {(str(row.get('province') or '').strip(),
             str(row.get('powertrain') or '').strip()): row for row in rows}


def _truthy(value) -> bool:
    return str(value).strip().lower() == 'true'


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _band(bands: dict, powertrain: str, month_index: int) -> tuple[float, float] | None:
    item = (bands.get(powertrain) or {}).get(str(month_index))
    if not isinstance(item, dict):
        return None
    try:
        return float(item['q10']), float(item['q90'])
    except (KeyError, TypeError, ValueError):
        return None


def _cumulative(points: dict, total_by_month: list, bands: dict) -> tuple[list, bool]:
    """按 h=1/3/6/12 累计 P50 与 P10/P90；任一动力缺误差带则区间为 None。"""
    values, intervals_ok = [], True
    for horizon in HORIZONS:
        low = high = 0.0
        available = bool(bands)
        for name in CLASSES:
            for index in range(1, min(horizon, len(points[name])) + 1):
                band = _band(bands, name, index)
                if band is None:
                    available = False
                    break
                point = points[name][index - 1]
                low += max(0.0, point * (1.0 + band[0]))
                high += point * (1.0 + band[1])
            if not available:
                break
        intervals_ok = intervals_ok and available
        values.append({
            'horizon': horizon,
            'p50': float(sum(total_by_month[:horizon])),
            'p10': low if available else None,
            'p90': high if available else None,
        })
    return values, intervals_ok


def _tier(province: str, points: dict, availability: dict) -> tuple[str, str, float | None, float | None, int]:
    """按分省 WAPE 与区间（可用类覆盖）判定三档，并给出一句话原因。"""
    weights = {name: sum(points[name]) for name in CLASSES}
    total_weight = sum(weights.values())
    records = [availability.get((province, name)) for name in CLASSES]
    if not any(records) or not total_weight:
        return ('interval', '缺少该省可用性记录，仅展示区间，不做点值承诺。',
                None, None, 0)
    usable = sum(1 for row in records if row and _truthy(row.get('usable_h12')))
    sample_bad = sum(1 for row in records if row and not _truthy(row.get('sample_ok')))
    covered_weight = sum(weights[name] for name, row in zip(CLASSES, records)
                         if row and _truthy(row.get('usable_h12')))
    coverage = round(covered_weight / total_weight * 100, 1)
    weighted = 0.0
    for name, row in zip(CLASSES, records):
        wape = _number(row.get('wape_h12')) if row else None
        if wape is None:
            weighted = None
            break
        weighted += weights[name] * wape
    wape_value = round(weighted / total_weight, 1) if weighted is not None else None
    if usable >= 4:
        reason = '四类 12 月均通过可用性判据；加权 WAPE %s%%，区间覆盖 %s%%。' % (
            '—' if wape_value is None else '%.1f' % wape_value, '%.0f' % coverage)
        return 'point', reason, coverage, wape_value, sample_bad
    if usable >= 3:
        reason = '四类中 %d/4 类可出点值，其余仅参考；加权 WAPE %s%%，区间覆盖 %s%%（仅给区间）。' % (
            usable, '—' if wape_value is None else '%.1f' % wape_value, '%.0f' % coverage)
        return 'interval', reason, coverage, wape_value, sample_bad
    reason = '四类中仅 %d/4 类可出点值、%d 类样本不足；仅计入全国合计。' % (usable, sample_bad)
    return 'total_only', reason, coverage, wape_value, sample_bad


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
