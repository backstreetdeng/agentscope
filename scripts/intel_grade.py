# -*- coding: utf-8 -*-
"""情报定级回填与按级别落位（INTEL-001，2026-12-07）。

口径变更：MVP 阶段不设人工填 final_tier，由系统按 AI 规则自动写定：
- 优先沿用已有 final_tier；为空则用 suggested_tier / tier；
- 仍为空默认 L3（并写明原因），不保留空字符串；
- 硬规则：媒体转述不得进 L1；缺来源链接或日期不进 L1；
- reviewer_note 保留为可空字段，不删除。

同时把各线路条目按 L1/L2/L3 分组写入 outputs/intel-grading/<run>/，
供「按级别落位 → 查询可见」核对。

边界：只改 weknora-inbox/<day>/*.csv 与 outputs，不改清洗后的 md（避免破坏门户 sha256 回读），
不采集、不写库、不重启服务。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INBOX = ROOT / "forecast-engine" / "share-files" / "weknora-inbox"
OUT_ROOT = ROOT / "outputs" / "intel-grading"

SPECS = {
    "recall.csv": {"line": "recall", "date": "publish_time", "url": "url",
                   "source": "source", "key": "recall_no"},
    "leads.csv": {"line": "quality", "date": "published_at", "url": "url",
                  "source": "source_id", "key": "file"},
    "export.csv": {"line": "export", "date": "report_date", "url": "url",
                   "source": "source", "key": "campaign"},
    "policy-review.csv": {"line": "policy", "date": "publish_date", "url": "url",
                          "source": "issuer", "key": "event_id"},
}
MEDIA_HINTS = ("12365auto", "cnevpost", "d1ev", "gasgoo", "ithome", "xchuxing", "媒体")
VALID = {"L1", "L2", "L3"}


def _upper(value) -> str:
    return str(value or "").strip().upper()


def grade_row(row: dict, line: str) -> tuple[str, str, str]:
    """返回 (final_tier, tier_reason, tier_judge)。"""
    tier = _upper(row.get("final_tier")) or _upper(row.get("suggested_tier")) or _upper(row.get("tier"))
    reason = str(row.get("tier_reason") or "").strip()
    judge = "ai_rules" if _upper(row.get("suggested_tier") or row.get("tier")) == tier else "ai_final"
    if tier not in VALID:
        tier, reason, judge = "L3", (reason or "无建议等级，默认 L3"), "ai_default"
    spec = SPECS.get(_path_name(row), {})
    url = str(row.get(spec.get("url", "url")) or "").strip() if spec else str(row.get("url") or "").strip()
    date = str(row.get(spec.get("date", "date")) or "").strip() if spec else ""
    source = str(row.get(spec.get("source", "source")) or "").strip() if spec else ""
    if tier == "L1" and (not url or not date):
        tier, judge = "L2", "ai_rules_hard_cap"
        reason = (reason + "；" if reason else "") + "缺来源链接或日期，硬规则不得进 L1"
    media = line == "quality" or any(h in source.lower() or h in str(row.get("source_name") or "").lower()
                                     for h in MEDIA_HINTS)
    if tier == "L1" and media:
        tier, judge = "L2", "ai_rules_hard_cap"
        reason = (reason + "；" if reason else "") + "媒体转述，硬规则不得进 L1"
    return tier, reason, judge


def _path_name(row: dict) -> str:
    return str(row.get("__file__") or "")


def process_day(day_dir: Path) -> list[dict]:
    placed: list[dict] = []
    for name, spec in SPECS.items():
        path = day_dir / name
        if not path.exists():
            continue
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            rows = [dict(r) for r in reader]
            fields = list(reader.fieldnames or [])
        if not rows:
            continue
        for row in rows:
            row["__file__"] = name
            tier, reason, judge = grade_row(row, spec["line"])
            row.pop("__file__", None)
            row["final_tier"] = tier
            row["tier_reason"] = reason
            row["tier_judge"] = judge
            row.setdefault("reviewer_note", "")
            key = str(row.get(spec["key"]) or row.get("url") or row.get("title") or "")
            placed.append({
                "id": f"{spec['line']}:{day_dir.name}:{key}",
                "day": day_dir.name,
                "line": spec["line"],
                "title": str(row.get("title") or row.get("summary") or "")[:160],
                "url": str(row.get(spec["url"]) or ""),
                "date": str(row.get(spec["date"]) or ""),
                "tier": tier,
                "tier_reason": reason,
                "tier_judge": judge,
                "reviewer_note": str(row.get("reviewer_note") or ""),
                "source": str(row.get(spec["source"]) or ""),
            })
        for col in ("final_tier", "tier_reason", "tier_judge", "reviewer_note"):
            if col not in fields:
                fields.append(col)
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    return placed


def self_check() -> list[dict]:
    """三档可达性自检：L1 官方、L2 媒体降级、L3 缺链接/日期或无法判定。"""
    samples = [
        {"label": "L1 官方原文（链接+日期齐全）", "line": "policy",
         "row": {"__file__": "policy-review.csv", "suggested_tier": "L1",
                 "url": "https://example.gov.cn/a", "publish_date": "2026-12-07",
                 "tier_reason": "官方原文、链接+发布日齐全"}},
        {"label": "L2 媒体转述（硬规则不得进 L1）", "line": "quality",
         "row": {"__file__": "leads.csv", "suggested_tier": "L1",
                 "url": "https://example.com/a", "published_at": "2026-12-07",
                 "source_id": "12365auto", "tier_reason": "媒体源"}},
        {"label": "L3 缺链接或日期（无法进 L1/L2）", "line": "recall",
         "row": {"__file__": "recall.csv", "suggested_tier": "",
                 "url": "", "publish_time": "", "tier_reason": ""}},
    ]
    out = []
    for sample in samples:
        tier, reason, judge = grade_row(dict(sample["row"]), sample["line"])
        out.append({"label": sample["label"], "tier": tier, "tier_reason": reason,
                    "tier_judge": judge})
    return out


def write_placement(placed: list[dict]) -> Path:
    run_id = datetime.now().strftime("%Y%m%dT%H%M%S")
    out_dir = OUT_ROOT / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    checks = self_check()
    (out_dir / "placement.json").write_text(
        json.dumps({"generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "counts": dict(Counter(p["tier"] for p in placed)),
                    "self_check": checks,
                    "items": placed}, ensure_ascii=False, indent=2), encoding="utf-8")
    with (out_dir / "placement.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(placed[0].keys()) if placed else
                                ["id", "day", "line", "title", "url", "date", "tier",
                                 "tier_reason", "tier_judge", "reviewer_note", "source"])
        writer.writeheader()
        writer.writerows(placed)
    by_tier: dict[str, list[dict]] = defaultdict(list)
    for item in placed:
        by_tier[item["tier"]].append(item)
    lines = [
        f"# 产业情报按级别落位 · {run_id}",
        "",
        "> 定级口径：AI 判定自动写定 final_tier，MVP 不设人工填；`reviewer_note` 保留可空。",
        "",
        f"- 总计 {len(placed)} 条：" + "｜".join(
            f"{tier} {len(by_tier.get(tier, []))}" for tier in ("L1", "L2", "L3")),
        "",
        "## 三档规则自检",
        "",
        "| 样例 | 落位 | 判据 |",
        "|---|---|---|",
    ]
    for check in checks:
        lines.append(f"| {check['label']} | {check['tier']} | {check['tier_reason']} |")
    lines.append("")
    for tier in ("L1", "L2", "L3"):
        lines += [f"## {tier}（{len(by_tier.get(tier, []))} 条）", "",
                  "| id | 线路 | 日期 | 标题 | 判据 |", "|---|---|---|---|---|"]
        for item in by_tier.get(tier, []):
            lines.append(f"| {item['id']} | {item['line']} | {item['date'][:10]} | "
                         f"{item['title'].replace('|', '/')} | {item['tier_reason'][:80].replace('|', '/')} |")
        lines.append("")
    (out_dir / "placement.md").write_text("\n".join(lines), encoding="utf-8")
    return out_dir


def main() -> int:
    ap = argparse.ArgumentParser(description="情报 final_tier 自动回填与按级别落位")
    ap.add_argument("--day", default="", help="只处理某天 YYYYMMDD；默认全部")
    args = ap.parse_args()
    days = [INBOX / args.day] if args.day else sorted(
        [p for p in INBOX.iterdir() if p.is_dir() and p.name.isdigit()])
    placed: list[dict] = []
    for day_dir in days:
        if not day_dir.exists():
            continue
        placed.extend(process_day(day_dir))
    if not placed:
        print("未找到可定级的 CSV 条目")
        return 1
    out_dir = write_placement(placed)
    counts = Counter(p["tier"] for p in placed)
    by_line = defaultdict(Counter)
    for p in placed:
        by_line[p["line"]][p["tier"]] += 1
    print(json.dumps({
        "total": len(placed),
        "counts": dict(counts),
        "by_line": {k: dict(v) for k, v in by_line.items()},
        "output": str(out_dir),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
