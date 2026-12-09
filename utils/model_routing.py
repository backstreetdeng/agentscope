"""全项目统一模型路由：沿用请求选定的 provider，不跨端点自动升级。

用户选 678api（deepseek_flash）时，复杂任务也留在 678api；只有用户显式选择
直连（deepseek_pro）时才允许使用官方端点，复杂任务不会把 Flash 自动切到 Pro。
"""
from copy import deepcopy
import re

DEFAULT_PROVIDER='deepseek_flash'
COMPLEX_PROVIDER='deepseek_pro'
COMPLEX_PATTERN=re.compile(r'三情景|多情景|多因素|跨模块|联合分析|冲突核验|情景.*对比|对比.*情景|政策.*(?:组合|叠加)|复杂任务')


def complex_upgrade_enabled(config) -> bool:
    """显式开关：model_routing.allow_complex_upgrade，默认关闭。

    该开关只在用户已经选择直连（active_provider=deepseek_pro）时保留直连，
    不会把 678api 的 Flash 自动跨端点升级到官方 Pro。
    """
    routing = config.get('model_routing') or {}
    return bool(routing.get('allow_complex_upgrade', False))


def route_model(config, *, question='', complex_task=False, requested=None):
    result=deepcopy(config)
    routing=result.get('model_routing') or {}
    active=result.get('active_provider') or routing.get('default_provider') or DEFAULT_PROVIDER
    if requested:
        provider=requested
    elif active == COMPLEX_PROVIDER and complex_upgrade_enabled(result) and (
            complex_task or COMPLEX_PATTERN.search(question)):
        # 已是直连时保持直连；不会从 678api 的 Flash 自动跨到官方端点。
        provider=COMPLEX_PROVIDER
    else:
        provider=active
    definition=result.get('providers',{}).get(provider)
    if not definition or definition.get('enabled') is False:
        raise ValueError('所选模型未配置或已停用：'+provider)
    result['active_provider']=provider
    return result
