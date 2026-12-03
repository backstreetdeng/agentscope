"""知识库采集 CLI：发现 → 礼貌抓取 → 抽取 → 去重 → 落库 → 运行台账。

用法：
    python -m knowledge.collect --limit 5 --since-days 30
    python -m knowledge.collect --source 42how --limit 3 --dry-run
    python -m knowledge.collect --backfill-jsonl
主存为 PostgreSQL `knowledge` schema；DB 不可用时回退文件存储并标注 db_skipped=true。
"""
from __future__ import annotations

import argparse
import json
import re
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

from knowledge.db import KnowledgeDB
from knowledge.extract import extract_article
from knowledge.http import absolute, check_robots, fetch, wait_for_host
from knowledge.paths import (
    DB_BLOCKER,
    RUNS_DIR,
    SOURCES_FILE,
    STATE_FILE,
    ensure_dirs,
)
from knowledge.store import KnowledgeStore


def load_sources() -> list[dict[str, Any]]:
    payload = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    return list(payload.get("sources", []))


def discover_urls(source: dict[str, Any], limit: int) -> tuple[list[str], str]:
    mode = source.get("mode")
    pattern = re.compile(source.get("link_pattern") or r".")
    if mode == "sitemap":
        resp = fetch(source["sitemap"], timeout=30)
        if not resp["ok"]:
            return [], f"站点地图抓取失败：{resp.get('error') or resp.get('status')}"
        locs = [item.strip() for item in re.findall(r"<loc>(.*?)</loc>", resp["text"], re.S)]
        matched = [item for item in locs if pattern.search(item)]
        return matched[-limit:], ""
    resp = fetch(source["home"], timeout=30, verify=source.get("verify", True))
    if not resp["ok"]:
        return [], f"首页抓取失败：{resp.get('error') or resp.get('status')}"
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', resp["text"], re.I)
    urls: list[str] = []
    seen: set[str] = set()
    for href in hrefs:
        url = absolute(source["home"], href.strip())
        if url in seen or not pattern.search(url):
            continue
        seen.add(url)
        urls.append(url)
        if len(urls) >= limit:
            break
    return urls, ""


AUTO_TERMS = (
    "汽车", "车企", "整车", "车型", "主机厂", "乘用车", "商用车", "新能源车",
    "智能座舱", "智驾", "辅助驾驶", "自动驾驶", "激光雷达", "电驱", "动力电池",
    "三电", "电池包", "充电", "补能", "车载", "车规", "线控", "域控",
)


def _is_relevant(doc: dict[str, Any], source: dict[str, Any]) -> bool:
    title = str(doc.get("title", ""))
    if source.get("require_title_auto") and not any(term in title for term in AUTO_TERMS):
        return False
    # 只看标题与开头，避免通用半导体文章因正文偶现“汽车”而误入知识库。
    text = f"{title} {str(doc.get('body_text', ''))[:800]}"
    return any(term in text for term in AUTO_TERMS)


def _older_than(published_at: str, cutoff: datetime) -> bool:
    if not published_at:
        return False
    try:
        return datetime.fromisoformat(published_at) < cutoff
    except ValueError:
        return False


