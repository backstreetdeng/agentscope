"""配置表参数页直达解析：把 spec/series 参数页的表格值变成可评级的证据事实。

参数取值只认汽车之家：款型级接口 `getParamConf?mode=1&site=2&specid=` 为首选，
HTML `car.autohome.com.cn/config/{spec|series}/<id>.html` 的 `var config = {...}`
内嵌 JSON 为兜底（2026-12 实测可解析）。

懂车帝是两个能力不同的源，别混：
- `motor/car_page/m/v1/series_all_json/` 匿名可用，只用于款型清单/指导价交叉核对，
  **不含参数矩阵，不参与参数取值**；
- `auto/params-carIds-*` 匿名会跳 login-required，已从参数取数链摘除。
"""
from __future__ import annotations

import json
import re
from typing import Any

# 参数取值只认汽车之家参数页/接口；懂车帝 params 已移除（匿名跳登录）。
CONFIG_PAGE_PATTERN = re.compile(
    r'(?:car\.autohome\.com\.cn/config/(?:spec|series)/'
    r'|www\.autohome\.com\.cn/web-main/car/param/getParamConf'
    r'|byd\.com/[^\s]*(?:config|peizhi))',
    re.I,
)

# 懂车帝匿名可用的辅助接口：仅款型清单/指导价，不含参数矩阵。
SERIES_ALL_JSON_PATTERN = re.compile(
    r'dongchedi\.com/motor/car_page/m/v1/series_all_json/', re.I)
SERIES_ALL_JSON = ('https://www.dongchedi.com/motor/car_page/m/v1/series_all_json/'
                   '?series_id={series_id}&city_name={city}&show_city_price=1')


# 汽车之家款型级接口（2026-12 用户提供）：与车系级同端点，mode=1&site=2&specid=。
AUTOHOME_API = ('https://www.autohome.com.cn/web-main/car/param/getParamConf'
                '?mode=1&site=2&specid={specid}')


def autohome_api_url(specid: Any) -> str:
    return AUTOHOME_API.format(specid=specid)


def series_all_json_url(series_id: Any, city: str = '天津') -> str:
    return SERIES_ALL_JSON.format(series_id=series_id, city=city)


def parse_dongchedi_series_all(payload: Any) -> dict:
    """懂车帝 series_all_json 仅解析款型清单/指导价，明确不返回参数矩阵。

    返回里的 `contains_param_matrix=False`、`parameters={}` 是硬约束：调用方不得
    把它当参数源，只能用于款型清单与指导价交叉核对。
    """
    base = {'source': 'dongchedi_series_all', 'purpose': 'trim_and_price_crosscheck',
            'contains_param_matrix': False, 'parameters': {}}
    try:
        data = payload if isinstance(payload, dict) else json.loads(str(payload))
    except (TypeError, ValueError):
        return {**base, 'error': '懂车帝 series_all_json 不是合法 JSON', 'trims': []}
    found: list[dict] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            car_id = node.get('car_id') or node.get('carId') or node.get('id')
            name = node.get('car_name') or node.get('name') or node.get('title')
            price = node.get('guide_price') or node.get('price') or node.get('official_price')
            if car_id and name:
                found.append({'car_id': str(car_id), 'name': str(name),
                              'guide_price': str(price or '')})
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    seen: set[str] = set()
    trims = []
    for item in found:
        if item['car_id'] in seen:
            continue
        seen.add(item['car_id'])
        trims.append(item)
    return {**base, 'trims': trims}



# 汽车之家 paramitem 的稳定 id（2026-12 实测）：优先按 id，名称仅作辅助。
_AUTOHOME_IDS = {
    'battery_energy': 1233,
    'range_cltc': 8428,
    'charge_hours': 9028,
    'soc_range': 9030,
    'charge_power': 8459,
    'motor_power': 1185,
}


def _strip(value: Any) -> str:
    return re.sub(r'<[^>]+>', '', str(value or '')).replace('\u00a0', ' ').strip()


def _fix_label(label: str, object_name: str) -> str:
    """反爬会把款型名首字吃掉（如“PLUS 2026款…”），按研究对象补回缺失前缀。"""
    core = re.sub(r'^(比亚迪|吉利|长安|深蓝|零跑|小鹏|蔚来|理想|特斯拉|广汽|埃安|奇瑞|银河)', '', str(object_name or ''))
    core = core.split()[0] if core.split() else core
    if not core or label.startswith(core):
        return label
    for i in range(1, len(core)):
        if label.startswith(core[i:]):
            return core[:i] + label
    return label


def _find_config_json(html: str) -> dict | None:
    i = html.find('var config = ')
    if i < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(html[i + len('var config = '):])
        return obj
    except ValueError:
        return None


def _flatten_items(result: dict) -> list[dict]:
    items: list[dict] = []
    for group in result.get('paramtypeitems') or []:
        group_name = _strip(group.get('name'))
        for item in group.get('paramitems') or []:
            items.append({**item, '_group': group_name})
    return items


