# -*- coding: utf-8 -*-
"""W4：L2 事件修正引擎（机械聚合，可审计）。
规则：事件系数只作用于动力分量，随后 total = 各分量之和（保持恒等式）。
每个修正记录 (ym, powertrain, event_id, factor)，供 explain 输出修正链。
"""
import pandas as pd

COMPONENTS = ["bev", "phev", "hev", "ice"]
SCOPE_MAP = {
    "all": ["bev", "phev", "hev", "ice"],
    "nev": ["bev", "phev"],
    "bev": ["bev"], "phev": ["phev"], "hev": ["hev"], "ice": ["ice"],
}


def load_events(path):
    return pd.read_csv(path)


def is_reviewed(events):
    """只有 evidence_url 非空的事件才视为已评审。"""
    if "evidence_url" not in events.columns:
        return pd.Series(False, index=events.index)
    return events["evidence_url"].fillna("").astype(str).str.strip().ne("")


def apply_events(forecast, events, scenario="base", include_unreviewed=False):
    """forecast: DataFrame(index=ym, MultiIndex[col,q])；返回(修正后, 修正链)。

    默认跳过 unreviewed 事件（来源为空），保证 base P50 不建立在未评审系数上；
    显式 what-if（events_override）可传入 include_unreviewed=True。
    """
    out = forecast.copy()
    log = []
    reviewed = is_reviewed(events)
    skipped = []
    col_key = "mult_%s" % scenario
    for index, ev in events.iterrows():
        if not include_unreviewed and not bool(reviewed.loc[index]):
            skipped.append(str(ev["event_id"]))
            continue
        factor = float(ev[col_key])
        scope = SCOPE_MAP.get(ev["scope"], [])
        for ym in out.index:
            if ev["date_start"] <= ym <= ev["date_end"]:
                for c in scope:
                    for q in out.columns.get_level_values(1).unique():
                        out.loc[ym, (c, q)] *= factor
                    log.append({"ym": ym, "powertrain": c,
                                "event_id": ev["event_id"], "factor": factor})
    for ym in out.index:
        for q in out.columns.get_level_values(1).unique():
            out.loc[ym, ("total", q)] = sum(out.loc[ym, (c, q)] for c in COMPONENTS)
    frame = pd.DataFrame(log)
    frame.attrs["skipped_unreviewed"] = skipped
    frame.attrs["include_unreviewed"] = include_unreviewed
    return out, frame
