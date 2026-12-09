# -*- coding: utf-8 -*-
"""深度调研实跑：三层取数 → md 研报 → 自包含 HTML deck（MKT-002）。

用法（项目根）：
    ..\\Scripts\\python.exe -B scripts\\research_deck_run.py
    ..\\Scripts\\python.exe -B scripts\\research_deck_run.py --question "..." --slug demo

边界：只读取数；不调付费接口；不重启 7860；不提交 Git；不改竞品对标代码。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(ROOT))

from agentscope.message import UserMsg  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from agents.deep_research_agent import (  # noqa: E402
    build_research_deck_agent,
    build_research_notes_agent,
    build_research_report_agent,
    report_quality_requirements,
)
from tools.capability_registry import invoke  # noqa: E402
from utils.config import ENV_PATH, load_json_config  # noqa: E402
from utils.deep_research_engine import (  # noqa: E402
    build_evidence_block,
    build_report_markdown,
    ensure_appendices,
    ensure_receipts,
)
from utils.research_deck import (  # noqa: E402
    build_research_deck,
    compact_evidence_catalog,
    parse_outline_text,
)
from utils.research_pipeline import _parse_search_text, run_research  # noqa: E402
from utils.research_report_validation import (  # noqa: E402
    check_model_body_truncated,
    quality_profile,
    validate_research_report,
)
from utils.text import strip_thinking  # noqa: E402

DEFAULT_QUESTION = (
    "魏牌二代蓝山深度研报：分析 30 万级六座新能源 SUV 细分市场格局、价格带、技术路线与竞争态势，"
    "给出机会与风险判断。"
)
PEERS = ["蓝山", "理想L8", "理想L9", "问界M7", "问界M9", "深蓝S09", "领克900"]
WINDOW = ("2026-01", "2026-05")
WEB_QUERIES = [
    "魏牌二代蓝山 上市 预售 价格 2026",
    "魏牌蓝山 车身尺寸 轴距 动力 参数",
    "2026 30万级 六座 SUV 销量 理想L8 问界M7 蓝山",
]
TABLE_LABELS = {
    "miit_detail": "miit.ods_pz_detail_info",
    "sales": "public.new_car_monthly_sales_detail",
    "price": "price_monitor.ledger（HTTP 台账）",
    "reputation": "public.autohome_koubei / dongchedi_koubei",
    "policy": "external_data.policy_document",
    "policy_record": "public.policy_record",
}
CALIBER = {
    "sales": "上险终端销量",
    "price": "价格权益台账（文本口径）",
    "miit_detail": "工信部公告参数",
    "policy": "政策原文",
    "policy_record": "业务政策台账",
    "reputation": "车主口碑原文",
    "kb_search": "知识库原文",
    "web_search": "公开网页检索摘要",
    "web_fetch": "公开网页正文",
}


def _rid(prefix: str, *parts: Any) -> str:
    raw = "|".join(str(part) for part in parts)
    return f"{prefix}-{hashlib.md5(raw.encode('utf-8')).hexdigest()[:10]}"


async def _call(key: str, tool: str, **payload: Any) -> dict[str, Any]:
    return await asyncio.to_thread(invoke, key, tool, **payload)


async def _ask(agent: Any, content: str, timeout: int) -> str:
    reply = await asyncio.wait_for(agent.reply(UserMsg(name="业务用户", content=content)), timeout=timeout)
    return strip_thinking(reply.get_text_content())


def _map_source(item: dict[str, Any], n: int) -> dict[str, Any]:
    layer = item.get("layer") or ""
    origin = {"db": "db", "kb": "kb"}.get(layer, "")
    table = TABLE_LABELS.get(str(item.get("source_type") or ""), "") if origin == "db" else ""
    return {
        "n": n,
        "title": item.get("title") or "",
        "url": item.get("locator") or "",
        "snippet": item.get("snippet") or "",
        "page_text": item.get("page_text") or item.get("snippet") or "",
        "tier": {"db": "DB", "kb": "KB"}.get(layer, "P1"),
        "as_of": item.get("as_of") or "",
        "origin": origin,
        "table": table,
        "business_domain": "知识门户" if layer == "kb" else "",
        "receipt": item.get("receipt") or "",
        "matched_query": item.get("query") or "",
        "source_type": item.get("source_type") or "",
        "slot_ids": item.get("slot_ids") or [],
        "confidence": item.get("confidence") or "",
    }


async def _supplement_sales(sources: list[dict[str, Any]], gaps: list[str]) -> None:
    start, end = WINDOW
    for model in PEERS:
        try:
            data = await _call("sales_db", "benchmark_monthly_sales", model=model, months=18)
        except Exception as exc:  # noqa: BLE001
            gaps.append(f"{model} 销量查询失败：{type(exc).__name__}")
            continue
        items = data.get("items") or []
        by_month = {str(row.get("month")): int(row.get("sales_volume") or 0) for row in items}
        months = [f"{start[:4]}-{m:02d}" for m in range(int(start[5:]), int(end[5:]) + 1)]
        missing = [month for month in months if month not in by_month]
        if missing:
            gaps.append(f"{model} 缺 {','.join(missing)} 上险月值，未计入同窗口对比")
        if not items:
            continue
        total = sum(by_month.get(month, 0) for month in months)
        latest = data.get("latest_available_month") or ""
        latest_val = data.get("latest_month_sales")
        n = len(sources) + 1
        sources.append({
            "n": n,
            "title": f"{model} 2026年1-5月上险销量",
            "url": f"pg://vectordb/{data.get('latest_source_table') or 'public.new_car_monthly_sales_detail'}?model={model}",
            "snippet": (f"{start}~{end} 上险合计 {total:,} 辆；最新月 {latest} 销量 {latest_val} 辆；"
                        f"口径 上险终端（{data.get('caliber') or '终端'}）"),
            "page_text": "",
            "tier": "DB",
            "as_of": end,
            "origin": "db",
            "table": data.get("latest_source_table") or "public.new_car_monthly_sales_detail",
            "business_domain": "",
            "receipt": _rid("RCPT-DB", "sales-window", model, start, end),
            "matched_query": f"{model} 上险销量",
            "source_type": "sales",
            "slot_ids": ["sales"],
            "confidence": "high",
        })


async def _supplement_price(sources: list[dict[str, Any]], gaps: list[str]) -> None:
    for model in PEERS:
        try:
            data = await _call("price_http", "price_rights_query", query=model, size=20)
        except Exception as exc:  # noqa: BLE001
            gaps.append(f"{model} 价格权益查询失败：{type(exc).__name__}")
            continue
        items = [row for row in (data.get("items") or [])
                 if model in str(row.get("model_name") or "")]
        priced = [row for row in items
                  if re.search(r"\d", str(row.get("original_msrp") or "") + str(row.get("current_msrp") or ""))]
        if not priced:
            gaps.append(f"{model} 价格台账无可用金额（文本口径）")
            continue
        row = priced[0]
        n = len(sources) + 1
        sources.append({
            "n": n,
            "title": f"{model}｜{row.get('activity_name') or '价格权益'}",
            "url": str(row.get("source_url") or "http://82.157.138.187/price/api/records"),
            "snippet": (f"原指导价 {row.get('original_msrp') or '未标注'}；现指导价 {row.get('current_msrp') or '未标注'}；"
                        f"现金优惠 {row.get('cash_discount') or '未标注'}；金融 {row.get('finance_policy') or '未标注'}；"
                        f"其他权益 {row.get('other_benefits') or '未标注'}；监测 {row.get('monitor_date') or ''}"),
            "page_text": "",
            "tier": "DB",
            "as_of": str(row.get("monitor_date") or ""),
            "origin": "db",
            "table": "price_monitor.ledger（HTTP 台账）",
            "business_domain": "",
            "receipt": _rid("RCPT-DB", "price", model, row.get("monitor_date"), row.get("activity_name")),
            "matched_query": f"{model} 价格权益",
            "source_type": "price",
            "slot_ids": ["price"],
            "confidence": str(row.get("confidence") or "medium"),
        })


async def _supplement_web(sources: list[dict[str, Any]], gaps: list[str]) -> None:
    fetched = 0
    today = date.today().isoformat()
    for query in WEB_QUERIES:
        try:
            data = await _call("web_search", "unified_search", query=query, max_results=3)
        except Exception as exc:  # noqa: BLE001
            gaps.append(f"联网检索失败：{query}（{type(exc).__name__}）")
            continue
        results = _parse_search_text(str(data.get("raw") or ""))
        if not results:
            gaps.append(f"联网无结果：{query}")
            continue
        first_evidence: dict[str, Any] | None = None
        for rank, row in enumerate(results[:3], 1):
            n = len(sources) + 1
            as_of = row.get("published_at") or today
            item = {
                "n": n,
                "title": row.get("title") or query,
                "url": row.get("url") or "",
                "snippet": row.get("snippet") or "",
                "page_text": "",
                "tier": "P1",
                "as_of": as_of,
                "origin": "",
                "table": "",
                "business_domain": "",
                "receipt": _rid("RCPT-WEB", query, row.get("url") or rank),
                "matched_query": query,
                "source_type": "web_search",
                "slot_ids": ["tech" if "尺寸" in query else "competition"],
                "confidence": "medium" if row.get("published_at") else "low",
            }
            sources.append(item)
            if first_evidence is None:
                first_evidence = item
        if first_evidence and fetched < 2:
            fetched += 1
            try:
                body = await _call("web_search", "unified_fetch", url=first_evidence["url"], max_chars=6000)
                text = str(body.get("raw") or "")
                if text and "未取得正文" not in text:
                    first_evidence["page_text"] = text[:1200]
                    first_evidence["source_type"] = "web_fetch"
            except Exception as exc:  # noqa: BLE001
                gaps.append(f"正文抓取失败：{first_evidence['url'][:80]}（{type(exc).__name__}）")


def _retrieval_log(result: dict[str, Any]) -> list[dict[str, Any]]:
    log: list[dict[str, Any]] = []
    for layer, stats in (result.get("layer_stats") or {}).items():
        if stats.get("calls"):
            log.append({"stage": "layer", "layer": layer, "status": "ok", "calls": stats["calls"],
                        "hits": stats["hits"], "misses": stats["misses"], "elapsed_ms": stats["elapsed_ms"]})
    for src in result.get("source_stats") or []:
        log.append({"stage": "search", "status": "ok" if src.get("hits") else "empty",
                    "engine": src.get("source_type"), "query": src.get("label")})
    return log


def _fallback_outline(sources: list[dict[str, Any]]) -> dict[str, Any]:
    def point(item: dict[str, Any]) -> dict[str, Any] | None:
        as_of = str(item.get("as_of") or "").strip()
        if not as_of or not re.search(r"\d", str(item.get("snippet") or "")):
            return None
        return {"text": str(item.get("snippet"))[:180], "type": "事实", "source_ref": str(item.get("receipt")),
                "as_of": as_of, "caliber": CALIBER.get(str(item.get("source_type")), "见来源回执")}

    pairs = [(item, point(item)) for item in sources if point(item)]
    picks = [p for _, p in pairs if p]
    by_slot: dict[str, list[dict[str, Any]]] = {}
    for item, p in pairs:
        if not p:
            continue
        for slot in item.get("slot_ids") or ["market"]:
            by_slot.setdefault(slot, []).append(p)
    return {
        "title": "魏牌二代蓝山深度研报",
        "subtitle": "细分市场、价格带、技术路线与竞争态势（事实与推测分离）",
        "conclusion": {"headline": "二代蓝山进入 30 万级六座 SUV 的存量竞争窗口", "points": picks[:4]},
        "market": {"headline": "细分市场格局", "points": by_slot.get("market", picks[:2])[:3]},
        "price": {"headline": "价格带与权益", "points": by_slot.get("price", picks[:2])[:3],
                  "ladder": []},
        "tech": {"headline": "技术路线", "points": by_slot.get("tech", picks[:2])[:3]},
        "competition": {"headline": "竞争态势", "points": by_slot.get("competition", picks[:2])[:3]},
        "opportunity_risk": {
            "headline": "机会与风险",
            "opportunities": [{"text": "价格带与产品定位若形成差异化，可承接六座新能源 SUV 换购需求。", "type": "推测"}],
            "risks": [{"text": "同级竞品密集投放与价格战可能压缩单车毛利与订单转化。", "type": "推测"}],
        },
        "data_notes": ["本 deck 由规则兜底生成：仅保留有来源、时间与口径的事实；缺失项见来源页缺口。"],
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--question", default=DEFAULT_QUESTION)
    parser.add_argument("--slug", default="20261206-blue-mountain")
    args = parser.parse_args()
    question = args.question
    out_dir = ROOT / "outputs" / "MKT-002" / args.slug
    out_dir.mkdir(parents=True, exist_ok=True)

    load_dotenv(ENV_PATH, override=True)
    config = load_json_config()

    started = time.monotonic()
    print("[1/5] 三层取证 ...", flush=True)
    result = await run_research(question, use_model=True)
    sources: list[dict[str, Any]] = []
    for item in result.get("sources") or []:
        sources.append(_map_source(item, len(sources) + 1))
    gaps: list[str] = []
    print(f"      db={sum(1 for s in sources if s['origin']=='db')} "
          f"kb={sum(1 for s in sources if s['origin']=='kb')} "
          f"web={sum(1 for s in sources if not s['origin'])}", flush=True)

    print("[2/5] 结构化补充：同窗口销量与价格带 ...", flush=True)
    await _supplement_sales(sources, gaps)
    await _supplement_price(sources, gaps)
    if sum(1 for s in sources if not s["origin"]) < 3:
        print("      联网补充时效性证据 ...", flush=True)
        await _supplement_web(sources, gaps)
    ensure_receipts(sources)
    final_counts = {
        "db": sum(1 for item in sources if item["origin"] == "db"),
        "kb": sum(1 for item in sources if item["origin"] == "kb"),
        "web": sum(1 for item in sources if not item["origin"]),
    }
    print(f"      最终来源 {len(sources)} 条：DB {final_counts['db']} / KB {final_counts['kb']} / "
          f"联网 {final_counts['web']}", flush=True)
    evidence_block = build_evidence_block(sources)
    queries = list((result.get("understand") or {}).get("retrieval_queries") or [])

    print(f"[3/5] 证据笔记（{len(sources)} 条来源）...", flush=True)
    notes_agent = build_research_notes_agent(config)
    notes = await _ask(notes_agent, f"调研问题：{question}\n\n{evidence_block}", 300)
    if len(notes) < 300:
        notes = evidence_block

    print("[4/5] 撰写 md 研报 ...", flush=True)
    report_agent = build_research_report_agent(config, max_tokens_override=12288)
    report_content = (
        f"调研问题：{question}\n\n{report_quality_requirements('L3')}\n\n"
        f"证据笔记：\n{notes}\n\n证据原文与来源编号：\n{evidence_block}"
    )
    body = await _ask(report_agent, report_content, 600)
    report = build_report_markdown(body, sources)
    db_info = {
        "hits": sum(1 for s in sources if s["origin"] == "db"),
        "warning": None, "status": "ok",
        "tables": sorted({s["table"] for s in sources if s["origin"] == "db" and s["table"]}),
        "gap": gaps,
        "queries": queries,
    }
    kb_info = {
        "hits": sum(1 for s in sources if s["origin"] == "kb"),
        "warning": None, "sufficient": True, "threshold": 1,
        "queries": queries,
        "gateway": result.get("kb_gateway") or {},
    }
    report = ensure_appendices(report, notes, _retrieval_log(result), queries, sources,
                               plan={"intent": "report", "depth": "L3"},
                               kb_info=kb_info, db_info=db_info)
    failures = validate_research_report(report, quality=quality_profile("L3"))
    truncation = check_model_body_truncated(body)
    if failures or truncation:
        print(f"      初稿未过验收，定向重写（{len(failures)} 项；截断 {len(truncation)} 项）...", flush=True)
        repair = "；".join(failures[:6] + truncation[:3])
        body = await _ask(report_agent, report_content + f"\n\n上次未通过项，请修正：{repair}", 600)
        report = build_report_markdown(body, sources)
        report = ensure_appendices(report, notes, _retrieval_log(result), queries, sources,
                                   plan={"intent": "report", "depth": "L3"},
                                   kb_info=kb_info, db_info=db_info)
        failures = validate_research_report(report, quality=quality_profile("L3"))
    report_path = out_dir / "report.md"
    report_path.write_text(report, encoding="utf-8")

    print("[5/5] 生成 HTML deck ...", flush=True)
    deck_agent = build_research_deck_agent(config)
    catalog = compact_evidence_catalog(sources, limit=32)
    deck_prompt = (
        f"调研问题：{question}\n\n证据目录：\n{catalog}\n\n"
        f"报告正文（节选）：\n{report[:9000]}\n\n请按系统提示输出严格 JSON 大纲。"
    )
    outline_source = "model"
    raw_attempts: list[str] = []
    outline: dict[str, Any] | None = None
    try:
        raw_deck = await _ask(deck_agent, deck_prompt, 420)
        raw_attempts.append(raw_deck)
        outline = parse_outline_text(raw_deck)
    except Exception as first_exc:  # noqa: BLE001
        try:
            retry_prompt = (
                f"调研问题：{question}\n\n证据目录（精简）：\n{compact_evidence_catalog(sources, limit=18)}\n\n"
                f"报告结论节选：\n{report[:4500]}\n\n"
                f"上次输出不是合法 JSON（{type(first_exc).__name__}）。请更精简：结论 3 条、每节 2 条、"
                "表格最多 5 行；只输出一个合法 JSON 对象，不要 Markdown 围栏。"
            )
            raw_deck = await _ask(deck_agent, retry_prompt, 420)
            raw_attempts.append(raw_deck)
            outline = parse_outline_text(raw_deck)
            outline_source = "model_retry"
        except Exception as second_exc:  # noqa: BLE001
            outline_source = f"fallback:{type(second_exc).__name__}"
            outline = _fallback_outline(sources)
    raw_dir = ROOT / "temp" / args.slug
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "deck_outline_raw.txt").write_text(
        "\n\n===== ATTEMPT =====\n\n".join(raw_attempts), encoding="utf-8")
    deck_info = build_research_deck(
        outline, sources,
        output_path=out_dir / "deck" / "index.html",
        title="魏牌二代蓝山深度研报",
        misses=result.get("misses"),
        coverage=result.get("coverage"),
    )
    (out_dir / "deck_outline.json").write_text(
        json.dumps({"source": outline_source, "raw": outline, "clean": deck_info["clean_outline"]},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    final_layers = {
        "db": sum(1 for item in sources if item["origin"] == "db"),
        "kb": sum(1 for item in sources if item["origin"] == "kb"),
        "web": sum(1 for item in sources if not item["origin"]),
    }
    evidence_payload = {
        "question": question,
        "layer_stats": result.get("layer_stats"),
        "final_layer_counts": final_layers,
        "source_stats": result.get("source_stats"),
        "coverage": result.get("coverage"),
        "misses": result.get("misses"),
        "gaps": result.get("gaps"),
        "supplement_gaps": gaps,
        "kb_gateway": result.get("kb_gateway"),
        "sources": [{k: v for k, v in item.items() if k != "page_text"} for item in sources],
    }
    (out_dir / "evidence.json").write_text(
        json.dumps(evidence_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    elapsed = int((time.monotonic() - started) * 1000)
    manifest = {
        "task": "MKT-002",
        "run_id": args.slug,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "question": question,
        "purpose": "魏牌二代蓝山深度研报 + 自包含 HTML deck",
        "files": {
            "report.md": "md 研报（含来源与附录）",
            "deck/index.html": "自包含 HTML deck（固定 9 页结构）",
            "deck_outline.json": "deck 大纲（模型原始 + 校验后）",
            "evidence.json": "证据包与分层统计",
        },
        "stats": {
            "elapsed_ms": elapsed,
            "sources": len(sources),
            "layers": final_layers,
            "pipeline_layers": {key: value.get("hits")
                                for key, value in (result.get("layer_stats") or {}).items()},
            "report_chars": len(report),
            "validation_failures": failures,
            "deck_slides": deck_info["slide_count"],
            "deck_dropped": deck_info["dropped_count"],
            "deck_outline_source": outline_source,
        },
        "boundary": "只读取数；免费公开源；未重启 7860；未提交 Git；不改竞品对标代码",
        "hashes": {},
    }
    for rel in ("report.md", "deck/index.html", "deck_outline.json", "evidence.json"):
        path = out_dir / rel
        if path.exists():
            manifest["hashes"][rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\nDONE", json.dumps(manifest["stats"], ensure_ascii=False))
    print("OUT", out_dir)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
