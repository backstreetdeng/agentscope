# -*- coding: utf-8 -*-
"""系数唯一真值源硬门（2026-11-26）。

唯一真值源：`external_data.exo_event_multiplier` / `exo_event_coefficient`，
当前生效版本写在 `config/coefficient_source.json` 的 `active_version`。

预测侧所有读系数的地方都必须先过这里：
    version == active_version
    usable in ('yes', 'conditional')
其余行一律跳过，并把 (表名, 行 id, 原因) 记进 meta。分组互斥规则在通过本门之后才生效，
本模块不参与、不改写它们。
"""
from __future__ import annotations

import json
import os
from datetime import datetime

import pandas as pd

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE, "config", "coefficient_source.json")

PASS_USABLE = ("yes", "conditional")


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def active_version(cfg=None):
    return (cfg or load_config())["active_version"]


def _s(value):
    if value is None:
        return ""
    if isinstance(value, float) and pd.isna(value):
        return ""
    return str(value).strip()


def row_id(row, table):
    """行 id：优先库内自增 id，没有则用业务主键（离线快照无 id 列）。"""
    rid = _s(row.get("multiplier_id")) or _s(row.get("coeff_id"))
    if rid:
        return rid
    if "effective_month" in row:
        key = (row.get("event_id"), row.get("scope"), row.get("effective_month"), row.get("version"))
    else:
        key = (row.get("event_id"), row.get("scope"), row.get("method"), row.get("version"))
    return "|".join(_s(k) for k in key)


def check_row(row, active):
    """返回 (是否通过, 跳过原因)。只判 version 与 usable 两条。"""
    version = _s(row.get("version"))
    if not version:
        return False, "缺少 version 值：不是唯一真值源导出的行"
    if version != active:
        return False, "version=%s 不等于当前生效版本 %s" % (version, active)
    usable = _s(row.get("usable")).lower()
    if not usable:
        return False, "缺少 usable 判定"
    if usable not in PASS_USABLE:
        return False, "usable=%s 不在 (yes,conditional)" % usable
    return True, ""


def _skip_entry(row, table, reason):
    return {
        "table": table,
        "row_id": row_id(row, table),
        "event_id": _s(row.get("event_id")),
        "version": _s(row.get("version")),
        "usable": _s(row.get("usable")),
        "reason": reason,
    }


def gate_dicts(rows, table, active):
    """list[dict] 行过滤，返回 (通过行, 跳过明细)。"""
    passed, skipped = [], []
    for row in rows:
        ok, reason = check_row(row, active)
        if ok:
            passed.append(row)
        else:
            skipped.append(_skip_entry(row, table, reason))
    return passed, skipped


def gate_frame(frame, table, active):
    """DataFrame 行过滤，返回 (通过行, 跳过明细)。缺列时整表拦截（fail-closed）。"""
    missing = [c for c in ("version", "usable") if c not in frame.columns]
    if missing:
        reason = "缺少列 %s：不是唯一真值源导出" % ",".join(missing)
        skipped = [_skip_entry(row, table, reason) for _, row in frame.iterrows()]
        return frame.iloc[0:0].copy(), skipped

    keep, skipped = [], []
    for _, row in frame.iterrows():
        ok, reason = check_row(row, active)
        if ok:
            keep.append(True)
        else:
            keep.append(False)
            skipped.append(_skip_entry(row, table, reason))
    return frame.loc[keep].copy(), skipped


def write_gate_meta(path, table, active, total_rows, skipped):
    meta = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "table": table,
        "active_version": active,
        "total_rows": int(total_rows),
        "passed_rows": int(total_rows) - len(skipped),
        "skipped_count": len(skipped),
        "skipped": skipped,
    }
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return meta


def read_events_csv(path):
    """读自动导出的 events.csv：首行是「自动生成，勿手改」注释，按 # 跳过。"""
    return pd.read_csv(path, encoding="utf-8-sig", comment="#")
