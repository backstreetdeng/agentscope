# -*- coding: utf-8 -*-
"""从唯一真值源导出 data/events.csv（自动生成，勿手改）。

源表：`external_data.exo_event_multiplier`（全部 version，由预测侧读入口再按
`config/coefficient_source.json` 的 active_version 过滤）。
库不可达时用离线快照 `multiplier_snapshot.csv`，字段与库内一致（无自增 id 与 id 列时
按业务主键生成行 id）。

用法：
    python events/export_events.py                 # 自动：优先连库，失败回落快照
    python events/export_events.py --source snapshot
    python events/export_events.py --source db
    python events/export_events.py --from 某.csv --out 某events.csv   # 测试用

evidence_url / doc_no 来自政策库 external_data.policy_document：按
`config/evidence_map.json` 登记的 event_id -> url_key 解析原文链接与文号。
未登记的事件证据留空，保持 unreviewed、不参与情景（报告里须单列「无政策出处」）。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from events.coefficient_source import load_config, row_id  # noqa: E402

COLLECT = os.path.join(BASE, "share-files", "tasks", "CHRONOS-009", "collect")

COLS = ["event_id", "event_type", "date_start", "date_end", "scope",
        "mult_base", "mult_bull", "mult_bear", "policy_tier", "overlap_group", "is_primary",
        "in_forecast_window",
        "evidence_url", "doc_no", "note",
        "source_name", "source_url", "source_status",
        "version", "usable", "table_name", "row_id"]

# 预测窗口 = 数据截止月之后 12 个月（与 run_forecast.DEFAULT_HORIZON_MONTHS 一致）
FORECAST_HORIZON_MONTHS = 12

# 证据台账：event_id -> 政策库 url_key（政策库 external_data.policy_document）
# 只登记有原文出处的事件；未登记的事件 evidence_url 留空，保持 unreviewed、不参与情景。
EVIDENCE_MAP_PATH = os.path.join(BASE, "config", "evidence_map.json")

# 真值源口径 -> 生产事件口径（adjust.SCOPE_MAP 只有 all/nev/bev/phev/hev/ice）
SCOPE_MAP = {"total": "all", "nev_level": "nev"}

QUERY_COLS = ["event_id", "scope", "effective_month", "base", "bull", "bear",
              "usable", "provenance", "basis", "forward_applicable", "note", "version",
              "overlap_group", "policy_tier", "is_primary", "overlap_note"]


def rows_from_db(table):
    sys.path.insert(0, COLLECT)
    from load_exo import connect  # 复用 CHRONOS-009 的连接与 .env 读取
    conn = connect()
    conn.set_session(readonly=True)
    cur = conn.cursor()
    cur.execute("select %s from %s order by event_id, scope, effective_month, version"
                % (",".join(QUERY_COLS), table))
    rows = [dict(zip(QUERY_COLS, r)) for r in cur.fetchall()]
    cur.close()
    conn.close()
    return rows


def rows_from_csv(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def load_evidence_map(path=EVIDENCE_MAP_PATH):
    """读取证据台账：{event_id: {"url_key": ...}}；文件缺失按空表处理。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except OSError:
        return {}
    except ValueError as exc:
        raise ValueError("证据台账 %s 不是合法 JSON: %s" % (path, exc))
    return data.get("events") or {}


def resolve_evidence(mapping):
    """按 url_key 从政策库取 url 与文号；库不可达直接报错，不静默降级成无出处。"""
    keys = [v.get("url_key") for v in mapping.values() if v.get("url_key")]
    if not keys:
        return {}
    sys.path.insert(0, COLLECT)
    from load_exo import connect  # 复用 CHRONOS-009 的连接与 .env 读取

    conn = connect()
    try:
        conn.set_session(readonly=True)
        cur = conn.cursor()
        cur.execute("select url_key, url, doc_no, title, publish_date, issuer "
                    "from external_data.policy_document where url_key = any(%s)", (keys,))
        rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()
    found = {}
    for key, url, doc_no, title, published, issuer in rows:
        found[key] = {"evidence_url": url, "doc_no": doc_no or "",
                      "policy_title": title or "", "issuer": issuer or "",
                      "publish_date": str(published) if published else ""}
    missing = [k for k in keys if k not in found]
    if missing:
        raise ValueError("政策库中找不到 evidence_map 登记的 url_key: %s" % missing)
    return {event_id: found[v["url_key"]] for event_id, v in mapping.items() if v.get("url_key")}


def next_ym(ym):
    y, m = int(str(ym)[:4]), int(str(ym)[5:7])
    return "%04d-%02d" % (y + 1, 1) if m == 12 else "%04d-%02d" % (y, m + 1)