def collect_source(
    source: dict[str, Any],
    *,
    store: KnowledgeStore,
    limit: int,
    cutoff: datetime,
    dry_run: bool,
    db: KnowledgeDB | None = None,
) -> dict[str, Any]:
    ledger: dict[str, Any] = {
        "id": source.get("id"),
        "name": source.get("name"),
        "status": "running",
        "robots": {},
        "discovered": 0,
        "attempted": 0,
        "added": 0,
        "updated": 0,
        "duplicate_url": 0,
        "duplicate_hash": 0,
        "skipped_old": 0,
        "skipped_irrelevant": 0,
        "undated": 0,
        "errors": [],
        "samples": [],
    }
    robots = check_robots(source.get("home", ""), source.get("robots_url", ""))
    ledger["robots"] = robots
    if robots.get("status") == "ok" and not robots.get("allowed", True):
        ledger["status"] = "blocked_robots"
        return ledger
    delay = float(source.get("rate_limit_seconds", 2.0))
    if robots.get("status") != "ok":
        delay = max(delay, 3.0)
        ledger["errors"].append(f"robots 不可达，按保守限速继续：{robots.get('status')}")

    urls, error = discover_urls(source, limit)
    ledger["discovered"] = len(urls)
    if error:
        ledger["errors"].append(error)
        ledger["status"] = "failed_discovery"
        return ledger

    for url in urls:
        if store.has_url(url) or (db is not None and db.has_url(url)):
            ledger["duplicate_url"] += 1
            continue
        ledger["attempted"] += 1
        wait_for_host(url, delay)
        resp = fetch(url, verify=source.get("verify", True))
        if not resp["ok"]:
            ledger["errors"].append(f"{url} -> {resp.get('error') or resp.get('status')}")
            continue
        doc = extract_article(resp["text"], resp["final_url"], source)
        if not doc.get("title") or doc.get("word_count", 0) < 120:
            ledger["errors"].append(f"{url} -> 正文过短或标题缺失")
            continue
        if _older_than(doc.get("published_at", ""), cutoff):
            ledger["skipped_old"] += 1
            continue
        if not _is_relevant(doc, source):
            ledger["skipped_irrelevant"] += 1
            continue
        if not doc.get("published_at"):
            ledger["undated"] += 1
        if dry_run:
            ledger["samples"].append({"title": doc["title"], "published_at": doc["published_at"]})
            continue
        if db is not None:
            try:
                outcome = db.upsert_document(doc)
            except Exception as exc:  # noqa: BLE001 - DB 写失败显式记台账，回退文件
                ledger["errors"].append(f"{url} -> DB 写入失败：{type(exc).__name__}: {exc}")
                outcome = store.add(doc)
            else:
                store.add(doc)  # 文件镜像，便于离线回放与断库兜底
        else:
            outcome = store.add(doc)
        if outcome == "added":
            ledger["added"] += 1
            ledger["samples"].append({"title": doc["title"], "published_at": doc["published_at"]})
        elif outcome == "updated":
            ledger["updated"] += 1
        elif outcome == "duplicate_hash":
            ledger["duplicate_hash"] += 1
        elif outcome == "duplicate_url":
            ledger["duplicate_url"] += 1
        else:
            ledger["errors"].append(f"{url} -> 文档结构不完整")

    ledger["status"] = "success" if ledger["attempted"] or ledger["duplicate_url"] else "empty"
    return ledger


