"""按 run_id 重放深度调研门禁（不重跑 KB/DB/Web、不调模型）。

用法（项目根执行）::

    ..\\Scripts\\python.exe -B scripts\\replay_research_run.py ^
        --run runtime\\skill-runs\\skill-20261213-214839-rerun-yuanup-d9766c5d

    # 只重放某一阶段，并把装配产物写到 <run>/replay/
    ..\\Scripts\\python.exe -B scripts\\replay_research_run.py --run <run> --stage assemble --write

阶段：
    validate  读取已落盘报告，重跑 validate_research_report_full（质量档取 run-state 的 intent/depth）
    gap       重跑「信息缺口与检索边界」确定性组装，与已落盘报告逐条对比
    assemble  重跑报告装配（ensure_appendices + 参考来源清单重建），默认不覆盖原产物
    deck      有大纲则无模型重建 deck；无大纲只校验已落盘 deck（明确标 persisted_only）

输入只读 ``runtime/skill-runs/<run_id>/`` 已落盘文件；结果写 ``<run>/replay/``，
不覆盖原产物。证据/来源/research_trace 未落盘时在 ``missing`` 中逐项列出，
来源允许用报告「参考来源」反解析兜底并显式标注，不静默把降级路径当成功。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

ARTIFACT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "report": ("outputs/research-report.md",),
    "notes": ("working/evidence-notes.md",),
    "sources": ("outputs/sources.json", "working/sources.json",
                "outputs/research-sources.json"),
    "trace": ("outputs/research-trace.json", "working/research-trace.json",
              "outputs/research_trace.json"),
    "deck": ("deck/index.html",),
    "outline": ("deck/outline.json", "outputs/deck-outline.json",
                "working/deck-outline.json"),
}
_SOURCE_ENTRY_RE = re.compile(r"^\s*(\d{1,3})[.、]\s*(.+)$", re.MULTILINE)
_URL_RE = re.compile(r"(?:https?|pg)://[^\s）)】]+")
_TIER_RE = re.compile(r"（(DB|KB|P0|P1|P2|P3)")
_AS_OF_RE = re.compile(r"时点\s*([^，）]+)")
_RECEIPT_RE = re.compile(r"回执\s+(RCPT-[A-Za-z0-9-]+)")
_HEADING_RE = re.compile(r"^#{1,6}\s*(.+?)\s*$", re.MULTILINE)


def _read_text(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8-sig", errors="replace")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def discover(run_dir: Path) -> tuple[dict[str, Any], list[str]]:
    """按候选路径读已落盘产物；返回 (found, missing 说明)。"""
    found: dict[str, Any] = {}
    missing: list[str] = []
    for kind, candidates in ARTIFACT_CANDIDATES.items():
        hit = next((run_dir / rel for rel in candidates if (run_dir / rel).is_file()), None)
        if hit is None:
            missing.append(f"{kind} 未落盘（候选：{', '.join(candidates)}）")
            continue
        found[kind] = hit
    return found, missing


def run_meta(run_dir: Path, found: dict[str, Any]) -> dict[str, Any]:
    """从 run-state / manifest 还原题型、深度、题面与检索词。"""
    state = _read_json(run_dir / "run-state.json")
    manifest = _read_json(run_dir / "manifest.json")
    t1 = next((row for row in state.get("plan") or [] if row.get("id") == "t1"), {})
    summary = str(t1.get("summary") or "")
    intent = _group(re.compile(r"intent=([A-Za-z_]+)"), summary)
    depth = _group(re.compile(r"depth=([A-Za-z0-9]+)"), summary)
    raw_queries = _group(re.compile(r"queries=\[(.*?)\]"), summary)
    queries = [part.strip().strip("'\"") for part in raw_queries.split(",") if part.strip()]
    inp = manifest.get("input") or {}
    question = str(inp.get("question") or inp.get("original_question") or "")
    question_source = "manifest.input.question" if question else ""
    if not question and queries:
        question = queries[0]
        question_source = "run-state t1 queries[0]（题面未落盘，用首条检索词代题面）"
    return {
        "run_id": str(state.get("run_id") or run_dir.name),
        "status": str(state.get("status") or ""),
        "stored_validation": str((state.get("validation") or {}).get("status") or ""),
        "intent": intent,
        "depth": depth,
        "queries": queries,
        "question": question,
        "question_source": question_source,
        "plan": {"intent": intent or "report", "depth": depth or "L2"},
    }


def _group(pattern: re.Pattern[str], text: str, index: int = 1) -> str:
    match = pattern.search(text)
    return match.group(index) if match else ""


def parse_sources_from_report(report: str) -> list[dict[str, Any]]:
    """从报告「参考来源」反解析来源清单（无 sources.json 时的显式兜底）。"""
    if "## 参考来源" not in report:
        return []
    source_body = report.split("## 参考来源", 1)[1]
    sources: list[dict[str, Any]] = []
    for match in _SOURCE_ENTRY_RE.finditer(source_body):
        number, entry = int(match.group(1)), match.group(2).strip()
        url = _group(_URL_RE, entry, 0)
        tier = _group(_TIER_RE, entry)
        as_of = _group(_AS_OF_RE, entry).strip()
        receipt = _group(_RECEIPT_RE, entry)
        title = entry.split(" — ")[0]
        origin = "db" if url.startswith("pg://") else ("kb" if tier == "KB" else "web")
        sources.append({
            "n": number, "title": title, "url": url, "tier": tier,
            "as_of": as_of, "receipt": receipt, "origin": origin,
        })
    return sources


def _headings(text: str) -> list[str]:
    return [item.strip() for item in _HEADING_RE.findall(text or "")]


def stage_validate(report: str, meta: dict[str, Any]) -> dict[str, Any]:
    from utils.deep_research_engine import question_entities
    from utils.research_report_validation import (
        quality_profile,
        validate_research_report_full,
    )

    quality = quality_profile(meta["depth"] or "L2", meta["intent"] or None)
    entities = question_entities(meta["question"], meta["queries"])
    failures, disclosures = validate_research_report_full(
        report, quality=quality, required_entities=entities)
    return {
        "stage": "validate",
        "quality": quality,
        "required_entities": entities,
        "failures": failures,
        "disclosures": disclosures,
        "replay_status": "passed" if not failures else "failed",
        "stored_status": meta["stored_validation"],
        "consistent": (not failures) == (meta["stored_validation"] == "passed"),
    }


def stage_gap(report: str, notes: str, sources: list[dict[str, Any]],
              meta: dict[str, Any]) -> dict[str, Any]:
    from utils.deep_research_engine import build_gap_section

    rebuilt = build_gap_section(notes, None, meta["queries"], sources, None)
    rebuilt_bullets = [line.strip() for line in rebuilt.splitlines() if line.strip().startswith("-")]
    missing_bullets = [line for line in rebuilt_bullets if line not in report]
    has_gap_section = any(("缺口" in heading) for heading in _headings(report))
    return {
        "stage": "gap",
        "notes_used": bool(notes),
        "report_has_gap_section": has_gap_section,
        "rebuilt_bullets": len(rebuilt_bullets),
        "verbatim_not_in_report": missing_bullets,
        "rebuilt_chars": len(rebuilt),
    }


def stage_assemble(report: str, notes: str, sources: list[dict[str, Any]],
                   meta: dict[str, Any], write: bool) -> dict[str, Any]:
    from utils.deep_research_engine import (
        build_report_markdown,
        ensure_appendices,
    )

    reassembled = ensure_appendices(
        report, notes, None, meta["queries"], sources, plan=meta["plan"])
    body, _sep, source_part = report.partition("## 参考来源")
    regenerated = build_report_markdown(body.rstrip(), [dict(item) for item in sources])
    result: dict[str, Any] = {
        "stage": "assemble",
        "idempotent": reassembled == report,
        "appendices_added": [] if reassembled == report else
        [heading for heading in _headings(reassembled)
         if heading not in _headings(report)],
        # 参考来源之后仍有正文章节（如口径冲突卡）时，重建只保留来源前的正文，
        # 这里单独报出，避免把差异当成幂等通过。
        "post_source_headings": _headings(source_part),
        "report_chars": len(report),
        "reassembled_chars": len(reassembled),
        "regenerated_chars": len(regenerated),
        "regenerated_sources": len(parse_sources_from_report(regenerated)),
    }
    if write:
        out_dir = Path(meta["run_dir"]) / "replay"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "research-report.assembled.md").write_text(
            reassembled, encoding="utf-8")
        (out_dir / "research-report.regenerated.md").write_text(
            regenerated, encoding="utf-8")
        result["written"] = str(out_dir)
    return result


def stage_deck(run_dir: Path, found: dict[str, Any], sources: list[dict[str, Any]],
               meta: dict[str, Any], write: bool) -> dict[str, Any]:
    outline_path = found.get("outline")
    if outline_path:
        from utils.research_deck import build_research_deck, load_outline

        result = build_research_deck(
            load_outline(outline_path), sources,
            output_path=run_dir / "replay" / "deck" / "index.html",
            title=(meta["question"] or "")[:60],
        )
        return {
            "stage": "deck",
            "status": "rebuilt",
            "slide_count": result.get("slide_count"),
            "dropped_count": result.get("dropped_count"),
            "outline": str(outline_path),
        }
    deck_path = found.get("deck")
    if not deck_path:
        return {"stage": "deck", "status": "missing",
                "missing": ["deck/index.html 与 deck 大纲均未落盘"]}
    html = _read_text(deck_path)
    # 来源页脚的外链是证据定位，不算外链资源；只查 script/link/img 是否依赖公网。
    external = re.findall(
        r'<(?:script|link|img)[^>]*?(?:src|href)="(https?://[^"]+)"', html)
    slides = html.count('class="slide')
    return {
        "stage": "deck",
        "status": "persisted_only",
        "slide_count": slides,
        "source_rows": html.count('id="src-'),
        "external_assets": sorted(set(external))[:5],
        "missing": ["deck 大纲未落盘：无模型不可重建，仅校验已落盘 HTML"],
        "consistent": slides == 9 and not external,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="按 run_id 重放深度调研门禁")
    parser.add_argument("--run", required=True, help="runtime/skill-runs/<run_id> 目录")
    parser.add_argument("--stage", choices=("all", "validate", "gap", "assemble", "deck"),
                        default="all")
    parser.add_argument("--write", action="store_true", help="把装配产物写到 <run>/replay/")
    args = parser.parse_args()

    run_dir = Path(args.run)
    if not run_dir.is_absolute():
        run_dir = (PROJECT_ROOT / run_dir).resolve()
    found, missing = discover(run_dir)
    if "report" not in found:
        print(f"找不到已落盘报告：{run_dir / 'outputs/research-report.md'}", file=sys.stderr)
        return 2

    meta = run_meta(run_dir, found)
    meta["run_dir"] = str(run_dir)
    report = _read_text(found["report"])
    notes = _read_text(found["notes"]) if "notes" in found else ""
    missing = list(missing)
    sources: list[dict[str, Any]] = []
    source_origin = "sources.json"
    if "sources" in found:
        payload = _read_json(found["sources"])
        sources = list(payload.get("sources") or payload.get("items") or [])
        if not sources:
            missing.append(f"sources 文件为空/无 sources 键：{found['sources']}")
    if not sources:
        source_origin = "report_reference_parsed"
        sources = parse_sources_from_report(report)
        if sources:
            missing.append(f"sources 未落盘，已用报告参考来源反解析 {len(sources)} 条兜底"
                           "（tier/as_of/receipt 取自报告行，非原始 sources.json）")
    if not notes:
        missing.append("证据笔记未落盘（working/evidence-notes.md），缺口披露只能按报告原文复核")
    if "trace" not in found:
        missing.append("research_trace 未落盘，题型/深度改用 run-state t1 摘要还原")

    stages: dict[str, Any] = {}
    if args.stage in ("all", "validate"):
        stages["validate"] = stage_validate(report, meta)
    if args.stage in ("all", "gap"):
        stages["gap"] = stage_gap(report, notes, sources, meta)
    if args.stage in ("all", "assemble"):
        stages["assemble"] = stage_assemble(report, notes, sources, meta, args.write)
    if args.stage in ("all", "deck"):
        stages["deck"] = stage_deck(run_dir, found, sources, meta, args.write)

    result = {
        "run": meta["run_id"],
        "run_status": meta["status"],
        "question": meta["question"],
        "question_source": meta["question_source"],
        "intent": meta["intent"],
        "depth": meta["depth"],
        "queries": meta["queries"],
        "found": {key: str(path.relative_to(run_dir)) for key, path in found.items()},
        "missing": missing,
        "sources": {"count": len(sources), "origin": source_origin},
        "stages": stages,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
    replay_dir = run_dir / "replay"
    replay_dir.mkdir(parents=True, exist_ok=True)
    out_path = replay_dir / f"research-replay-{datetime.now():%Y%m%d-%H%M%S}.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "run": result["run"],
        "result_path": str(out_path),
        "missing": missing,
        "sources": result["sources"],
        "stages": {
            name: {key: value for key, value in stage.items()
                   if key in ("replay_status", "stored_status", "consistent", "idempotent",
                              "report_has_gap_section", "rebuilt_bullets", "notes_used",
                              "status", "slide_count", "appendices_added",
                              "post_source_headings")}
            for name, stage in stages.items()
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