def forecast_window(data_csv=None):
    """数据截止月之后 12 个月；读不到数据时返回 None（窗口标记留空）。"""
    path = data_csv or os.path.join(BASE, "data", "retail_monthly.csv")
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            months = [r[0].strip() for r in csv.reader(f) if r and r[0].strip().count("-") == 1]
    except OSError:
        return None
    months = [m for m in months if m[:4].isdigit()]
    if len(months) < 2:
        return None
    start = next_ym(months[-1])
    end = start
    for _ in range(FORECAST_HORIZON_MONTHS - 1):
        end = next_ym(end)
    return start, end


def to_event_rows(raw, table, evidence=None, window=None):
    evidence = evidence or {}
    out = []
    for r in raw:
        basis = (r.get("basis") or "").strip()
        note = (r.get("note") or "").strip()
        ym = str(r.get("effective_month") or "").strip()
        ev = evidence.get(r["event_id"]) or {}
        if window is None or not ym:
            in_window = ""
        else:
            in_window = "yes" if window[0] <= ym <= window[1] else "no"
        out.append({
            "event_id": r["event_id"],
            "event_type": r.get("provenance") or "",
            "date_start": ym,
            "date_end": ym,
            "scope": SCOPE_MAP.get(r["scope"], r["scope"]),
            "mult_base": r.get("base"),
            "mult_bull": r.get("bull"),
            "mult_bear": r.get("bear"),
            "policy_tier": r.get("policy_tier") or "",
            "overlap_group": r.get("overlap_group") or "",
            "is_primary": r.get("is_primary"),
            "in_forecast_window": in_window,
            "evidence_url": ev.get("evidence_url") or "",
            "doc_no": ev.get("doc_no") or "",
            "note": "｜".join(x for x in (basis, note) if x),
            "source_name": table,
            "source_url": "",
            "source_status": r.get("provenance") or "",
            "version": r.get("version") or "",
            "usable": r.get("usable") or "",
            "table_name": table,
            "row_id": row_id(r, table),
        })
    # 固定排序：同一份表内容无论来自库还是快照，导出字节一致
    out.sort(key=lambda r: (r["event_id"], r["scope"], r["date_start"], r["version"]))
    return out


def write_events_csv(path, rows, cfg):
    header = ("# 自动生成，勿手改。源表：%s；导出：forecast-engine/events/export_events.py；"
              "手改会在下次导出时被整表覆盖。当前生效版本：%s"
              % (cfg["source_table"], cfg["active_version"]))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(header + "\n")
        writer = csv.DictWriter(f, fieldnames=COLS)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in COLS})


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["auto", "db", "snapshot"], default="auto")
    ap.add_argument("--from", dest="from_csv", default=None, help="直接从指定 CSV 读（测试用）")
    ap.add_argument("--out", dest="out", default=None)
    args = ap.parse_args(argv)

    cfg = load_config()
    table = cfg["source_table"]
    out = args.out or os.path.join(BASE, cfg["events_csv"])

    if args.from_csv:
        raw = rows_from_csv(args.from_csv)
        origin = args.from_csv
    elif args.source == "snapshot":
        raw = rows_from_csv(os.path.join(BASE, cfg["snapshot_csv"]))
        origin = cfg["snapshot_csv"]
    else:
        try:
            raw = rows_from_db(table)
            origin = table
        except Exception as exc:  # 库不可达时回落离线快照，不静默改数
            if args.source == "db":
                raise
            raw = rows_from_csv(os.path.join(BASE, cfg["snapshot_csv"]))
            origin = "%s（库不可达回落：%s）" % (cfg["snapshot_csv"], exc.__class__.__name__)

    evidence_raw = load_evidence_map()
    try:
        evidence = resolve_evidence(evidence_raw)
    except Exception as exc:  # noqa: BLE001 - 离线导出允许无证据，但必须显式告警
        if args.source == "snapshot":
            print("警告：离线导出未能解析政策出处（%s），evidence_url 将留空" % exc)
            evidence = {}
        else:
            raise

    window = forecast_window()
    rows = to_event_rows(raw, table, evidence, window)
    write_events_csv(out, rows, cfg)

    versions = sorted({r["version"] for r in rows})
    with_ev = sum(1 for r in rows if r["evidence_url"])
    in_win = sum(1 for r in rows if r["in_forecast_window"] == "yes")
    print("导出源：%s" % origin)
    print("行数：%d；version：%s；当前生效版本：%s"
          % (len(rows), ",".join(versions) or "（空）", cfg["active_version"]))
    print("证据：%d/%d 行有政策原文（evidence_map 登记 %d 个事件）"
          % (with_ev, len(rows), len(evidence_raw)))
    print("窗口：%s ~ %s；窗内 %d 行 / 窗外 %d 行（窗外仅标记，不剔除）"
          % (window[0] if window else "未知", window[1] if window else "未知",
             in_win, len(rows) - in_win))
    print("输出：%s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