def run_collect(
    *,
    sources: list[str] | None = None,
    limit: int = 8,
    since_days: int = 14,
    dry_run: bool = False,
) -> dict[str, Any]:
    ensure_dirs()
    all_sources = load_sources()
    selected = [item for item in all_sources if not sources or item.get("id") in sources]
    if not selected:
        raise SystemExit("没有匹配的数据源")
    store = KnowledgeStore()
    db = KnowledgeDB()
    db_ok = db.available
    cutoff = datetime.now() - timedelta(days=max(0, since_days))
    run_id = "knowledge-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    started_at = datetime.now().isoformat(timespec="seconds")
    ledgers = []
    for source in selected:
        ledgers.append(
            collect_source(
                source,
                store=store,
                limit=max(1, min(int(limit), 50)),
                cutoff=cutoff,
                dry_run=dry_run,
                db=db if db_ok else None,
            ),
        )
    statuses = {item["status"] for item in ledgers}
    if statuses <= {"success"}:
        status = "success"
    elif statuses & {"success", "empty"}:
        status = "partial"
    else:
        status = "failed"
    ledger = {
        "run_id": run_id,
        "version": "mkt001-knowledge-v1",
        "started_at": started_at,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "status": status,
        "dry_run": dry_run,
        "limit": limit,
        "since_days": since_days,
        "db_skipped": not db_ok,
        "db_status": "ok" if db_ok else "blocked",
        "db_error": "" if db_ok else db.error,
        "sources": ledgers,
        "totals": {
            "discovered": sum(item["discovered"] for item in ledgers),
            "attempted": sum(item["attempted"] for item in ledgers),
            "added": sum(item["added"] for item in ledgers),
            "updated": sum(item["updated"] for item in ledgers),
            "duplicate_url": sum(item["duplicate_url"] for item in ledgers),
            "duplicate_hash": sum(item["duplicate_hash"] for item in ledgers),
            "skipped_old": sum(item["skipped_old"] for item in ledgers),
            "skipped_irrelevant": sum(item["skipped_irrelevant"] for item in ledgers),
            "errors": sum(len(item["errors"]) for item in ledgers),
        },
    }
    if not db_ok:
        ledger["db_blocker"] = DB_BLOCKER
    (RUNS_DIR / f"{run_id}.json").write_text(
        json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    try:
        store_stats = db.stats() if db_ok else store.stats()
    except Exception:  # noqa: BLE001 - 台账统计失败不影响本轮结果
        store_stats = store.stats()
    STATE_FILE.write_text(
        json.dumps(
            {
                "updated_at": ledger["finished_at"],
                "last_run": ledger,
                "store": store_stats,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    if db_ok:
        try:
            db.record_run(ledger)
        finally:
            db.close()
    return ledger


def backfill_from_jsonl() -> dict[str, Any]:
    """把本地 JSONL 存量文档灌入 PostgreSQL（按 doc_id upsert），并写 collect_runs 台账。"""
    ensure_dirs()
    docs = KnowledgeStore().docs
    db = KnowledgeDB()
    if not db.available:
        raise SystemExit(f"数据库不可用，无法回灌：{db.error}")
    counts: dict[str, int] = {"added": 0, "updated": 0, "duplicate_url": 0, "duplicate_hash": 0, "invalid": 0}
    errors: list[str] = []
    try:
        for doc in docs:
            try:
                outcome = db.upsert_document(doc)
            except Exception as exc:  # noqa: BLE001 - 单篇失败不中断，记台账
                errors.append(f"{doc.get('url')} -> {type(exc).__name__}: {exc}"[:300])
                continue
            counts[outcome] = counts.get(outcome, 0) + 1
        now = datetime.now().isoformat(timespec="seconds")
        ledger = {
            "run_id": "knowledge-backfill-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"),
            "version": "mkt001-knowledge-v1",
            "started_at": now,
            "finished_at": now,
            "status": "success" if not errors else "partial",
            "source": "jsonl-backfill",
            "dry_run": False,
            "db_skipped": False,
            "db_status": "ok",
            "totals": {**counts, "documents": len(docs), "errors": len(errors)},
            "db_total": db.count(),
            "errors": errors[:20],
        }
        db.record_run(ledger)
        (RUNS_DIR / f"{ledger['run_id']}.json").write_text(
            json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8",
        )
    finally:
        db.close()
    return ledger


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MKT-001 Phase 2 知识库采集")
    parser.add_argument("--source", action="append", default=[], help="仅跑指定源，可重复")
    parser.add_argument("--limit", type=int, default=8, help="每源抓取条数")
    parser.add_argument("--since-days", type=int, default=14, help="只保留最近 N 天")
    parser.add_argument("--dry-run", action="store_true", help="只发现与抽取，不写库")
    parser.add_argument("--backfill-jsonl", action="store_true", help="把本地 JSONL 存量文档灌入 PostgreSQL")
    parser.add_argument(
        "--force-deprecated",
        action="store_true",
        help="确认写入已弃用的 knowledge schema（2026-12-01 起停用；仅一次性迁移/回灌用）",
    )
    args = parser.parse_args(argv)
    if not args.force_deprecated:
        print(json.dumps({
            "status": "refused",
            "message": "knowledge schema 已于 2026-12-01 停用（知识库迁至 WeKnora）。"
                       "默认拒绝写入；如确需一次性迁移/回灌，请显式加 --force-deprecated。",
        }, ensure_ascii=False, indent=2))
        return 2
    if args.backfill_jsonl:
        ledger = backfill_from_jsonl()
        print(json.dumps(ledger, ensure_ascii=False, indent=2))
        return 0 if ledger["status"] == "success" else 1
    ledger = run_collect(
        sources=args.source or None,
        limit=args.limit,
        since_days=args.since_days,
        dry_run=args.dry_run,
    )
    print(json.dumps(ledger, ensure_ascii=False, indent=2))
    return 0 if ledger["status"] in {"success", "partial"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
