"""生产口径总览：620 格可用性与结构维度（只读既有产物，不改任何数字）。"""
from __future__ import annotations
import csv
import json
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
ENGINE = PROJECT / 'forecast-engine'
AVAIL = ENGINE / 'share-files/tasks/CHRONOS-010/outputs/availability_production_five_class_fc.csv'
DISP = ENGINE / 'share-files/tasks/CHRONOS-013/outputs/province_forecast_displacement_share.csv'
SERIES = ENGINE / 'share-files/tasks/CHRONOS-014/outputs/province_forecast_series_share.csv'
META = ENGINE / 'outputs/province_forecast_base.meta.json'

HORIZONS = (1, 3, 6, 12)
PT_LABELS = {'ice': '燃油', 'bev': '纯电', 'phev': '插混', 'hev': '油混', 'erev': '增程'}
DISP_BINS = ('1.0-1.6L', '1.6-2.0L', '2.0-2.5L')
SERIES_NAMES = ('自主', '德系', '日系', '美系')


def _rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def _num(value):
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _flag(value):
    return str(value).strip().lower() == 'true'


def _model_version():
    try:
        meta = json.loads(META.read_text(encoding='utf-8'))
        return str(meta.get('model_version') or meta.get('generated_at') or '')
    except (OSError, ValueError):
        return ''


def _availability():
    rows = _rows(AVAIL)
    powertrains = []
    usable = 0
    for pt in PT_LABELS:
        group = [r for r in rows if r.get('powertrain') == pt]
        if not group:
            continue
        cells = []
        for r in group:
            wape = {}
            flags = {}
            for h in HORIZONS:
                wape[str(h)] = _num(r.get(f'wape_h{h}'))
                flags[str(h)] = _flag(r.get(f'usable_h{h}'))
                usable += int(flags[str(h)])
            cells.append({
                'province': r.get('province') or '',
                'avg_monthly_24m': _num(r.get('avg_monthly_24m')),
                'sample_ok': _flag(r.get('sample_ok')),
                'wape': wape,
                'usable': flags,
            })
        cells.sort(key=lambda c: c['province'])
        powertrains.append({'key': pt, 'label': PT_LABELS[pt], 'cells': cells})
    total = len(rows) * len(HORIZONS)
    return powertrains, total, usable, total - usable


def _structure():
    dimensions = []
    for key, label, path, names, order in (
            ('displacement', '排量段', DISP, DISP_BINS, DISP_BINS),
            ('series', '系别', SERIES, SERIES_NAMES, SERIES_NAMES)):
        rows = _rows(path)
        national = {}
        coverage = {}
        field = 'bin' if key == 'displacement' else 'series'
        for name in order:
            coverage[name] = len({r['province'] for r in rows
                                  if r.get(field) == name
                                  and r.get('province') != 'NATIONAL'
                                  and (_flag(r.get('in_scope')) or _flag(r.get('fallback_flag')))})
        for r in rows:
            if r.get('province') != 'NATIONAL' or not _flag(r.get('is_main_window')):
                continue
            name = r.get(field)
            if name not in order:
                continue
            h = int(float(r.get('h') or 0))
            if h not in (1, 3, 6, 12):
                continue
            national.setdefault(name, {})[str(h)] = _num(r.get('share_forecast'))
        categories = [{'key': n, 'label': n, 'coverage': coverage[n],
                       'values': {str(h): national.get(n, {}).get(str(h)) for h in (1, 3, 6, 12)}}
                      for n in order]
        dimensions.append({'key': key, 'label': label, 'horizons': [1, 3, 6, 12],
                           'unit': '%', 'categories': categories})
    return {'window': '2022-01~2026-10（58 个月结构主窗）',
            'h12_available': True, 'h12_basis': 'naive',
            'dimensions': dimensions}


def payload():
    powertrains, total, usable, reference = _availability()
    return {
        'model_version': _model_version(),
        'total_cells': total,
        'usable_cells': usable,
        'reference_cells': reference,
        'horizons': list(HORIZONS),
        'powertrains': powertrains,
        'structure': _structure(),
        'sources': [str(AVAIL.relative_to(PROJECT)), str(DISP.relative_to(PROJECT)),
                    str(SERIES.relative_to(PROJECT))],
    }