def _by_id(items: list[dict], item_id: int, group_hint: str = '') -> dict | None:
    for item in items:
        if int(item.get('id') or 0) != item_id:
            continue
        if group_hint and group_hint not in str(item.get('_group') or ''):
            continue
        return item
    return None


def _values(item: dict | None) -> list[str]:
    if not item:
        return []
    return [_strip(v.get('value')) for v in item.get('valueitems') or []]


def _norm(value: str) -> str:
    return re.sub(r'\s+', '', str(value or ''))


def _cross_count(values: list[str], target: str) -> int:
    key = _norm(target)
    if not key or key in {'-', '—', '－'}:
        return 0
    return sum(1 for v in values if _norm(v) == key)


def parse_autohome_config(html: str, object_name: str, target_spec_id: Any = None) -> dict:
    """解析汽车之家 spec/series 页，返回目标款型的字段、款型列与交叉计数。

    失败时返回 {'error': ...}，由调用方写入边界声明（反爬/页面结构/找不到款型列）。
    """
    obj = _find_config_json(html)
    if not obj:
        return {'error': '页面未找到 var config 数据块（可能被反爬或页面结构变更）'}
    result = obj.get('result') or {}
    items = _flatten_items(result)
    trim_row = next((it for it in items
                     if int(it.get('id') or 0) == -1
                     and _strip(it.get('name')) in ('车型', '款型')
                     and len(it.get('valueitems') or []) >= 1), None)
    if not trim_row:
        return {'error': '页面未找到款型行，无法逐列对齐'}
    trims = []
    for vi in trim_row.get('valueitems') or []:
        label = _fix_label(_strip(vi.get('value')), object_name)
        trims.append({'specid': vi.get('specid'), 'label': label})
    idx = None
    if target_spec_id not in (None, ''):
        for i, trim in enumerate(trims):
            if str(trim.get('specid')) == str(target_spec_id):
                idx = i
                break
    if idx is None and len(trims) == 1:
        idx = 0
    if idx is None:
        return {'error': f'找不到款型列 specid={target_spec_id}（页面款型：'
                         + '、'.join(t['label'] for t in trims) + '）',
                'trims': trims}
    fields: dict[str, dict] = {}
    for name, item_id in _AUTOHOME_IDS.items():
        group_hint = '电池' if name in ('battery_energy', 'charge_hours', 'soc_range', 'charge_power') else ''
        item = _by_id(items, item_id, group_hint)
        values = _values(item)
        if not values or idx >= len(values):
            continue
        target = values[idx]
        fields[name] = {
            'value': target,
            'raw_name': _strip(item.get('name')) if item else '',
            'cross_trim': _cross_count(values, target),
            'all': values,
        }
    # 快充分钟数在汽车之家的 id 为 -1，名称残为“电池(分钟)”，需按后缀识别。
    for item in items:
        if int(item.get('id') or 0) == -1 and '(分钟)' in _strip(item.get('name')):
            values = _values(item)
            if values and idx < len(values):
                fields['charge_minutes'] = {
                    'value': values[idx], 'raw_name': _strip(item.get('name')),
                    'cross_trim': _cross_count(values, values[idx]), 'all': values,
                }
            break
    return {
        'site': 'autohome',
        'series_id': result.get('seriesid'),
        'trims': trims,
        'target': {'index': idx, **trims[idx]},
        'fields': fields,
    }


def parse_autohome_api(payload: Any, object_name: str, target_spec_id: Any = None) -> dict:
    """解析汽车之家款型级接口（首选路径）。

    `paramconflist[].titleid` 对应 `titlelist[].items[].titleid`，不是 itemid，
    且 titleid 会随请求变化；因此每次都必须用同一响应的 titlelist 建映射，禁止按位置取值。
    """
    try:
        data = payload if isinstance(payload, dict) else json.loads(str(payload))
    except (TypeError, ValueError):
        return {'error': '接口返回不是合法 JSON'}
    result = data.get('result') or {}
    specs = result.get('datalist') or []
    if not specs:
        return {'error': '接口无 datalist（款型数据为空）'}
    bread = result.get('bread') or {}
    by_name: dict[str, tuple[str, str]] = {}
    for group in result.get('titlelist') or []:
        for item in group.get('items') or []:
            name = str(item.get('itemname') or '').strip()
            titleid = str(item.get('titleid') or '')
            if name and titleid and name not in by_name:
                by_name[name] = (titleid, name)

    def titleid_for(*parts: str) -> str:
        for name, (titleid, raw) in by_name.items():
            if all(part in name for part in parts):
                return titleid
        return ''

    wanted = {
        'battery_energy': titleid_for('电池能量'),
        'charge_hours': titleid_for('电池快充时间', '小时'),
        'charge_minutes': titleid_for('电池快充时间', '分钟'),
        'soc_range': titleid_for('快充电量范围'),
        # 只认“快充功率”，不能误命中“手机无线充电功率/对外放电功率”。
        'charge_power': titleid_for('快充功率'),
        'range_cltc': titleid_for('续航里程'),
    }
    target = None
    if target_spec_id not in (None, ''):
        target = next((s for s in specs if str(s.get('specid')) == str(target_spec_id)), None)
    if target is None and len(specs) == 1:
        target = specs[0]
    trims = [{
        'specid': s.get('specid'),
        'label': f"{bread.get('brandname', '')}{bread.get('seriesname', '')} {s.get('specname', '')}".strip(),
    } for s in specs]
    if target is None:
        return {'error': f'找不到款型列 specid={target_spec_id}（接口款型：'
                         + '、'.join(t['label'] for t in trims) + '）', 'trims': trims}
    idx = specs.index(target)
    fields: dict[str, dict] = {}
    for key, titleid in wanted.items():
        if not titleid:
            continue
        values = []
        for spec in specs:
            pmap = {str(p.get('titleid')): str(p.get('itemname') or '')
                    for p in spec.get('paramconflist') or []}
            values.append(pmap.get(titleid, ''))
        value = values[idx] if idx < len(values) else ''
        fields[key] = {
            'value': value,
            'raw_name': by_name[next(n for n, (t, _) in by_name.items() if t == titleid)][1],
            'cross_trim': _cross_count(values, value),
            'all': values,
        }
    return {
        'site': 'autohome_api',
        'series_id': bread.get('seriesid'),
        'bread': bread,
        'trims': trims,
        'target': {'index': idx, **trims[idx]},
        'fields': fields,
    }


