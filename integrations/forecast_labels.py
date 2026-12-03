"""市场预测口径标签单点定义。

API、页面、回测与文档统一引用本模块，避免同一口径多处表述漂移。
只定义文本与状态常量，不读写数据、不依赖其他业务模块。
"""
from __future__ import annotations

FOUR_TYPES = '四类合计（不含燃料电池）'
NATIONAL = '31省份合计'
ALL_PROVINCES = NATIONAL
UNIT = '辆'
METRIC = '零售'
METRIC_DEFINITION = '零售=上险四类聚合'
PHEV_NOTE = '插混含增程'
MISSING_AS_ZERO = '已出现月份中缺失的省份和类别按零处理'

DATA_STATUS_SYNTHETIC = 'synthetic'
DATA_STATUS_REAL = 'real'

# 展示分档（D001，2026-11-18）：1~3 个月展示区间，4~12 个月只给 P50 点值。
INTERVAL_HORIZON_MONTHS = 3
INTERVAL_NOTE = ('1–3 个月提供 P10–P90 区间（月度回测覆盖率约 90%，可用）；'
                 '4–12 个月仅提供 P50 点值。')
ANNUAL_INTERVAL_NOTE = '年度区间未校准，暂不提供；年度预测仅展示 P50 点值。'

# 三情景语义（2026-11-30）：政策敏感性工具，不是政策预测。
# 规范文本在 forecast-engine/events/scenario_semantics.py，此处为展示层副本，单测保证一致。
SCENARIO_MODE = 'policy_sensitivity'
SCENARIO_MODE_TEXT = '政策敏感性工具（不是政策预测）'
NO_VERIFIED_COEF_NOTE = '当前无经核验的政策系数，三情景同值（差异需由使用者指定假设）。'
ASSUMPTION_DISCLAIMER = '假设推演，非预测输出'
SCENARIO_DEFINITIONS = {
    'base': '基准：政策按使用者设定（或已核验）的系数落地',
    'bull': '政策不落地（系数=1），是政策假设，不是乐观市场判断',
    'bear': '政策按更差系数落地',
}

STATUS_TEXT = {
    DATA_STATUS_SYNTHETIC: '模拟占位数据，仅供内部管道自检，禁止对外引用。',
    DATA_STATUS_REAL: '真实数据（分省×动力自2024-01起已接入业务提供明细）；模型精度尚未通过独立业务验收，禁止对外引用。',
}

SCOPE_NOTE = ('数据口径：%s量（%s），单位：%s；%s，%s。%s。'
              % (METRIC, METRIC_DEFINITION, UNIT, PHEV_NOTE, FOUR_TYPES, MISSING_AS_ZERO))
POWERTRAIN_NOTE = '%s；%s。' % (FOUR_TYPES, PHEV_NOTE)


def data_status(source):
    """按数据来源判定状态：模拟占位源与真实源分开，不按调用方猜测。"""
    text = str(source or '').upper()
    if 'SAMPLE' in text or 'PLACEHOLDER' in text:
        return DATA_STATUS_SYNTHETIC
    return DATA_STATUS_REAL


def status_text(status):
    return STATUS_TEXT.get(status, STATUS_TEXT[DATA_STATUS_REAL])


def interval_available(horizon):
    """按 D001：仅 1~3 个月的区间可展示。"""
    try:
        return 1 <= int(horizon) <= INTERVAL_HORIZON_MONTHS
    except (TypeError, ValueError):
        return False


def mask_interval(row, horizon):
    """统一裁剪展示区间：h<=3 保留 P10/P90，h>=4 只保留 P50 点值。"""
    if interval_available(horizon):
        return dict(row, interval_available=True)
    return dict(row, p10=None, p90=None, interval_available=False)


def as_dict():
    return {
        'four_types': FOUR_TYPES,
        'national': NATIONAL,
        'unit': UNIT,
        'metric': METRIC,
        'metric_definition': METRIC_DEFINITION,
        'phev_note': PHEV_NOTE,
        'missing_as_zero': MISSING_AS_ZERO,
        'scope_note': SCOPE_NOTE,
        'powertrain_note': POWERTRAIN_NOTE,
        'data_status_synthetic': DATA_STATUS_SYNTHETIC,
        'data_status_real': DATA_STATUS_REAL,
        'interval_horizon_months': INTERVAL_HORIZON_MONTHS,
        'interval_note': INTERVAL_NOTE,
        'annual_interval_note': ANNUAL_INTERVAL_NOTE,
        'scenario_mode': SCENARIO_MODE,
        'scenario_mode_text': SCENARIO_MODE_TEXT,
        'scenario_definitions': SCENARIO_DEFINITIONS,
        'no_verified_coef_note': NO_VERIFIED_COEF_NOTE,
        'assumption_disclaimer': ASSUMPTION_DISCLAIMER,
    }
