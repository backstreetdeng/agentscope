# -*- coding: utf-8 -*-
"""W4：L2 事件修正引擎（机械聚合，可审计）。
规则：事件系数只作用于动力分量，随后 total = 各分量之和（保持恒等式）。
每个修正记录 (ym, powertrain, event_id, factor)，供 explain 输出修正链。

分组互斥（自 CHRONOS-009 build_scenarios.py 的 P1 规则搬入生产链路）：
    R1 政策层级：同组 + 同月 + 口径重叠时 mandatory > subsidy > guidance > market 只取一条；
    R2 分量优先：同组同月，分量口径存在时总量口径让位（total 是分量之和）；
    同层级内：is_primary=true 优先，再按 event_id 字典序，保证结果确定。
口径重叠 = 受影响动力分量集合有交集；份额口径(nev_share)在互斥判定上按 NEV 分量参与，
否则同一政策的「水平量」与「份额」两种写法会被各算一次（双算）。

份额口径折算：nev_share 乘数不能当水平量直接乘。按 P1 标定的口径关系
    total = 1 + s·(nev_level − 1)，nev_share = nev_level / total
反解水平量乘数：m_level = m_share·(1 − s) / (1 − s·m_share)，
s 取该月该分位动作前的 NEV 份额（(bev+phev)/total），避免处理顺序依赖。
"""
import os

import pandas as pd

from events.coefficient_source import (
    BASE, gate_frame, load_config, read_events_csv, write_gate_meta,
)

COMPONENTS = ["bev", "phev", "hev", "ice"]
NEV_COMPONENTS = ["bev", "phev"]

SCOPE_MAP = {
    "all": COMPONENTS,
    "nev": NEV_COMPONENTS,
    "bev": ["bev"], "phev": ["phev"], "hev": ["hev"], "ice": ["ice"],
    "nev_share": NEV_COMPONENTS,   # 份额口径：作用对象仍是 NEV 分量，乘数需先折算
}
SHARE_SCOPE = "nev_share"

# 互斥判定用的受影响分量集合（份额口径按 NEV 分量参与，防止同一政策两种写法双算）
EXCLUSION_COMPONENTS = dict(SCOPE_MAP)

# 组内优先级：数字越小越强
TIER_RANK = {"mandatory": 1, "subsidy": 2, "guidance": 3, "market": 4}
# 分量级=0，总量级=1（total 是分量之和，必须让位）
GRANULARITY = {"all": 1, "total": 1, "log_total": 1}


def load_events(path, active_version=None):
    """预测侧唯一读系数入口：先过唯一真值源硬门，再交给事件修正。

    只放行 version == 当前生效版本 且 usable in (yes, conditional) 的行，
    其余跳过并写入 meta（表名、行 id、原因）；分组互斥规则在通过本门之后才生效。
    """
    cfg = load_config()
    active = active_version or cfg["active_version"]
    raw = read_events_csv(path)
    events, skipped = gate_frame(raw, "data/events.csv", active)
    write_gate_meta(os.path.join(BASE, cfg["gate_meta"]),
                    "data/events.csv", active, len(raw), skipped)
    return events.reset_index(drop=True)


def is_reviewed(events):
    """只有证据分级 T1 的事件才进模型。

    T1 = 链接可打开 + 原文有支撑句(quote) + 能复算(recalc)，三者齐一才算通过；
    仅有链接（T2）不算通过——“有出处”不等于“出处支持这个系数值”。
    缺 evidence_tier 列时一律按未通过处理（fail-closed），不再用 evidence_url 兜底。
    """
    if "evidence_tier" not in events.columns:
        return pd.Series(False, index=events.index)
    return events["evidence_tier"].fillna("").astype(str).str.strip().str.upper().eq("T1")


def _text(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).strip()


def _is_primary(ev):
    return _text(ev.get("is_primary")).lower() in ("true", "1", "yes")


def _rank(ev):
    """组内排序键：政策层级 -> 分量优先 -> 代表口径 -> event_id。"""
    return (TIER_RANK.get(_text(ev.get("policy_tier")), 9),
            GRANULARITY.get(ev["scope"], 0),
            0 if _is_primary(ev) else 1,
            _text(ev["event_id"]))


def _components(ev):
    scope = _text(ev["scope"])
    if scope not in SCOPE_MAP:
        raise ValueError(
            "未知 scope %r（事件 %s）：拒绝静默丢弃，请先在 adjust.SCOPE_MAP 登记口径与折算方式"
            % (scope, _text(ev.get("event_id"))))
    return SCOPE_MAP[scope]