def _soc_aligns(soc: str) -> bool:
    return bool(re.search(r'30\s*[-—~～至到]\s*80', str(soc or '')))


def config_page_facts(parsed: dict, object_name: str, url: str) -> list[dict]:
    """把解析结果转成事实；只有款型列对齐 + 同页交叉一致才标 config_verified。"""
    if not parsed or parsed.get('error'):
        return []
    trim = parsed['target']['label']
    fields = parsed.get('fields') or {}
    base = {
        'source': url, 'url': url, 'source_type': 'config_table', 'source_kind': 'web',
        'published_at': '', 'trim_label': trim,
    }
    facts: list[dict] = []

    def add(metric: str, value: str, quote: str, *, condition: str = '') -> None:
        cross = int((fields.get(metric_key) or {}).get('cross_trim') or 0)
        facts.append({
            **base,
            'metric': metric,
            'value': value,
            'claim': f'{object_name} {trim} {metric} {value}（汽车之家参数页）',
            'quote': f'{trim} {quote}',
            'condition': condition,
            # 四条硬门：官方参数页 + 款型列对齐 + 同页交叉一致 + 带 URL/款型标识。
            'config_verified': bool(CONFIG_PAGE_PATTERN.search(url)) and cross >= 2,
            'config_cross_trim': cross,
        })

    battery = fields.get('battery_energy')
    if battery and _norm(battery['value']) not in ('', '-', '—'):
        metric_key = 'battery_energy'
        add('电池能量', f"{battery['value']} kWh", f"电池能量(kWh): {battery['value']}")

    soc = (fields.get('soc_range') or {}).get('value', '')
    minutes = (fields.get('charge_minutes') or {}).get('value', '')
    hours = (fields.get('charge_hours') or {}).get('value', '')
    time_value = f'{minutes}分钟' if minutes else (f'{hours}小时' if hours else '')
    if time_value:
        aligned = _soc_aligns(soc)
        metric = f'快充时间({soc}%)' if soc else '快充时间'
        condition = '' if aligned else f'口径 {soc or "未标注"}%，与 30-80% 槽不对齐'
        metric_key = 'charge_hours'
        add(metric, time_value, f'快充时间: {time_value}；电量范围: {soc or "未标注"}',
            condition=condition)

    power = fields.get('charge_power')
    if power and _norm(power['value']) not in ('', '-', '—'):
        metric_key = 'charge_power'
        add('快充功率(kW)', f"{power['value']} kW", f"快充功率(kW): {power['value']}")
    return facts


def config_page_gaps(parsed: dict) -> list[dict]:
    """把“配置表未声明”与“检索失败”分开记录。"""
    if not parsed or parsed.get('error'):
        return [{'slot': 'config_page', 'kind': 'retrieval_failed',
                 'reason': str((parsed or {}).get('error') or '配置表未取得')}]
    fields = parsed.get('fields') or {}
    gaps: list[dict] = []
    power = fields.get('charge_power')
    if not power or _norm(power.get('value')) in ('', '-', '—'):
        gaps.append({'slot': 'charge_power', 'kind': 'source_not_declared',
                     'reason': '2026款官方参数页该项为 -，源头未声明（不是检索失败）'})
    if 'charge_minutes' not in fields and 'charge_hours' not in fields:
        gaps.append({'slot': 'charge_time_30_80', 'kind': 'source_not_declared',
                     'reason': '官方参数页未给出快充时间'})
    gaps.append({'slot': 'charge_800v', 'kind': 'source_not_declared',
                 'reason': '官方参数页无 800V 高压平台项'})
    return gaps
