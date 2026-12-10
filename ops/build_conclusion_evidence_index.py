"""为报告生成“结论—证据”索引：结论 → 矩阵格 → 回执 → 原文。

纯本地重算，不联网、不调用模型。用法：
    ..\\Scripts\\python.exe -B ops/build_conclusion_evidence_index.py
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MATRIX = ROOT / "runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-matrix.json"
DEFAULT_REPORT = ROOT / "runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-report.md"
APPENDIX_TITLE = "## 附录：结论—证据索引"
CONCLUSION_PATTERN = re.compile(
    r"^- \*\*(?P<text>.+?)\*\*：(?P<judgement>.+?)，证据：(?P<receipt>[^，]+)，"
    r"置信度：(?P<confidence>.+)$")


def _receipts(cell: dict[str, Any]) -> list[str]:
    raw = cell.get("receipt_id")
    if isinstance(raw, list):
        return [str(item) for item in raw if item]
    return [str(raw)] if raw else []


def _pick_cell(cells: list[dict[str, Any]], model: str, dimension: str,
               receipt: str = "") -> dict[str, Any] | None:
    candidates = [
        cell for cell in cells
        if cell.get("model") == model and cell.get("dimension") == dimension
    ]
    if receipt:
        exact = [cell for cell in candidates if receipt in _receipts(cell)]
        if exact:
            candidates = exact
    trims = [cell for cell in candidates if cell.get("level") == "trim"]
    return (trims or candidates or [None])[0]


def _source(evidence: dict[str, Any], cell: dict[str, Any], car_id: str) -> str:
    for key in ("source_url", "url_or_record_id"):
        value = str(evidence.get(key) or "")
        if value.startswith("http"):
            return value
    quote = str(evidence.get("quote") or "")
    if str(evidence.get("source_type") or "") == "structured":
        match = re.search(r'"pz_name"\s*:\s*"([^"]+)"', quote)
        pz_name = match.group(1) if match else str(cell.get("measure_basis") or "")
        table = "miit.ods_pz_detail_info"
        note = str(cell.get("note") or "")
        if "miit." in note:
            table = note.split("miit.", 1)[1].split("｜", 1)[0].strip()
            table = f"miit.{table}"
        return f"{table} | car_id={car_id or '未知'}; pz_name={pz_name or '未知'}"
    return str(evidence.get("source_name") or cell.get("source_url") or "未知来源")


def _clip(text: Any, limit: int = 120) -> str:
    value = " ".join(str(text or "").replace("\\n", " ").split())
    return value if len(value) <= limit else value[:limit] + "…"


def _cell(text: Any) -> str:
    """Markdown 表格转义：竖线会拆列，换行统一压平。"""
    return " ".join(str(text or "").replace("\\n", " ").split()).replace("|", "\\|")


def build_index(matrix: dict[str, Any], report: str) -> dict[str, Any]:
    cells = [cell for cell in (matrix.get("cells") or []) if isinstance(cell, dict)]
    evidence = {str(item.get("id")): item for item in (matrix.get("evidence") or [])
                if isinstance(item, dict)}
    models = {str(item.get("name")): item for item in (matrix.get("models") or [])
              if isinstance(item, dict)}
    target = str(matrix.get("target_model") or "")
    conclusions = []
    for line in report.splitlines():
        match = CONCLUSION_PATTERN.match(line.strip())
        if not match:
            continue
        text = match.group("text")
        model = text.split("在", 1)[0].strip()
        dimension_match = re.search(r"在(.+?)为", text)
        dimension = dimension_match.group(1).strip() if dimension_match else ""
        conclusions.append({
            "text": text,
            "judgement": match.group("judgement").strip(),
            "receipt": match.group("receipt").strip(),
            "confidence": match.group("confidence").strip(),
            "model": model,
            "dimension": dimension,
        })

    rows = []
    failures = []
    for number, item in enumerate(conclusions, 1):
        primary = _pick_cell(cells, item["model"], item["dimension"], item["receipt"])
        target_cell = None
        if target and target != item["model"]:
            target_cell = _pick_cell(cells, target, item["dimension"])
        receipt_ids = []
        if primary:
            receipt_ids.extend(_receipts(primary))
        if target_cell:
            receipt_ids.extend(_receipts(target_cell))
        if item["receipt"] not in receipt_ids:
            receipt_ids.insert(0, item["receipt"])
        receipt_ids = list(dict.fromkeys(receipt_ids))
        evidence_rows = [evidence.get(rid) for rid in receipt_ids]
        if not primary or any(ev is None for ev in evidence_rows):
            missing = []
            if not primary:
                missing.append("无矩阵格")
            if any(ev is None for ev in evidence_rows):
                missing.append("缺回执")
            failures.append({"number": number, "text": item["text"], "reason": "、".join(missing)})
            rows.append({"number": number, **item, "drillable": False, "reason": "、".join(missing)})
            continue
        quotes = [str(ev.get("quote") or "") for ev in evidence_rows]
        if not all(quote.strip() for quote in quotes):
            failures.append({"number": number, "text": item["text"], "reason": "回执无原文"})
            rows.append({"number": number, **item, "drillable": False, "reason": "回执无原文"})
            continue
        model_info = models.get(str(primary.get("model"))) or {}
        car_id = str((model_info.get("car_ids") or [""])[0])
        target_car_id = ""
        if target_cell:
            target_model_info = models.get(str(target_cell.get("model"))) or {}
            target_car_id = str((target_model_info.get("car_ids") or [""])[0])
        rows.append({
            "number": number,
            **item,
            "drillable": True,
            "cell": f"{primary.get('model')} / {primary.get('dimension')}",
            "receipts": receipt_ids,
            "target_cell": (f"{target_cell.get('model')} / {target_cell.get('dimension')}"
                            if target_cell else "同格"),
            "quotes": [_clip(quote, 160) for quote in quotes],
            "source": _source(evidence_rows[0], primary, car_id),
            "target_source": (_source(evidence_rows[-1], target_cell, target_car_id)
                              if target_cell else ""),
            "retrieved_at": str(evidence_rows[0].get("retrieved_at") or ""),
            "as_of": str(primary.get("as_of") or ""),
            "tier": str(primary.get("source_tier") or evidence_rows[0].get("source_tier") or ""),
        })
    return {
        "total": len(conclusions),
        "drillable": len([row for row in rows if row.get("drillable")]),
        "rate": (len([row for row in rows if row.get("drillable")]) / len(conclusions)
                 if conclusions else 0.0),
        "failures": failures,
        "rows": rows,
    }


def render_appendix(index: dict[str, Any]) -> str:
    lines = [APPENDIX_TITLE, "",
             f"> 纯本地重算；共 {index['total']} 条结论，可下钻 {index['drillable']} 条"
             f"（{index['rate']:.0%}），不可下钻 {len(index['failures'])} 条。",
             "> 比较类结论同时列出目标车同维度回执；来源为本地表+主键或 source_url。", "",
             "| 编号 | 结论 | 判断 | 矩阵格 | 回执 | 原文片段 | 来源 | 时点 | Tier |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for row in index["rows"]:
        if not row.get("drillable"):
            lines.append(
                f"| C{row['number']:02d} | {_clip(row['text'], 60)} | {row['judgement']} | — | — | — | — | — | — |")
            continue
        receipt = " / ".join(row["receipts"])
        quote = "<br>".join(row["quotes"])
        source = row["source"]
        if row.get("target_source") and row["target_source"] != source:
            source = f"{source}<br>目标：{row['target_source']}"
        lines.append(
            f"| C{row['number']:02d} | {_cell(_clip(row['text'], 60))} | {_cell(row['judgement'])} | "
            f"{_cell(row['cell'])} | {_cell(receipt)} | {_cell(quote)} | {_cell(source)} | "
            f"{_cell(row['retrieved_at'])} / {_cell(row['as_of'])} | {_cell(row['tier'])} |")
    if index["failures"]:
        lines.extend(["", "### 不可下钻清单", "",
                      "| 编号 | 结论 | 原因 |", "| --- | --- | --- |"])
        for item in index["failures"]:
            lines.append(f"| C{item['number']:02d} | {_clip(item['text'], 60)} | {item['reason']} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    matrix = json.loads(DEFAULT_MATRIX.read_text(encoding="utf-8"))
    report = DEFAULT_REPORT.read_text(encoding="utf-8")
    index = build_index(matrix, report)
    prefix = report.split(APPENDIX_TITLE, 1)[0].rstrip() + "\n\n"
    DEFAULT_REPORT.write_text(prefix + render_appendix(index), encoding="utf-8")
    print(json.dumps({key: index[key] for key in ("total", "drillable", "rate", "failures")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