def _exclusion_components(ev):
    return set(EXCLUSION_COMPONENTS[_text(ev["scope"])])


def select_month(rows):
    """同月内执行 R1/R2/is_primary 互斥，返回 (生效行, [(被互斥行, 压制它的行)])。"""
    chosen, excluded = [], []
    for ev in sorted(rows, key=_rank):
        comps = _exclusion_components(ev)
        clash = next((c for c in chosen
                      if _text(c.get("overlap_group")) == _text(ev.get("overlap_group"))
                      and comps & _exclusion_components(c)), None)
        if clash is not None:
            excluded.append((ev, clash))
        else:
            chosen.append(ev)
    return chosen, excluded


def _share_to_level(m_share, share):
    """份额乘数 -> 水平量乘数：m_level = m·(1−s)/(1−s·m)。"""
    denom = 1.0 - share * m_share
    if denom <= 1e-6:
        raise ValueError("NEV 份额折算失败：s=%.4f, m_share=%.4f 使分母非正" % (share, m_share))
    return m_share * (1.0 - share) / denom


def apply_events(forecast, events, scenario="base", include_unreviewed=False):
    """forecast: DataFrame(index=ym, MultiIndex[col,q])；返回(修正后, 修正链)。

    默认跳过 unreviewed 事件（来源为空），保证 base P50 不建立在未评审系数上；
    显式 what-if（events_override）可传入 include_unreviewed=True。
    """
    out = forecast.copy()
    log = []
    excluded_log = []
    reviewed = is_reviewed(events)
    skipped = []
    col_key = "mult_%s" % scenario
    qs = out.columns.get_level_values(1).unique()

    usable = []
    for index, ev in events.iterrows():
        if not include_unreviewed and not bool(reviewed.loc[index]):
            skipped.append(str(ev["event_id"]))
            continue
        _components(ev)  # fail-loud：未知 scope 直接报错
        usable.append(ev)

    for ym in out.index:
        month_rows = [ev for ev in usable
                      if _text(ev["date_start"]) <= ym <= _text(ev["date_end"])]
        if not month_rows:
            continue
        chosen, excluded = select_month(month_rows)
        for ev, clash in excluded:
            excluded_log.append({
                "ym": ym, "event_id": _text(ev["event_id"]), "scope": _text(ev["scope"]),
                "suppressed_by": _text(clash["event_id"]),
                "suppressed_by_scope": _text(clash["scope"]),
                "overlap_group": _text(ev.get("overlap_group"))})
        if not chosen:
            continue
        # 份额口径用动作前的原始预测算 s，避免同月多事件的处理顺序依赖
        base_share = {}
        if any(_text(ev["scope"]) == SHARE_SCOPE for ev in chosen):
            for q in qs:
                total0 = float(forecast.loc[ym, ("total", q)])
                nev0 = float(forecast.loc[ym, ("bev", q)]) + float(forecast.loc[ym, ("phev", q)])
                base_share[q] = nev0 / total0 if total0 else 0.0
        for ev in chosen:
            scope = _text(ev["scope"])
            comps = sorted(SCOPE_MAP[scope])
            factors = {}
            for q in qs:
                factor = float(ev[col_key])
                if scope == SHARE_SCOPE:
                    factor = _share_to_level(factor, base_share[q])
                factors[q] = factor
            for c in comps:
                for q in qs:
                    out.loc[ym, (c, q)] *= factors[q]
            distinct = {round(v, 12) for v in factors.values()}
            if len(distinct) == 1:
                log.append({"ym": ym, "powertrain": scope, "event_id": _text(ev["event_id"]),
                            "factor": factors[qs[0]], "is_primary": _is_primary(ev)})
            else:
                for q in qs:
                    log.append({"ym": ym, "powertrain": scope, "event_id": _text(ev["event_id"]),
                                "quantile": q, "factor": factors[q],
                                "is_primary": _is_primary(ev)})

    for ym in out.index:
        for q in qs:
            out.loc[ym, ("total", q)] = sum(out.loc[ym, (c, q)] for c in COMPONENTS)

    frame = pd.DataFrame(log)
    frame.attrs["skipped_unreviewed"] = skipped
    frame.attrs["include_unreviewed"] = include_unreviewed
    frame.attrs["excluded"] = excluded_log
    return out, frame
