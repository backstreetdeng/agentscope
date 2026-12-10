"""板块证据包：事实 / 推断 / 待验证三分，并做车型口径与覆盖校验。

只服务单板块 ReAct 原型（动力、续航及能耗对标），不改动既有 DAG 的证据结构。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

POWERTRAIN_KEYWORDS = (
    '续航', '电池', '能量', '电耗', '能耗', '快充', '充电', '电机', '功率',
    '三电', 'CLTC', 'kWh', 'kW', '800V', '电驱',
)

# 用户 2026-12-04 口径：电耗有 MIIT 申报值就优先用申报值；没有时允许用
# 厂商 CLTC 标称值，但每格必须标明口径（申报值 / CLTC标称），不因口径差异判缺源。
CONSUMPTION_METRICS = {'电耗', '能耗', '百公里电耗', '百公里耗电量'}
CONSUMPTION_BASIS_DECLARED = '申报值'
CONSUMPTION_BASIS_CLTC = 'CLTC标称'
_YEAR = re.compile(r'(20\d{2})\s*(?:款|年款|年)')
_TRIM_HINT = re.compile(r'(?:版本|款型|配置)[：: ]?([^\s，。；;]{2,24})')
_METRIC_ALIASES = {
    '电耗': ('电耗', '耗电量', '能耗'),
    '能耗': ('能耗', '耗电量', '电耗'),
    '续航': ('续航',),
    '电池': ('电池',),
    '快充': ('快充', '充电'),
    '充电': ('充电', '快充'),
    '电机': ('电机', '电动机'),
    '功率': ('功率', 'kW'),
    '油耗': ('油耗',),
    # 非动力板块（尺寸/底盘/智驾/座舱/价格）的同义写法：仅扩充别名，
    # 不改变已有动力板块的匹配语义。未知指标走 question_slots 的通用槽。
    '长度': ('长度', '车长'), '宽度': ('宽度', '车宽'),
    '高度': ('高度', '车高'), '轴距': ('轴距',),
    '后备厢': ('后备厢', '后备箱', '行李厢'), '乘坐空间': ('乘坐空间', '后排空间', '空间'),
    '悬架': ('悬架', '悬挂'), '转向': ('转向', '转向系统'),
    '制动': ('制动', '刹车', '制动器'),
    '智驾芯片': ('智驾芯片', '芯片', 'Orin', '征程', 'ADAS'),
    '算力': ('算力', 'TOPS'),
    '激光雷达': ('激光雷达', 'LiDAR'), '毫米波': ('毫米波', '毫米波雷达'),
    '摄像头': ('摄像头', '摄像'),
    '辅助驾驶': ('辅助驾驶', '智能驾驶', '领航', 'NOA'), 'NOA': ('NOA', '领航', '辅助驾驶'),
    '座舱芯片': ('座舱芯片', '8155', '8295', '骁龙', '芯片'),
    '中控屏': ('中控屏', '中控屏幕', '屏幕'),
    '车机系统': ('车机系统', '车机'), '语音': ('语音', '语音交互'),
    '仪表屏': ('仪表屏', '液晶仪表', '仪表'), 'HUD': ('HUD', '抬头显示'),
    '指导价': ('指导价', '售价', '价格'), '版本': ('版本', '款型'),
    '权益': ('权益', '优惠', '补贴'), '优惠': ('优惠', '降价', '权益'),
}

# —— 指标槽位：一个问题按"要回答的具体维度"拆槽，功能存在类事实只算功能，不算数值槽。
# 这套规则替代原先"指标词出现在文本里就算覆盖"的宽匹配（会把「支持快充」当成
# 「快充功率/30-80%时长/800V」的答案）。
_NUM_UNIT = re.compile(
    r'(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*'
    r'(kWh/100km|L/100km|N·m|kWh|kW|km|kg|V|分钟|小时)(?![A-Za-z])'
)
_SOC_30_80 = re.compile(r'30\s*%?\s*[-—~～至到]\s*80\s*%|30\s*%[^，。；;]{0,10}80\s*%')
_INVALID_VALUES = {'', '-', '—', '－', '未记录', '未见', '暂无', '无', 'n/a', 'na', 'null', 'none'}
_FUNCTIONAL_HINTS = re.compile(r'快充功能|充电功能|接口位置|是否支持|电池类型|电机类型|功能配置')


def _unit_numbers(text: str, unit: str) -> list[str]:
    return [match.group(1) for match in _NUM_UNIT.finditer(text) if match.group(2) == unit]


def _slot_charge_power(text: str) -> bool:
    # 手机无线充电、慢充功率不是车辆直流快充功率。
    if re.search(r'无线充电|手机无线|慢充功率|手机充电', text):
        return False
    # 必须出现“快充/充电功率 + 数值”，不能用“最大功率 200kW”顺带一个“快充”来冒充充电功率。
    return bool(re.search(
        r'(?:快充|充电|补能)(?:最大|峰值)?功率'
        r'(?:\s*[（(]?\s*kW\s*[)）]?)?[^\d。；;\n]{0,12}\d+(?:\.\d+)?', text, re.I))


def _charge_time_pairs(text: str) -> list[float]:
    """只取与 30%-80% 同一句/邻近片段绑定的时长，返回分钟数。"""
    pairs: list[float] = []
    forward = re.compile(
        r'30\s*%?\s*[-—~～至到]\s*80\s*%[^。；;\n]{0,40}?'
        r'(\d+(?:\.\d+)?)\s*(分钟|min|小时)')
    backward = re.compile(
        r'(\d+(?:\.\d+)?)\s*(分钟|min|小时)[^。；;\n]{0,30}?'
        r'30\s*%?\s*[-—~～至到]\s*80\s*%')
    for pattern in (forward, backward):
        for match in pattern.finditer(text):
            value = float(match.group(1))
            pairs.append(value * 60 if match.group(2) in ('小时',) else value)
    return pairs


def _slot_charge_time(text: str) -> bool:
    return bool(_charge_time_pairs(text))


def _slot_charge_800v(text: str) -> bool:
    return bool(re.search(r'800\s*V', text, re.IGNORECASE))


def _slot_motor_power(text: str) -> bool:
    if re.search(r'快充|充电|补能', text):
        return False
    return (bool(_unit_numbers(text, 'kW'))
            and bool(re.search(r'电动机|电机|最大功率|总功率', text)))


def _slot_motor_torque(text: str) -> bool:
    return bool(_unit_numbers(text, 'N·m')) and '扭矩' in text


def _slot_drive_form(text: str) -> bool:
    if '摄像头' in text:
        return False
    return bool(re.search(
        r'驱动形式|驱动方式|电机布局|驱动电机数|单电机|双电机|后驱|前驱|四驱', text)) or (
        '电机' in text and bool(re.search(r'前置|后置', text)))


def _slot_range_cltc(text: str) -> bool:
    return bool(_unit_numbers(text, 'km')) and bool(
        re.search(r'CLTC|续航', text, re.IGNORECASE))


def _slot_battery_energy(text: str) -> bool:
    if re.search(r'快充时间|充电时间|慢充|快充功率|电池类型|质保', text):
        return False
    return bool(_unit_numbers(text, 'kWh')) and bool(
        re.search(r'电池能量|电池容量|电池电量|动力电池', text))


def _slot_consumption(text: str) -> bool:
    return bool(_unit_numbers(text, 'kWh/100km')) and bool(
        re.search(r'电耗|耗电量|能耗', text))


def _slot_curb_weight(text: str) -> bool:
    return bool(_unit_numbers(text, 'kg')) and '整备质量' in text


def _slot_fuel_consumption(text: str) -> bool:
    return bool(_unit_numbers(text, 'L/100km')) and bool(
        re.search(r'油耗|馈电', text))


def _slot_adas_chip(text: str) -> bool:
    return bool(re.search(r'辅助驾驶芯片|智驾芯片|ADAS\s*芯片', text, re.I)) or (
        '芯片' in text and bool(re.search(r'辅助驾驶|智驾|ADAS', text, re.I)))


def _slot_adas_compute(text: str) -> bool:
    return bool(re.search(r'芯片总算力|智驾算力|算力', text, re.I)) and bool(
        re.search(r'TOPS|算力', text, re.I))


def _slot_adas_system(text: str) -> bool:
    # 只认系统名/功能词；“辅助驾驶等级 L2”不等于 NOA/领航/泊车功能已覆盖。
    return bool(re.search(
        r'辅助驾驶系统|智能驾驶系统|智驾系统|NOA|领航', text, re.I))


def _slot_lidar(text: str) -> bool:
    return bool(re.search(r'激光雷达|LiDAR', text, re.I))


def _slot_mmwave(text: str) -> bool:
    return '毫米波' in text


def _slot_camera(text: str) -> bool:
    return bool(re.search(r'摄像头|摄像', text))


def _slot_guide_price(text: str) -> bool:
    return bool(re.search(r'[\d.]+\s*万', text)) and bool(
        re.search(r'指导价|官方价|售价|预售价|起售价', text))


def _slot_trim_versions(text: str) -> bool:
    return bool(re.search(r'款型|配置版本|版本数|车型版本|款数|在售', text))


def _slot_benefits(text: str) -> bool:
    return bool(re.search(r'权益|限时|优惠政策|选装基金|置换补贴|金融贴息', text))


def _slot_lidar_threshold(text: str) -> bool:
    return bool(re.search(r'激光雷达', text)) and bool(
        re.search(r'起配|标配|选装|版本|价格|万', text))


_CHARGE_SLOTS = (
    ('charge_power', '快充功率(kW)', _slot_charge_power),
    ('charge_time_30_80', '30-80% 充电时长', _slot_charge_time),
    ('charge_800v', '800V 平台', _slot_charge_800v),
)
_MOTOR_SLOTS = (
    ('motor_power', '电机功率(kW)', _slot_motor_power),
    ('motor_torque', '电机扭矩(N·m)', _slot_motor_torque),
    ('drive_form', '驱动形式', _slot_drive_form),
)
_RANGE_SLOTS = (
    ('range_cltc', 'CLTC 续航(km)', _slot_range_cltc),
    ('battery_energy', '电池能量(kWh)', _slot_battery_energy),
)
_CONSUMPTION_SLOTS = (
    ('consumption', '百公里电耗(kWh/100km)', _slot_consumption),
    ('curb_weight', '整备质量(kg)', _slot_curb_weight),
)
_FUEL_SLOTS = (
    ('fuel_consumption', '馈电油耗(L/100km)', _slot_fuel_consumption),
)
_ADAS_CHIP_SLOTS = (
    ('adas_chip', '智驾芯片', _slot_adas_chip),
)
_ADAS_COMPUTE_SLOTS = (
    ('adas_compute', '智驾算力(TOPS)', _slot_adas_compute),
)
_ADAS_SYSTEM_SLOTS = (
    ('adas_system', '辅助驾驶系统', _slot_adas_system),
)
_ADAS_LIDAR_SLOTS = (
    ('adas_lidar', '激光雷达', _slot_lidar),
)
_ADAS_MMWAVE_SLOTS = (
    ('adas_mmwave', '毫米波雷达', _slot_mmwave),
)
_ADAS_CAMERA_SLOTS = (
    ('adas_camera', '摄像头', _slot_camera),
)
_PRICE_SLOTS = (
    ('guide_price', '指导价(万元)', _slot_guide_price),
    ('trim_versions', '版本/款型阶梯', _slot_trim_versions),
    ('benefits', '限时权益', _slot_benefits),
)
_ADAS_THRESHOLD_SLOTS = (
    ('lidar_threshold', '激光雷达起配门槛', _slot_lidar_threshold),
)
_SLOTS_BY_METRIC = {
    '快充': _CHARGE_SLOTS, '充电': _CHARGE_SLOTS,
    '电机': _MOTOR_SLOTS, '功率': _MOTOR_SLOTS,
    '续航': _RANGE_SLOTS, '电池': _RANGE_SLOTS,
    '电耗': _CONSUMPTION_SLOTS, '能耗': _CONSUMPTION_SLOTS,
    '油耗': _FUEL_SLOTS,
    '智驾芯片': _ADAS_CHIP_SLOTS, '算力': _ADAS_COMPUTE_SLOTS,
    '激光雷达': _ADAS_LIDAR_SLOTS + _ADAS_THRESHOLD_SLOTS,
    '毫米波': _ADAS_MMWAVE_SLOTS,
    '摄像头': _ADAS_CAMERA_SLOTS, '辅助驾驶': _ADAS_SYSTEM_SLOTS,
    'NOA': _ADAS_SYSTEM_SLOTS,
    '指导价': _PRICE_SLOTS, '价格': _PRICE_SLOTS, '售价': _PRICE_SLOTS,
    '权益': _PRICE_SLOTS, '版本': _PRICE_SLOTS, '款型': _PRICE_SLOTS,
}

# 槽位元信息：需要什么数、优先从哪类源拿、下一步该打哪个工具。
# structured=可从结构化库（miit）拿；web=只能联网检索；reader=只能精读原文。
_SLOT_META = {
    'charge_power': {
        'need': '快充功率数值（kW）', 'source': 'structured',
        'miit_keyword': '快充功率|充电功率'},
    'charge_time_30_80': {
        'need': '30%-80% 充电时长（分钟），且需带 SOC 区间口径', 'source': 'reader',
        'miit_keyword': '电池快充时间'},
    'charge_800v': {
        'need': '800V 高压平台（V）', 'source': 'structured',
        'miit_keyword': '高压平台|充电电压'},
    'motor_power': {
        'need': '电机最大功率（kW）', 'source': 'structured',
        'miit_keyword': '电动机最大功率|电动机总功率'},
    'motor_torque': {
        'need': '电机最大扭矩（N·m）', 'source': 'structured',
        'miit_keyword': '电动机最大扭矩'},
    'drive_form': {
        'need': '驱动形式/电机布局（定性）', 'source': 'structured',
        'miit_keyword': '驱动方式|电机布局|驱动电机数'},
    'range_cltc': {
        'need': 'CLTC 纯电续航（km）', 'source': 'structured',
        'miit_keyword': 'CLTC纯电续航里程'},
    'battery_energy': {
        'need': '电池能量（kWh）', 'source': 'structured',
        'miit_keyword': '电池能量'},
    'consumption': {
        'need': '百公里电耗（kWh/100km）', 'source': 'structured',
        'miit_keyword': '百公里耗电量'},
    'curb_weight': {
        'need': '整备质量（kg）', 'source': 'structured',
        'miit_keyword': '整备质量'},
    'fuel_consumption': {
        'need': '馈电油耗（L/100km）', 'source': 'structured',
        'miit_keyword': '馈电油耗'},
    'adas_chip': {
        'need': '智驾芯片型号', 'source': 'structured',
        'miit_keyword': '辅助驾驶芯片|芯片总算力|辅助驾驶系统|辅助驾驶等级'},
    'adas_compute': {
        'need': '智驾算力（TOPS）', 'source': 'structured',
        'miit_keyword': '芯片总算力|辅助驾驶芯片'},
    'adas_system': {
        'need': '辅助驾驶系统/功能（NOA/领航）', 'source': 'structured',
        'miit_keyword': '辅助驾驶系统|辅助驾驶等级'},
    'adas_lidar': {
        'need': '激光雷达数量/品牌', 'source': 'structured',
        'miit_keyword': '激光雷达'},
    'adas_mmwave': {
        'need': '毫米波雷达数量', 'source': 'structured',
        'miit_keyword': '毫米波雷达'},
    'adas_camera': {
        'need': '摄像头数量', 'source': 'structured',
        'miit_keyword': '摄像头数量'},
    'guide_price': {
        'need': '指导价（万元），按款型分列', 'source': 'web',
        'miit_keyword': '指导价|价格'},
    'trim_versions': {
        'need': '在售版本清单与每档差价', 'source': 'web',
        'miit_keyword': '款型|版本'},
    'benefits': {
        'need': '限时权益/优惠政策（元或万元）', 'source': 'web',
        'miit_keyword': '权益'},
    'lidar_threshold': {
        'need': '激光雷达起配版本与起配价', 'source': 'web',
        'miit_keyword': '激光雷达'},
    'generic': {'need': '按指标取数', 'source': 'web', 'miit_keyword': ''},
}
_SOURCE_TOOLS = {
    'structured': ['miit_get_model_detail(keyword=…)'],
    'web': ['searxng_search', 'any_search', 'tavily_search', 'agent_reach_search'],
    'reader': ['web_fetch', 'playwright_scraper', 'firecrawl_scraper', 'web_reader'],
}


def _term_present(text: str, term: str) -> bool:
    """ASCII 词加边界（kW 不匹配 kWh），中文按子串。"""
    term = str(term or '')
    if not term:
        return False
    if re.fullmatch(r'[A-Za-z0-9%·/]+', term):
        return re.search(
            r'(?<![A-Za-z0-9])' + re.escape(term) + r'(?![A-Za-z0-9])', text) is not None
    return term in text


_TAIL_STOP = re.compile(
    r'^(?:与|和|及|等|的|如何|什么|多少|哪些|有无|是否|型号|参数|配置|能力|表现)')
_TAIL_LEAD = re.compile(r'^(?:为|是|支持|采用|搭载|配备|使用)(.*)$', re.DOTALL)
_ADAS_CONTEXT = re.compile(r'辅助驾驶|智能驾驶|智驾|ADAS')
_PZ_VALUE = re.compile(r'pz_value"?\s*:\s*"?([^"]+)"?')


def _alias_has_value(text: str, alias: str, name: str) -> bool:
    """别名后面必须跟非空值，避免「座舱芯片」作为栏目名就算命中。"""

    start = 0
    while True:
        index = text.find(alias, start)
        if index < 0:
            return False
        start = index + len(alias)
        if name == '座舱芯片' and alias == '芯片':
            # 「辅助驾驶芯片」不是座舱芯片。
            if _ADAS_CONTEXT.search(text[max(0, index - 8):index]):
                continue
        if alias == '车机' and text[start:start + 2] == '系统':
            # 「车机」是「车机系统」的前缀，避免把标题词当成值。
            continue
        if alias == '语音' and text[start:start + 2] == '交互':
            # 「语音交互」是完整指标名，不是「语音」后面的值。
            continue
        tail = re.split(r'[，。；;、|｜\n]', text[start:start + 48], maxsplit=1)[0]
        matched = _PZ_VALUE.search(tail)
        if matched:
            return bool(matched.group(1).strip())
        tail = tail.strip(' :：=-"\'')
        lead = _TAIL_LEAD.match(tail)
        if lead:
            tail = lead.group(1).strip(' :：=-"\'')
        if not tail or _TAIL_STOP.match(tail):
            continue
        token = tail.split()[0]
        if len(token) >= 2 and re.search(r'[A-Za-z0-9\u4e00-\u9fa5]', token):
            return True


def metric_value_present(text: str, name: str) -> bool:
    """指标词命中且带非空值；unknown 指标以指标名本身作为别名。"""

    for alias in _METRIC_ALIASES.get(name, (name,)):
        if _alias_has_value(text, alias, name):
            return True
    return False


def _fact_text(fact: dict) -> str:
    # 覆盖判定看的是"这条证据原文说了什么"，因此把摘录也纳入匹配，
    # 避免 claim 只写了“快充 120kW”而丢掉原文里的“功率”导致槽位误判为空。
    return (str(fact.get('metric') or '') + str(fact.get('claim') or '')
            + str(fact.get('value') or '') + str(fact.get('quote') or '')[:300])


def fact_is_invalid(fact: dict) -> bool:
    """空值（- / 未记录）不得进入覆盖判定，也不应被评为有效证据。"""
    value = str(fact.get('value') or '').strip()
    text = _fact_text(fact)
    if re.search(r'未记录|未见|暂无数据|无数据|not recorded', text, re.IGNORECASE) \
            and not _NUM_UNIT.search(text):
        return True
    if value.lower() in _INVALID_VALUES:
        # value 为空但 claim 里带数值单位时，仍以 claim 为准，不误杀。
        return not _NUM_UNIT.search(text)
    return False


def question_slots(metrics: list[str]) -> list[tuple[str, str, Any]]:
    """把问题的 metrics 展开成具体维度槽；未知指标保留一条通用槽兜底。"""
    slots: list[tuple[str, str, Any]] = []
    seen: set[str] = set()
    metrics = [str(item) for item in metrics if str(item)]
    for metric in metrics:
        for slot in _SLOTS_BY_METRIC.get(metric, ()):
            if slot[0] not in seen:
                seen.add(slot[0])
                slots.append(slot)
    if not slots and metrics:
        names: list[str] = []
        for metric in metrics:
            for part in re.split(r'[、,，/]', str(metric)):
                part = part.strip()
                if part and part not in names:
                    names.append(part)
        labels = '、'.join(names)

        def _generic(text: str, names: tuple[str, ...] = tuple(names)) -> bool:
            return any(metric_value_present(text, name) for name in names)

        slots = [('generic', labels, _generic)]
    return slots


def _slot_value_allowed(slot_id: str, fact: dict) -> bool:
    """槽位值必须带对应单位，避免「快充 120kW」的摘要顺带提到 30-80% 就填进时长槽。"""
    value = str(fact.get('value') or '')
    context = f"{value} {fact.get('claim') or ''} {fact.get('quote') or ''}"
    numeric = bool(re.fullmatch(
        r'-?\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)?', value.strip()))

    def has(pattern: str) -> bool:
        return bool(re.search(pattern, value, re.I)
                    or (numeric and re.search(pattern, context, re.I)))

    if slot_id == 'charge_power':
        return has(r'(?:kW|千瓦)')
    if slot_id == 'charge_time_30_80':
        # 值本身是时长；或值是 30%-80% 区间而摘录里写了绑定该区间的时长。
        return has(r'(?:分钟|min|小时|h)') or bool(_SOC_30_80.search(value))
    if slot_id == 'charge_800v':
        return has(r'(?:\d+\s*V|伏)')
    return True


def _fact_minutes(fact: dict) -> float | None:
    raw = str(fact.get('value') or '')
    match = re.search(r'(\d+(?:\.\d+)?)\s*(分钟|min|小时|h)', raw, re.I)
    if match:
        value = float(match.group(1))
        return value * 60 if ('小时' in match.group(2) or match.group(2).lower() == 'h') else value
    if re.fullmatch(r'\d+(?:\.\d+)?', raw.strip()):
        context = f"{fact.get('claim') or ''} {fact.get('quote') or ''}"
        unit = re.search(r'分钟|\bmin\b|小时|\bh\b', context, re.I)
        if unit:
            value = float(raw)
            return value * 60 if ('小时' in unit.group(0) or unit.group(0).lower() == 'h') else value
    return None


def _charge_time_associated(text: str, fact: dict) -> bool:
    pairs = _charge_time_pairs(text)
    if not pairs:
        return False
    target = _fact_minutes(fact)
    if target is None:
        # 事实值是 30%-80% 区间本身：只要原文给出绑定该区间的时长即可。
        return bool(_SOC_30_80.search(str(fact.get('value') or '')))
    return any(abs(value - target) <= 1 for value in pairs)


def _charge_time_trusted(fact: dict) -> bool:
    """<15 分钟的 30-80% 时长只认官方/配置表；媒体单源按待验证线索处理。"""
    url = str(fact.get('url') or fact.get('source') or '')
    return any(token in url for token in (
        'byd.com', 'autohome.com.cn/config', 'evlook.com'))


def question_coverage(facts: list[dict], metrics: list[str]) -> dict:
    """逐槽判定覆盖：covered 需所有槽都有有效事实；仅辅助/部分槽为 partial。"""
    metrics = [str(item) for item in metrics if str(item)]
    if not metrics:
        # 未声明指标的问题维持旧行为：有事实即视为已覆盖。
        status = 'covered' if facts else 'uncovered'
        return {'covered': status == 'covered', 'status': status, 'slots': [],
                'slot_detail': {}, 'conflicts': [], 'suspicious': [], 'missing': [],
                'partial_slots': [], 'filled_slots': 0, 'total_slots': 0,
                'functional_facts': [], 'contributing_indexes': []}
    slots = question_slots(metrics)
    detail: dict[str, dict] = {}
    values: dict[str, dict[str, dict]] = {}
    suspicious: list[dict] = []
    functional: list[str] = []
    contributing: set[int] = set()
    for index, fact in enumerate(facts):
        if fact_is_invalid(fact):
            continue
        text = _fact_text(fact)
        relevance = str(fact.get('relevance') or '')
        level = ('effective' if relevance == '有效证据'
                 else 'auxiliary' if relevance == '辅助证据' else '')
        if level:
            for slot_id, label, test in slots:
                if not _slot_value_allowed(slot_id, fact) or not test(text):
                    # 800V 槽位：400V 平台是反证，不做填充，但要记进多源冲突供报告声明。
                    if slot_id == 'charge_800v':
                        negative = re.search(r'\b([2-7]\d{2})\s*V\b', text, re.I)
                        if negative:
                            key = re.sub(r'\s+', '', negative.group(0))
                            values.setdefault(slot_id, {}).setdefault(key, {
                                'value': negative.group(0),
                                'level': level,
                                'source': str(fact.get('source') or ''),
                                'url': str(fact.get('url') or ''),
                                'claim': str(fact.get('claim') or '')[:180],
                            })
                    continue
                if slot_id == 'charge_time_30_80' and not _charge_time_associated(text, fact):
                    continue
                if slot_id == 'charge_time_30_80':
                    minutes = _fact_minutes(fact)
                    if minutes is not None and minutes < 15 and not _charge_time_trusted(fact):
                        suspicious.append({
                            'slot': slot_id, 'label': label, 'value': fact.get('value'),
                            'source': fact.get('source') or '', 'url': fact.get('url') or '',
                            'reason': '少于15分钟且仅媒体单源，按待验证线索',
                        })
                        continue
                contributing.add(index)
                value_key = re.sub(r'\s+', '', str(fact.get('value') or ''))
                if slot_id == 'charge_800v':
                    # 同一 800V 事实可能以“9”“800V”“800V / 9分钟”等不同 value 形态出现，
                    # 统一按电压值归一，避免把同源事实误判成多值冲突。
                    volt = re.search(r'(\d{2,4})\s*V', text, re.I)
                    if volt:
                        value_key = volt.group(1) + 'V'
                values.setdefault(slot_id, {}).setdefault(value_key, {
                    'value': str(fact.get('value') or ''),
                    'level': level,
                    'source': str(fact.get('source') or ''),
                    'url': str(fact.get('url') or ''),
                    'claim': str(fact.get('claim') or '')[:180],
                })
                current = detail.get(slot_id)
                if current is None or (current['level'] == 'auxiliary' and level == 'effective'):
                    detail[slot_id] = {
                        'label': label, 'level': level,
                        'fact': f"{fact.get('metric') or ''}={fact.get('value') or ''}".strip('='),
                        'claim': str(fact.get('claim') or '')[:120],
                        'source': fact.get('source') or '',
                        'published_at': fact.get('published_at') or '',
                    }
        if _FUNCTIONAL_HINTS.search(text):
            label = f"{fact.get('metric') or ''}={fact.get('value') or ''}".strip('=')
            if label not in functional:
                functional.append(label)
    # 只有辅助证据且多源数值不一致：不选一个当结论，降为待验证线索。
    conflicts: list[dict] = []
    for slot_id, by_value in values.items():
        items = list(by_value.values())
        if any(item['level'] == 'effective' for item in items):
            continue
        if len(by_value) > 1:
            label = next((label for sid, label, _test in slots if sid == slot_id), slot_id)
            conflicts.append({'slot': slot_id, 'label': label, 'values': items[:6]})
            detail.pop(slot_id, None)
    effective = [slot_id for slot_id, item in detail.items() if item['level'] == 'effective']
    filled = list(detail)
    if len(effective) == len(slots) and slots:
        status = 'covered'
    elif filled:
        status = 'partial'
    else:
        status = 'uncovered'
    missing = [label for slot_id, label, _test in slots if slot_id not in effective]
    partial_slots = [
        {'slot': slot_id, 'label': detail[slot_id]['label'], 'level': detail[slot_id]['level'],
         'fact': detail[slot_id]['fact'], 'source': detail[slot_id]['source']}
        for slot_id in detail if detail[slot_id]['level'] != 'effective'
    ]
    return {
        'covered': status == 'covered',
        'status': status,
        'slots': [{'slot': slot_id, 'label': label,
                   'need': (_SLOT_META.get(slot_id) or {}).get('need', ''),
                   'source': (_SLOT_META.get(slot_id) or {}).get('source', 'web'),
                   'tools': list(_SOURCE_TOOLS.get(
                       (_SLOT_META.get(slot_id) or {}).get('source', 'web'), [])),
                   'miit_keyword': (_SLOT_META.get(slot_id) or {}).get('miit_keyword', '')}
                  for slot_id, label, _test in slots],
        'slot_detail': detail,
        'conflicts': conflicts,
        'suspicious': suspicious,
        'missing': missing,
        'partial_slots': partial_slots,
        'filled_slots': len(filled),
        'total_slots': len(slots),
        'functional_facts': functional[:5],
        'contributing_indexes': sorted(contributing),
    }


def slot_gap_record(result: dict, question: str = '', object_name: str = '') -> dict | None:
    """partial/uncovered 问题的槽位级缺口：已填 / 空槽（含来源分类）/ 待升级。

    uncovered 也一并输出——它的空槽最多，正是补证要打的靶。
    """
    if result.get('status') not in ('partial', 'uncovered'):
        return None
    detail = result.get('slot_detail') or {}
    conflicts = result.get('conflicts') or []
    conflict_slots = {str(item.get('slot')) for item in conflicts}
    filled: list[dict] = []
    empty: list[dict] = []
    upgrade: list[dict] = []
    for slot in result.get('slots') or []:
        slot_id = slot.get('slot')
        if slot_id in conflict_slots:
            continue
        item = detail.get(slot_id)
        if item:
            filled.append({'slot': slot_id, 'label': slot.get('label'),
                           'value': item.get('fact'), 'level': item.get('level'),
                           'source': item.get('source') or '',
                           'claim': item.get('claim') or ''})
            if item.get('level') != 'effective':
                upgrade.append({
                    'slot': slot_id, 'label': slot.get('label'),
                    'value': item.get('fact'), 'level': item.get('level'),
                    'need': slot.get('need'), 'source': 'reader',
                    'tools': list(_SOURCE_TOOLS.get('reader', [])),
                })
        else:
            source = slot.get('source') or 'web'
            empty.append({
                'slot': slot_id, 'label': slot.get('label'),
                'need': slot.get('need'), 'source': source,
                'tools': list(_SOURCE_TOOLS.get(source, [])),
                'fallback_tools': list(_SOURCE_TOOLS.get('web', []))
                if source == 'structured' else [],
                'miit_keyword': slot.get('miit_keyword') or '',
            })
    return {'question': question, 'object': object_name,
            'status': result.get('status'),
            'filled': filled, 'empty': empty, 'upgrade': upgrade,
            'conflicts': conflicts,
            'suspicious': result.get('suspicious') or []}


_BRAND_PREFIXES = (
    '比亚迪', '广汽埃安', '广汽', '埃安', '吉利银河', '吉利', '长安', '深蓝',
    '零跑', '小鹏', '蔚来', '理想', '问界', '奇瑞', '上汽', '一汽', '东风',
    '极氪', '领克', '五菱', '宝骏', '特斯拉', '小米',
)


def entity_present(entity: str, text: str) -> bool:
    entity = str(entity or '').strip()
    text = str(text or '')
    if not entity:
        return False
    # 车名写法不一致：“海狮 05 EV”对库内“海狮05 EV”原文子串匹配为 False，
    # 压掉空白后再比一次；无空白时与原文比较等价。
    compact_entity = re.sub(r'\s+', '', entity)
    compact_text = re.sub(r'\s+', '', text)
    if re.fullmatch(r'[A-Za-z0-9+]+', entity):
        pattern = r'(?<![A-Za-z0-9])' + re.escape(entity) + r'(?![A-Za-z0-9])'
        if re.search(pattern, text) or re.search(pattern, compact_text):
            return True
    elif entity in text or compact_entity in compact_text:
        return True
    # 配置库常只写 model_name（元PLUS），计划里带品牌（比亚迪元PLUS），按去品牌后的核心名再比一次。
    for prefix in _BRAND_PREFIXES:
        if entity.startswith(prefix) and len(entity) > len(prefix):
            core = entity[len(prefix):].strip()
            # 计划名常带年款（元PLUS 2026款），摘要里只写车型名（元PLUS）。
            core = re.sub(r'\s*20\d{2}\s*款?', '', core).strip()
            compact_core = re.sub(r'\s+', '', core)
            if len(core) >= 2 and (core in text or compact_core in compact_text):
                return True
    return False


def extract_years(text: str) -> list[str]:
    return sorted(set(_YEAR.findall(str(text or ''))))


def detect_powertrain(text: str) -> str:
    text = str(text or '')
    if '增程' in text:
        return '增程'
    if '插混' in text or 'PHEV' in text.upper():
        return '插混'
    if '油电混动' in text or 'HEV' in text.upper():
        return '混动'
    if '纯电' in text or 'BEV' in text.upper():
        return '纯电'
    return '未声明'


def validate_entity_scope(
    *,
    target: str,
    year: str = '',
    powertrain: str = '',
    trims: list[str] | None = None,
    text: str,
) -> list[str]:
    """校验一段原文是否混入其他车型/年款/动力形式。

    只拦“明确冲突”，不因缺少年款或版本而判错：缺信息由证据包标待验证。
    """
    problems: list[str] = []
    text = str(text or '')
    if target and not entity_present(target, text):
        problems.append(f'原文未出现目标车型「{target}」')
    years = extract_years(text)
    if year:
        other = [item for item in years if item != str(year)]
        if other:
            problems.append(f'年款冲突：期望 {year} 款，原文出现 {"、".join(other)} 款')
    if powertrain and powertrain != '未声明':
        found = detect_powertrain(text)
        if found not in ('未声明', powertrain):
            problems.append(f'动力形式冲突：期望 {powertrain}，原文为 {found}')
    trims = [str(item) for item in (trims or []) if str(item).strip()]
    if trims:
        mentioned = [trim for trim in trims if trim in text]
        if not mentioned and _TRIM_HINT.search(text):
            problems.append('版本冲突：原文提到的版本不在计划版本清单内')
    return problems


# 只有门户生成式回答（「问资料」/「智能体助手」）固定只能做线索导航，不进证据包；
# WeKnora 检索命中的原文 chunk 属原始文档片段，按四级证据正常评定，不因来源是知识库降级。
_CLUE_ONLY_SOURCE_HINTS = (
    '问资料', '智能体助手', 'agent-assistant', 'agent_assistant',
    'portal_chat', 'portal-chat', 'generative_answer', 'generative-answer',
    '生成式回答',
)
_KNOWLEDGE_SOURCE_HINTS = ('knowledge_search', 'weknora', 'rcpt-kb', '知识库')
_KNOWLEDGE_CHUNK_SOURCE_TYPES = ('kb', 'knowledge', 'knowledge_chunk', 'weknora_chunk')


def is_clue_only_source(source: str, source_type: str = '') -> bool:
    """门户生成式回答只作线索导航，不得进入证据包。"""
    blob = f'{source} {source_type}'.lower()
    return any(hint.lower() in blob for hint in _CLUE_ONLY_SOURCE_HINTS)


def is_knowledge_chunk(source: str, source_type: str = '') -> bool:
    """是否为 WeKnora/知识库检索命中的原文 chunk（而非生成式回答）。"""
    kind = str(source_type or '').strip().lower()
    if kind in _KNOWLEDGE_CHUNK_SOURCE_TYPES:
        return True
    blob = f'{source} {source_type}'.lower()
    if any(hint.lower() in blob for hint in _KNOWLEDGE_SOURCE_HINTS):
        return True
    return bool(re.search(r'(?<![a-z])kb(?![a-z])', blob))


def fact_covers_metrics(fact: dict, metrics: list[str]) -> bool:
    """兼容旧调用：事实是否命中该问题的任一具体维度槽（功能存在类不算）。"""
    if fact_is_invalid(fact):
        return False
    if str(fact.get('relevance') or '') not in ('有效证据', '辅助证据', ''):
        return False
    text = _fact_text(fact)
    usb_only = 'USB' in text.upper() or '非动力电池' in text
    if usb_only and any(metric in ('快充', '充电') for metric in metrics):
        return False
    return any(test(text) for _slot_id, _label, test in question_slots(metrics))


def looks_like_kb_noise(text: str, entities: list[str], metric_keywords: tuple[str, ...] = POWERTRAIN_KEYWORDS) -> bool:
    """知识库噪声判定：既没有研究对象，也没有本板块指标，视为噪声。"""
    text = str(text or '')
    has_entity = any(entity_present(item, text) for item in entities if item)
    has_metric = any(key in text for key in metric_keywords)
    return not (has_entity and has_metric)


_METRIC_RECOVERY_KEYS = ('续航', '电池能量', '耗电', '能耗', '整备质量',
                         '快充', '充电', '功率', '扭矩', '电机')


def _clean(text: str) -> str:
    return str(text or '').replace('\\"', '"').replace('\\n', '\n').strip()


def _squash(text: str) -> str:
    return re.sub(r'\s+', '', str(text or ''))


def _numbers(text: str) -> list[str]:
    found: list[str] = []
    for match in re.finditer(r'(?<![A-Za-z0-9])(\d+(?:\.\d+)?)', str(text or '')):
        value = match.group(1)
        if re.fullmatch(r'20\d{2}', value):
            continue
        if value not in found:
            found.append(value)
    return found


def _car_id(source: str) -> str:
    match = re.search(r'car_id\s*=\s*(\d+)', str(source or ''))
    return match.group(1) if match else ''


def _trim_tokens(claim: str) -> list[str]:
    text = str(claim or '')
    tokens: list[str] = []
    for match in re.finditer(r'\d{3}\s*(?:KM)?\s*([\u4e00-\u9fa5+A-Za-z]{2,8}(?:版|型))', text):
        token = _squash(match.group(0))
        if token not in tokens:
            tokens.append(token)
    for match in re.finditer(r'(\d{3})\s*KM', text):
        if match.group(1) not in tokens:
            tokens.append(match.group(1))
    return tokens[:3]


def _receipt_items(text: str) -> list[dict]:
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return []
    if isinstance(data, dict) and isinstance(data.get('items'), list):
        return [item for item in data['items'] if isinstance(item, dict)]
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _receipt_car_id(text: str) -> str:
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return ''
    return str((data or {}).get('car_id') or '') if isinstance(data, dict) else ''


def _raw_item_segment(text: str, pz_name: str, pz_value: str) -> tuple[str, int]:
    for name_prefix in ('"pz_name": ', '"pz_name":'):
        needle = name_prefix + json.dumps(pz_name, ensure_ascii=False)
        start = text.find(needle)
        while start != -1:
            window = text[start:start + 800]
            for value_prefix in ('"pz_value": ', '"pz_value":'):
                value_needle = value_prefix + json.dumps(pz_value, ensure_ascii=False)
                offset = window.find(value_needle)
                if offset != -1:
                    end = offset + len(value_needle)
                    return window[:end], start
            start = text.find(needle, start + 1)
    return '', -1


def _record_for_quote(text: str, quote: str) -> int | None:
    for index, item in enumerate(_receipt_items(text)):
        if quote in json.dumps(item, ensure_ascii=False):
            return index
    return None


def recover_from_receipts(*, claim: str, quote: str = '', metric: str = '',
                          value: str = '', object_name: str = '', source: str = '',
                          texts: dict[str, str] | None = None) -> dict:
    """打回后定向回原文：先找模型原摘录，再按结论里的指标/数值截取逐字句。

    返回的 quote 一定是来源回执里的连续原文；找不到时给出最近回执与记录位置。
    """
    receipts = texts or {}
    car_id = _car_id(source)
    clean_quote = _clean(quote)
    keys = [key for key in _METRIC_RECOVERY_KEYS if key in f'{metric} {claim}']
    trims = _trim_tokens(claim)
    years = re.findall(r'(20\d{2})\s*款', str(claim or ''))
    if value:
        claim_numbers = _numbers(value)
    else:
        claim_numbers = []
        for key in keys:
            position = str(claim or '').find(key)
            if position != -1:
                claim_numbers = _numbers(str(claim)[position:position + 30])
                if claim_numbers:
                    break
        if not claim_numbers:
            trim_numbers = set(re.findall(r'\d{3}', ' '.join(trims)))
            claim_numbers = [number for number in _numbers(claim)
                             if number not in trim_numbers]
    best: dict | None = None

    def usable(name: str, text: str) -> bool:
        if car_id:
            found = _receipt_car_id(text)
            if found and found != car_id:
                return False
        return True

    if clean_quote and len(clean_quote) >= 8:
        for name, text in receipts.items():
            if not usable(name, text):
                continue
            if clean_quote in text or clean_quote in _clean(text):
                return {'found': True, 'mode': 'quote', 'receipt': name,
                        'record': _record_for_quote(text, clean_quote),
                        'quote': clean_quote, 'reason': ''}

    for name, text in receipts.items():
        if not usable(name, text):
            continue
        for index, item in enumerate(_receipt_items(text)):
            type_name = str(item.get('type_name') or '')
            model_name = str(item.get('model_name') or '')
            if object_name and not entity_present(object_name, type_name + model_name):
                continue
            if trims and not all(token in _squash(type_name) for token in trims):
                continue
            if years and not any(year in type_name for year in years):
                continue
            pz_name = str(item.get('pz_name') or '')
            pz_value = str(item.get('pz_value') or '')
            if keys and not any(key in pz_name for key in keys):
                continue
            if ('快充' in f'{metric}{claim}' or '充电' in f'{metric}{claim}') and (
                    'USB' in pz_name.upper() or '非动力电池' in claim):
                if best is None:
                    best = {'receipt': name, 'record': index,
                            'snippet': f'{pz_name}={pz_value}'[:200],
                            'why': '记录属于USB充电，不是动力电池快充'}
                continue
            value_ok = False
            if value:
                if '-' in str(value):
                    value_ok = str(value) in pz_value
                else:
                    value_ok = value in pz_value or any(
                        number in _numbers(pz_value) for number in _numbers(value))
            elif claim_numbers:
                value_ok = any(number in _numbers(pz_value) for number in claim_numbers)
            if not value_ok:
                if best is None:
                    best = {'receipt': name, 'record': index,
                            'snippet': f'{pz_name}={pz_value}'[:200],
                            'why': '有同款型/同指标记录但数值不匹配'}
                continue
            segment, _start = _raw_item_segment(text, pz_name, pz_value)
            if segment:
                return {'found': True, 'mode': 'claim', 'receipt': name,
                        'record': index, 'quote': segment, 'reason': ''}
            if best is None:
                best = {'receipt': name, 'record': index,
                        'snippet': f'{pz_name}={pz_value}'[:200],
                        'why': '命中记录但无法截取连续原文'}
    if best is None:
        for name, text in receipts.items():
            if not usable(name, text):
                continue
            lines = str(text or '').splitlines()
            for line_no, line in enumerate(lines):
                if keys and any(key in line for key in keys):
                    best = {'receipt': name, 'record': line_no,
                            'snippet': line.strip()[:200], 'why': '有指标行但无逐字数值支撑'}
                    break
            if best is not None:
                break
    return {'found': False, 'mode': '', 'receipt': (best or {}).get('receipt', ''),
            'record': (best or {}).get('record'), 'quote': '',
            'best': best, 'reason': '原文中无逐字支撑'}


@dataclass
class EvidencePack:
    board: str
    research_object: str
    questions: list[dict] = field(default_factory=list)
    facts: list[dict] = field(default_factory=list)
    inferences: list[dict] = field(default_factory=list)
    pending: list[dict] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    judgement: str = ''
    trace: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    recoveries: list[dict] = field(default_factory=list)
    switches: list[dict] = field(default_factory=list)
    _powertrains: set[str] = field(default_factory=set)

    def add_fact(self, fact: dict, *, year: str = '', powertrain: str = '',
                 trims: list[str] | None = None, scope_text: str = '') -> tuple[bool, str]:
        quote = str(fact.get('quote') or '').strip()
        source = str(fact.get('source') or '').strip()
        if fact_is_invalid(fact):
            self.rejected.append({**fact, 'reason': '空值参数（- / 未记录）不得作为有效证据'})
            return False, '空值参数不得作为事实'
        if len(quote) < 8:
            self.pending.append({**fact, 'reason': '摘录过短'})
            return False, '摘录必须至少 8 个字符'
        if not source:
            self.pending.append({**fact, 'reason': '缺少来源'})
            return False, '事实必须带来源'
        source_type = str(fact.get('source_type') or '')
        knowledge_chunk = is_knowledge_chunk(source, source_type)
        if is_clue_only_source(source, source_type):
            self.rejected.append({**fact, 'reason':
                                  '门户生成式回答（问资料/智能体助手）只作线索导航，不进证据包'})
            return False, '生成式回答只能作线索'
        if any(item.get('quote') == quote and item.get('source') == source for item in self.facts):
            return True, 'duplicate'
        source_kind = str(fact.get('source_kind') or '').strip()
        if not source_kind:
            blob = f'{source} {source_type} {quote}'
            if ('pz_name' in quote or 'car_id' in source or '款型配置' in source
                    or source_type in ('structured', 'miit')):
                source_kind = 'structured'
            elif re.search(r'https?://', source) or source_type in ('search_summary', 'web_page'):
                source_kind = 'web'
            elif knowledge_chunk:
                source_kind = 'knowledge'
            else:
                source_kind = 'unknown'
        url = str(fact.get('url') or '')
        if source_kind == 'web' and not (url or re.search(r'https?://', source)):
            self.pending.append({**fact, 'reason': '联网事实缺少出处 URL'})
            return False, '联网事实必须带回 URL'
        if source_kind == 'web':
            anchor_years: set[str] = set()
            for item in self.facts:
                if item.get('source_kind') == 'structured':
                    anchor_years.update(re.findall(
                        r'(20\d{2})\s*款', f"{item.get('claim', '')} {item.get('quote', '')}"))
            fact_years = set(re.findall(
                r'(20\d{2})\s*款', f"{quote} {fact.get('claim', '')}"))
            if anchor_years and fact_years and not (fact_years & anchor_years):
                self.pending.append({**fact, 'reason': '年款与结构化库不一致'})
                return False, '联网事实年款与结构化库不一致'
        detected = detect_powertrain(scope_text or quote)
        if detected != '未声明':
            if self._powertrains and detected not in self._powertrains:
                self.conflicts.append({**fact, 'problems': [
                    f'同一对象出现多种动力形式：已有 {"、".join(sorted(self._powertrains))}，本条为 {detected}',
                ]})
                return False, '动力形式混入'
            self._powertrains.add(detected)
        problems = validate_entity_scope(
            target=self.research_object, year=year, powertrain=powertrain,
            trims=trims, text=scope_text or quote,
        )
        if problems:
            self.conflicts.append({**fact, 'problems': problems})
            return False, '；'.join(problems)
        published = str(fact.get('published_at') or '')
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', published):
            if source_kind in ('web', 'structured') or knowledge_chunk:
                # 联网摘要、结构化库与知识库原文 chunk 常无发布时间：
                # 留空，不臆造日期，也不因缺日期丢弃；知识库 chunk 仍按四级评定，不默认降级。
                published = ''
            else:
                self.pending.append({**fact, 'reason': '缺少来源发布日期'})
                return False, '来源日期缺失，按待验证处理'
        if published and published > date.today().isoformat():
            self.pending.append({**fact, 'reason': '发布日期晚于今天'})
            return False, '发布日期异常'
        relevance = str(fact.get('relevance') or '').strip()
        if relevance == '无效证据':
            self.rejected.append({**fact, 'reason': '四级评定：无效证据'})
            return False, '无效证据不进入证据包'
        if relevance == '待验证线索':
            self.pending.append({**fact, 'reason': '四级评定：待验证线索'})
            return False, '待验证线索不进入事实'
        if relevance not in ('有效证据', '辅助证据'):
            relevance = ''
        if not relevance:
            if source_kind == 'web':
                official = any(domain in url for domain in (
                    'leapmotor.cn', 'byd.com', 'geely.com', 'autohome.com.cn/config'))
                relevance = '有效证据' if (official and published) else '辅助证据'
            elif knowledge_chunk:
                # WeKnora 原文 chunk 与其它原文证据同级参与四级评定，不默认压成辅助级。
                relevance = '有效证据'
            else:
                relevance = '有效证据' if published else '辅助证据'
        # 配置表规则（2026-12 用户拍板）：官方 spec/series 参数页上，款型列逐列对齐、
        # 同页多款型交叉一致、带 URL 和款型标识的值可评有效级，不再因缺发布日期压辅助。
        # 四条缺一条就仍按上面的常规分级（辅助）。
        from utils.benchmark_config_pages import CONFIG_PAGE_PATTERN
        config_ok = (
            bool(CONFIG_PAGE_PATTERN.search(url or source))
            and bool(fact.get('config_verified'))
            and int(fact.get('config_cross_trim') or 0) >= 2
            and bool(str(fact.get('trim_label') or '').strip())
            and bool(url or re.search(r'https?://', source))
        )
        if config_ok:
            relevance = '有效证据'
        claim_text = str(fact.get('claim') or quote)
        # 只有“快充时间”没有 30%-80% 区间：不能当 30-80 结论，降为辅助并注明口径。
        condition = str(fact.get('condition') or '')
        if ('快充时间' in f"{fact.get('metric') or ''}{claim_text}") \
                and not _SOC_30_80.search(f"{claim_text} {quote}"):
            relevance = '辅助证据' if relevance == '有效证据' else relevance
            condition = condition or '未注明 30%-80% 区间（疑为 10%-97% 口径）'
        metric_value = str(fact.get('metric') or '')
        measure_basis = str(fact.get('measure_basis') or '')
        if metric_value in CONSUMPTION_METRICS and not measure_basis:
            if source_kind == 'structured':
                measure_basis = CONSUMPTION_BASIS_DECLARED
            elif 'CLTC' in f'{claim_text} {quote}'.upper():
                measure_basis = CONSUMPTION_BASIS_CLTC
        self.facts.append({
            'condition': condition,
            'claim': claim_text[:300],
            'quote': quote[:250],
            'source': source,
            'source_type': source_type,
            'source_kind': source_kind,
            'relevance': relevance,
            'url': url or (source if source_kind == 'web' else ''),
            'published_at': published,
            'data_time': str(fact.get('data_time') or ''),
            'metric': metric_value,
            'value': str(fact.get('value') or ''),
            'unit': str(fact.get('unit') or ''),
            'measure_basis': measure_basis,
            'receipt': str(fact.get('receipt') or ''),
            'trim_label': str(fact.get('trim_label') or ''),
        })
        return True, 'ok'

    def add_inference(self, claim: str, *, basis: list[str] | None = None) -> None:
        claim = str(claim or '').strip()
        if claim:
            self.inferences.append({'claim': claim[:300], 'basis': basis or []})

    def add_pending(self, question: str, reason: str) -> None:
        self.pending.append({'question': str(question)[:300], 'reason': str(reason)[:200]})

    def coverage(self) -> list[dict]:
        """逐问题按维度槽判定：covered / partial / uncovered，部分填充单独记录。"""
        rows = []
        for question in self.questions:
            metrics = [str(item) for item in question.get('metrics', []) if str(item)]
            result = question_coverage(self.facts, metrics)
            rows.append({
                'question': question.get('question', ''),
                **{key: result[key] for key in (
                    'covered', 'status', 'slots', 'slot_detail', 'missing',
                    'partial_slots', 'filled_slots', 'total_slots', 'functional_facts')},
                'evidence': [item.get('receipt') or item.get('source')
                             for item in result.get('slot_detail', {}).values()][:3],
            })
        return rows

    @property
    def unanswered(self) -> list[dict]:
        # partial 仍算未覆盖（要补证），但在台账里保留 status 供显式展示。
        return [row for row in self.coverage() if row.get('status') != 'covered']

    def to_dict(self) -> dict[str, Any]:
        return {
            'board': self.board,
            'research_object': self.research_object,
            'questions': self.questions,
            'facts': self.facts,
            'inferences': self.inferences,
            'pending': self.pending,
            'conflicts': self.conflicts,
            'coverage': self.coverage(),
            'unanswered': self.unanswered,
            'judgement': self.judgement,
            'trace': self.trace,
            'rejected': self.rejected,
            'recoveries': self.recoveries,
            'switches': self.switches,
        }


def pack_from_trace(board: str, research_object: str, questions: list[dict],
                    trace: list[dict], *, year: str = '', powertrain: str = '',
                    trims: list[str] | None = None) -> EvidencePack:
    """把节点内 ReAct 轨迹整理成证据包（轨迹里已含模型抽取的事实）。"""
    pack = EvidencePack(board=board, research_object=research_object, questions=questions)
    for step in trace:
        for fact in step.get('facts') or []:
            pack.add_fact(fact, year=year, powertrain=powertrain, trims=trims)
        for inference in step.get('inferences') or []:
            pack.add_inference(str(inference))
        for gap in step.get('gaps') or []:
            pack.add_pending(str(gap), '模型在节点内标记未解决')
    return pack
