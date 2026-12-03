# -*- coding: utf-8 -*-
"""三情景语义单点定义（引擎侧）。

2026-11-30 定位调整：三情景是「政策敏感性工具」，不是「政策预测」。
    - 乘数是假设值，由使用者给出，系统不自己拍；
    - 没有经核验（T1）系数时，三情景无差异，须明确告知“差异需由使用者指定假设”；
    - 使用者给了假设后，产出必须标注“假设推演，非预测输出”，并写清假设由谁指定、依据哪条政策原文。

展示层（integrations/forecast_labels.py）有同名常量，单测一致性由 tests 保证，避免两处漂移。
"""

SCENARIO_MODE = "policy_sensitivity"
SCENARIO_MODE_TEXT = "政策敏感性工具（不是政策预测）"
NO_VERIFIED_COEF_NOTE = "当前无经核验的政策系数，三情景同值（差异需由使用者指定假设）。"
ASSUMPTION_DISCLAIMER = "假设推演，非预测输出"
SCENARIO_KEYS = ("base", "bull", "bear")
SCENARIO_DEFINITIONS = {
    "base": "基准：政策按使用者设定（或已核验）的系数落地",
    "bull": "政策不落地（系数=1），是政策假设，不是乐观市场判断",
    "bear": "政策按更差系数落地",
}


def scenario_note(verified_coefficients, adjustments):
    """返回当前三情景的可信度说明。"""
    if not verified_coefficients or adjustments == 0:
        return NO_VERIFIED_COEF_NOTE
    return "情景差异由 %d 条已核验(T1)政策系数的 %d 条修正驱动。" % (
        verified_coefficients, adjustments)


def assumption_payload(specified_by, policy_reference, verified=False):
    """使用者给定假设时的标注载荷（随产出一起返回，不得省略）。"""
    return {
        "assumption_mode": "user_supplied",
        "disclaimer": ASSUMPTION_DISCLAIMER,
        "specified_by": specified_by,
        "policy_reference": policy_reference,
        "assumption_verified": bool(verified),
    }
