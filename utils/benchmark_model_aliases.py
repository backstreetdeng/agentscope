"""竞品对标车型规范名与各数据源别名的唯一映射表。

矩阵 ``models[].name`` 是规范名；销量、MIIT、口碑等数据源的车型写法不一致，
所有跨源查询必须先经本表转换，禁止拿短名直接做 ``LIKE`` 取数。
例如裸 ``N7`` 会同时命中日产N7、腾势N7、小米澎程N70，不得自动选中任何一条。

别名只做「精确归一化匹配」（去空格/连字符、拉丁字母大写）；模糊命中只能作为
候选返回给上游确认，不能静默选择。
"""
from __future__ import annotations

import re
from typing import Iterable

# canonical -> 各源已知写法。未列出的名字按原值处理，但仍只允许精确匹配。
MODEL_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "Ray7": {
        "xl": ("Ray7",),
        "detail": ("Ray7",),
        "all": ("Ray7", "埃安Ray7", "埃安 RAY7", "AION Ray7", "AION RAY7"),
    },
    "日产N7": {
        "xl": ("日产N7",),
        "detail": ("日产N7",),
        "all": ("日产N7",),
    },
    "eπ007": {
        "xl": ("eπ007",),
        # 上险明细表写作「东风eπ007」，不能靠短名模糊匹配。
        "detail": ("东风eπ007",),
        "all": ("eπ007", "东风eπ007"),
    },
    "海豹07": {
        "xl": ("海豹07",),
        "detail": ("海豹07",),
        "all": ("海豹07",),
    },
}


def compact_model(name: object) -> str:
    """车型名归一化：去空格/连字符并大写，用于精确等值比较。"""

    return re.sub(r"[\s\-]+", "", str(name or "")).upper()


def _alias_index() -> dict[str, str]:
    index: dict[str, str] = {}
    for canonical, groups in MODEL_ALIASES.items():
        index[compact_model(canonical)] = canonical
        for names in groups.values():
            for alias in names:
                index.setdefault(compact_model(alias), canonical)
    return index


_ALIAS_INDEX = _alias_index()


def canonical_model(name: object) -> str:
    """把任一已知写法归到规范名；未知名字原样返回（去首尾空白）。"""

    text = str(name or "").strip()
    if not text:
        return ""
    return _ALIAS_INDEX.get(compact_model(text), text)


def is_known_alias(name: object) -> bool:
    return compact_model(name) in _ALIAS_INDEX


def model_aliases(name: object, source: str = "all") -> tuple[str, ...]:
    """返回该车型在指定数据源的已知写法；未知车型只返回原值。"""

    text = str(name or "").strip()
    canonical = canonical_model(text)
    groups = MODEL_ALIASES.get(canonical)
    if not groups:
        return (text,) if text else ()
    names = list(groups.get(source) or groups.get("all") or ())
    if canonical not in names:
        names.insert(0, canonical)
    seen: list[str] = []
    for item in names:
        if item and item not in seen:
            seen.append(item)
    return tuple(seen)


def normalized_aliases(name: object, source: str = "all") -> list[str]:
    """返回归一化后的候选名，供 SQL ``= ANY(%s)`` 精确匹配。"""

    return sorted({compact_model(item) for item in model_aliases(name, source) if item})


def pick_exact_candidate(
    requested: object, candidates: Iterable[object],
) -> tuple[str | None, str, list[str]]:
    """只在候选里做精确归一化选择，绝不按包含关系自动取数。

    返回 ``(匹配名, 匹配方式, 全部候选)``；匹配方式为
    ``exact_normalized`` / ``ambiguous`` / ``none``。
    """

    pool = [str(item) for item in candidates or [] if str(item or "").strip()]
    norm = compact_model(requested)
    if not norm:
        return None, "none", pool
    exact = [item for item in pool if compact_model(item) == norm]
    if len(exact) == 1:
        return exact[0], "exact_normalized", pool
    if len(exact) > 1:
        return None, "ambiguous", exact
    return None, "none", pool
