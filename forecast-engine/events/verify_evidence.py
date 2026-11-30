# -*- coding: utf-8 -*-
"""证据分级自检：抽查行级证据，重开链接找 quote，找不到就自动降级。

用法：
    python events/verify_evidence.py                        # 抽查 10 行（默认）
    python events/verify_evidence.py --sample 10 --include-t2
    python events/verify_evidence.py --no-write             # 只报告，不改台账

判定（门必须可证伪）：
    T1 复核通过 = 链接 200 且不是首页 + 原文能找到 quote 逐字命中 + recalc 非空；
    任一项不满足 -> 自动降级 T2（链接打不开/跳首页则 T3），写回台账并留审计日志。
审计日志：temp/evidence_audit_YYYYMMDD.jsonl（逐行可追溯）。
"""
import argparse
import csv
import datetime as dt
import json
import os
import random
import re
import sys
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEDGER = os.path.join(BASE_DIR, "config", "evidence_review.json")
EVENTS_CSV = os.path.join(BASE_DIR, "data", "events.csv")
AUDIT_DIR = os.path.join(BASE_DIR, "temp")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}


def load_ledger(path=LEDGER):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_event_rows(path=EVENTS_CSV):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(line for line in f if not line.startswith("#"))]


def fetch(url, timeout=20):
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            status = r.status
            final = r.geturl()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    text = ""
    for enc in ("utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    m = re.search(r"<title>(.*?)</title>", text, re.S | re.I)
    title = re.sub(r"\s+", "", m.group(1)) if m else ""
    path = re.sub(r"^https?://[^/]+", "", final or "")
    return {"ok": status == 200 and len(raw) > 500 and path not in ("", "/"),
            "status": status, "final_url": final, "bytes": len(raw),
            "title": title[:60], "text": text}


def normalize(text):
    return re.sub(r"\s+", "", text or "")


def judge(entry, got):
    """返回 (tier_after, verdict, quote_found)。"""
    if not entry.get("evidence_url"):
        return "T4", "无链接", None
    if not got.get("ok"):
        return "T3", "链接不可用/跳首页：%s" % (got.get("error") or got.get("status")), False
    quote = normalize(entry.get("quote"))
    if not quote:
        return "T2", "无 quote 可比对，最高只能 T2", None
    if quote not in normalize(got.get("text")):
        return "T2", "原文中找不到 quote，降级", False
    if not (entry.get("recalc") or "").strip():
        return "T2", "缺 recalc，降级", True
    return "T1", "T1 复核通过", True


def main(argv=None):
    ap = argparse.ArgumentParser(description="证据分级抽查（可证伪）")
    ap.add_argument("--sample", type=int, default=10)
    ap.add_argument("--include-t2", action="store_true", help="样本不足时连带审计 T2 行")
    ap.add_argument("--no-write", action="store_true")
    args = ap.parse_args(argv)

    data = load_ledger()
    events = data.get("events") or {}
    rows = [r for r in load_event_rows() if (r.get("evidence_url") or "").strip()]
    if not args.include_t2:
        rows = [r for r in rows if (r.get("evidence_tier") or "").upper() == "T1"]

    if not rows:
        print("[SIGNAL] 无可抽查：T1 池为空（当前无已核验系数），本周没有可复核的条目。")
        print("         这不是静默跳过：门在起作用，请把这条信号转给评审负责人。")
        return 0

    rnd = random.Random(dt.date.today().toordinal())
    # 按事件分层抽样，保证每个有链接的事件至少抽到 1 行
    by_event = {}
    for r in rows:
        by_event.setdefault(r["event_id"], []).append(r)
    ids = sorted(by_event)
    picked = []
    if ids:
        per = max(1, args.sample // len(ids))
        for i, eid in enumerate(ids):
            k = per if i < len(ids) - 1 else max(per, args.sample - len(picked))
            picked.extend(rnd.sample(by_event[eid], min(k, len(by_event[eid]))))

    cache, records, changed = {}, [], []
    for row in picked:
        event_id = row["event_id"]
        entry = events.get(event_id) or {}
        url = (row.get("evidence_url") or entry.get("evidence_url") or "").strip()
        if url not in cache:
            cache[url] = fetch(url)
        got = cache[url]
        tier_after, verdict, quote_found = judge(dict(entry, evidence_url=url), got)
        rec = {"event_id": event_id, "ym": row.get("date_start"), "scope": row.get("scope"),
               "tier_before": row.get("evidence_tier"), "tier_after": tier_after,
               "url": url, "reachable": bool(got.get("ok")), "status": got.get("status"),
               "title": got.get("title", ""), "quote_found": quote_found, "verdict": verdict}
        records.append(rec)
        if not args.no_write and event_id in events and tier_after != events[event_id].get("tier"):
            events[event_id]["tier"] = tier_after
            events[event_id]["checked_at"] = dt.date.today().isoformat()
            events[event_id]["last_audit"] = verdict
            changed.append((event_id, rec["tier_before"], tier_after, verdict))

    os.makedirs(AUDIT_DIR, exist_ok=True)
    log_path = os.path.join(AUDIT_DIR, "evidence_audit_%s.jsonl" % dt.date.today().strftime("%Y%m%d"))
    with open(log_path, "a", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    if changed and not args.no_write:
        with open(LEDGER, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    tiers = {}
    for k, v in events.items():
        tiers[v.get("tier")] = tiers.get(v.get("tier"), 0) + 1
    print("台账分级：%s" % "，".join("%s=%d" % (k, tiers[k]) for k in sorted(tiers)))
    print("抽查 %d 行（互斥去重后 %d 个链接）" % (len(records), len(cache)))
    for rec in records:
        print("  %s %-12s %-45s 可达=%-5s quote=%-5s %s" % (
            rec["ym"], rec["scope"], rec["event_id"], rec["reachable"],
            rec["quote_found"], rec["verdict"]))
    reach = sum(1 for r in records if r["reachable"])
    hit = sum(1 for r in records if r["quote_found"] is True)
    print("汇总：链接可打开 %d/%d；quote 命中 %d/%d；自动降级 %d 条"
          % (reach, len(records), hit, len(records), len(changed)))
    print("审计日志：%s" % log_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
