"""交付门禁阻断分支的「部分交付」报告与未通过项明细。

门禁只决定能不能标「已通过」，不决定有没有东西可看：即使矩阵/七段报告没过，
本轮已经取到的板块证据、已确认事实、缺口清单与未通过项仍然要落盘并展示，
明确标注「部分交付 · 未通过校验 · 仅供内部参考」，不冒充正式交付。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

PARTIAL_REPORT_NAME = "benchmark-partial-report.md"

BOARD_LABELS = {
    "powertrain": "动力与续航",
    "price": "价格与权益",
    "size": "尺寸与空间",
    "adas": "智驾硬件",
    "chassis": "底盘与制动",
    "cockpit": "智能座舱",
    "reputation": "口碑",
}

# 页面标准板块顺序：没有证据的板块也要列出来，明确写「未产出」。
STANDARD_BOARDS = ("powertrain", "price", "size", "adas", "chassis", "cockpit", "reputation")

_MATRIX = "矩阵"
_CONCLUSION = "结论"
_SECTION = "结构"
_DEPTH = "深度"
_COVERAGE = "覆盖"
_CHAIN = "检索链路"
_CHAIN_DEFECT = "检索链路缺陷"
_SALES = "口径"
_ASSEMBLY = "装配"

# 这些类别只影响报告完整性/数据边界，不参与交付门禁通过与否。
_NON_BLOCKING_CATEGORIES = {_COVERAGE, _ASSEMBLY, _CHAIN_DEFECT}


def is_blocking_failure(item: dict[str, Any]) -> bool:
    """判断一条未通过项是否真的阻断交付（覆盖不足/装配缺陷不阻断）。"""

    if isinstance(item, dict) and isinstance(item.get("blocking"), bool):
        return item["blocking"]
    return str((item or {}).get("category") or "") not in _NON_BLOCKING_CATEGORIES


def split_gate_failures(
    failures: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把未通过项拆成（阻断项, 不拦交付项），供报告与页面分组展示。"""

    blocking: list[dict[str, Any]] = []
    advisory: list[dict[str, Any]] = []
    for item in failures or []:
        (blocking if is_blocking_failure(item) else advisory).append(item)
    return blocking, advisory


def collect_chain_defects(report_check: dict[str, Any]) -> list[dict[str, Any]]:
    """检索链路缺陷：空查询等不拦交付项，与数据缺口分开计数。"""

    from utils.benchmark_chain import split_chain_issues

    check = report_check if isinstance(report_check, dict) else {}
    _, defects = split_chain_issues(check)
    return [{
        "category": _CHAIN_DEFECT,
        "code": f"chain-defect-{index}",
        "title": text,
        "detail": "查询词为空·已拦截；不拦交付",
        "missing": "无（程序参数问题，非库内无数据）",
        "refs": [],
        "blocking": False,
    } for index, text in enumerate(defects, 1)]


def _board_label(key: str) -> str:
    return BOARD_LABELS.get(str(key or ""), str(key or "未标注板块"))


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def collect_gate_failures(report_check: dict[str, Any]) -> list[dict[str, Any]]:
    """把 report_check 拆成逐条未通过项，供接口与界面直接展示。

    每条都带：类别（矩阵/结论/覆盖/深度/结构/检索链路/口径/装配）、
    具体哪一条、缺什么、以及可回溯的引用（回执编号 / 缺失段落 / 实际执行内容）。
    """

    check = report_check if isinstance(report_check, dict) else {}
    failures: list[dict[str, Any]] = []

    def add(
        category: str,
        code: str,
        title: str,
        detail: str = "",
        missing: str = "",
        refs: list[str] | None = None,
    ) -> None:
        failures.append({
            "category": category,
            "code": code,
            "title": title,
            "detail": str(detail or ""),
            "missing": str(missing or ""),
            "refs": [str(item) for item in (refs or []) if str(item or "").strip()],
            "blocking": category not in _NON_BLOCKING_CATEGORIES,
        })

    for index, item in enumerate(check.get("matrix_failures") or [], 1):
        text = str(item)
        missing = ""
        if text.startswith("矩阵读取失败"):
            missing = "完整可解析的 outputs/benchmark-matrix.json（本次写入中途截断）"
        elif "未找到" in text:
            missing = "outputs/benchmark-matrix.json"
        elif "补证" in text:
            missing = "矩阵/报告中对联网补证回执或来源 URL 的引用"
        add(_MATRIX, f"matrix-{index}", text, detail=text, missing=missing)

    sections = check.get("sections") if isinstance(check.get("sections"), dict) else {}
    for index, name in enumerate(sections.get("missing") or [], 1):
        add(
            _SECTION,
            f"section-missing-{index}",
            f"七段结构缺失：{name}",
            detail="报告未产出该段",
            missing=f"报告的「{str(name).split(' ', 1)[-1]}」段",
        )
    for index, name in enumerate(sections.get("empty") or [], 1):
        add(
            _SECTION,
            f"section-empty-{index}",
            f"七段结构空段：{name}",
            detail="段落存在但没有正文",
            missing=f"「{str(name).split(' ', 1)[-1]}」段的正文内容",
        )

    conclusions = check.get("conclusions") if isinstance(check.get("conclusions"), dict) else {}
    checked = _int(conclusions.get("checked"))
    if check and checked == 0:
        add(
            _CONCLUSION,
            "conclusion-none",
            "未识别到可校验的 So What 结论",
            detail="报告里没有任何一条可回溯到矩阵回执的结论",
            missing="至少 1 条结论先行的 So What 判断，且每条可回溯到矩阵回执",
        )
    for item in conclusions.get("items") or []:
        if not isinstance(item, dict) or item.get("passed"):
            continue
        issues = [str(issue) for issue in item.get("issues") or []]
        add(
            _CONCLUSION,
            f"conclusion-{item.get('index')}",
            f"结论 {item.get('index')} 未通过：{'；'.join(issues) or '证据不足'}",
            detail=str(item.get("text") or ""),
            missing="该结论对应的矩阵单元格与回执编号",
            refs=[str(ref) for ref in item.get("receipt_ids") or []],
        )

    depth = check.get("depth") if isinstance(check.get("depth"), dict) else {}
    depth_metrics = {
        "章节数不足": ("chapters", "章", "至少 5 章正文"),
        "表格数不足": ("tables", "张", "至少 5 张数据表"),
        "含表章节不足": ("chapters_with_table", "章", "至少 5 章带表"),
        "场景推演不足": ("scenarios", "段", "至少 3 段场景推演"),
        "判定矩阵不足": ("verdict_rows", "行", "至少 6 行判定、覆盖 2 类以上结论"),
        "派生指标不足": ("derived_rows", "行", "至少 4 行可复算派生指标"),
    }
    for index, issue in enumerate(depth.get("failures") or [], 1):
        text = str(issue)
        key = next((name for name in depth_metrics if text.startswith(name)), "")
        actual = depth.get(depth_metrics[key][0]) if key else None
        add(
            _DEPTH,
            f"depth-{index}",
            text,
            detail=(
                f"本轮实际：{actual}{depth_metrics[key][1]}"
                if key and actual is not None else ""
            ),
            missing=depth_metrics[key][2] if key else "",
        )

    sales_labels = check.get("sales_labels") if isinstance(check.get("sales_labels"), dict) else {}
    for index, issue in enumerate(sales_labels.get("issues") or [], 1):
        add(_SALES, f"sales-{index}", f"月销量口径：{issue}", missing="销量口径标注（车型/月份/批次）")

    assembly_defects = check.get("assembly_defects") or []
    for index, item in enumerate(assembly_defects, 1):
        if not isinstance(item, dict):
            continue
        add(
            _ASSEMBLY,
            f"assembly-{index}",
            str(item.get("message") or item.get("code") or "装配缺陷"),
            detail=str(item.get("fix") or ""),
            missing=str(item.get("path") or "矩阵内回执引用"),
        )

    for index, issue in enumerate(check.get("coverage_failures") or [], 1):
        add(
            _COVERAGE,
            f"coverage-{index}",
            str(issue),
            detail="覆盖不足不拦交付，但报告必须写数据边界声明",
            missing="对应板块的缺口清单与数据边界声明",
        )

    from utils.benchmark_chain import split_chain_issues

    blocking_chain, _ = split_chain_issues(check)
    for index, issue in enumerate(blocking_chain, 1):
        add(_CHAIN, f"chain-{index}", str(issue), missing="三级检索链路完成记录")
    return failures


def failure_summary(failures: list[dict[str, Any]]) -> dict[str, int]:
    """按类别统计未通过项，界面标题与报告摘要共用同一口径。"""

    counts: dict[str, int] = {}
    for item in failures:
        category = str(item.get("category") or "其他")
        counts[category] = counts.get(category, 0) + 1
    return counts


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "_无记录_"
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(cell).replace("|", "／") for cell in row) + " |")
    return "\n".join(lines)


def _confirmed_cells(root: Path) -> list[dict[str, Any]]:
    """已确认事实：优先交付矩阵，其次 working/cells.json，最后矩阵分片。"""

    def _cells_of(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict) and isinstance(payload.get("cells"), list):
            return [item for item in payload["cells"] if isinstance(item, dict)]
        return []

    rows = _cells_of(_read_json(root / "outputs" / "benchmark-matrix.json"))
    if not rows:
        rows = _cells_of(_read_json(root / "working" / "cells.json"))
    if not rows:
        try:
            from utils.benchmark_matrix_guard import collect_matrix_from_shards

            merged, _info = collect_matrix_from_shards(root)
            rows = _cells_of(merged)
        except Exception:  # noqa: BLE001 - 分片不可用不影响部分交付生成
            rows = []
    return [
        item for item in rows
        if str(item.get("status") or "") == "confirmed"
        and str(item.get("value") or "").strip() not in {"", "na", "insufficient"}
    ]


def _board_rows(dag_result: dict[str, Any]) -> list[list[str]]:
    evidence = dag_result.get("evidence") if isinstance(dag_result.get("evidence"), list) else []
    grouped: dict[str, dict[str, int]] = {}
    for item in evidence:
        if not isinstance(item, dict):
            continue
        board = str(item.get("board") or "")
        bucket = grouped.setdefault(board, {"total": 0, "valid": 0, "aux": 0})
        bucket["total"] += 1
        relevance = str(item.get("relevance") or "")
        if relevance == "有效证据":
            bucket["valid"] += 1
        elif relevance == "辅助证据":
            bucket["aux"] += 1
    rows: list[list[str]] = []
    for board in list(STANDARD_BOARDS) + [key for key in grouped if key not in STANDARD_BOARDS]:
        bucket = grouped.get(board)
        if bucket:
            status = "已产出证据" if bucket["valid"] else "仅有辅助证据"
            rows.append([
                _board_label(board), status, str(bucket["total"]),
                str(bucket["valid"]), str(bucket["aux"]),
            ])
        elif board in STANDARD_BOARDS:
            rows.append([_board_label(board), "未产出", "0", "0", "0"])
    return rows


def build_partial_report(
    *,
    run_id: str,
    question: str,
    root: Path,
    report_check: dict[str, Any],
    dag_result: dict[str, Any] | None,
    retrieval_chain: dict[str, Any] | None,
    failures: list[dict[str, Any]] | None = None,
    elapsed_ms: int = 0,
) -> str:
    """生成「部分交付」报告：已完成的板块、已确认事实、缺口、未通过项明细。"""

    check = report_check if isinstance(report_check, dict) else {}
    dag = dag_result if isinstance(dag_result, dict) else {}
    failures = failures if failures is not None else collect_gate_failures(check)
    counts = failure_summary(failures)
    chain_defects = collect_chain_defects(check)
    evidence = [item for item in dag.get("evidence") or [] if isinstance(item, dict)]
    gaps = [str(item) for item in dag.get("gaps") or [] if str(item or "").strip()]
    cells = _confirmed_cells(root)
    minutes, seconds = divmod(max(0, int(elapsed_ms)) // 1000, 60)
    duration = f"{minutes} 分 {seconds} 秒" if elapsed_ms else "—"
    category_text = "、".join(f"{name} {count} 项" for name, count in counts.items()) or "校验未通过"

    lines = [
        "# 部分交付 · 未通过校验 · 仅供内部参考",
        "",
        f"- 运行编号：`{run_id}`",
        f"- 问题：{question or '—'}",
        f"- 用时：{duration}",
        f"- 未通过项：{len(failures)} 项（{category_text}）",
        f"- 检索链路缺陷：{len(chain_defects)} 条（不拦交付，与数据缺口分开计数）",
        "",
        "> 本轮已完成取证，但未通过交付门禁，以下内容**不能作为正式对外结论**。",
        "> 门禁只决定能否标「已通过」，不决定有没有东西可看；补齐下方未通过项后重跑即可生成正式报告。",
        "",
        "## 一、未通过项明细",
        "",
    ]
    blocking, advisory = split_gate_failures(failures)
    for label, group in (("阻断项", blocking), ("不拦交付项", advisory)):
        lines.append(f"### {label}（{len(group)} 项）")
        lines.append("")
        if group:
            lines.append(_table(
                ["类别", "未通过项", "缺什么", "引用/说明"],
                [[item["category"], item["title"], item["missing"] or "—",
                  "；".join(item["refs"]) or item["detail"] or "—"] for item in group],
            ))
        else:
            lines.append("_无_")
        lines.append("")

    lines.extend(["", "## 二、已完成的板块", ""])
    lines.append(_table(["板块", "状态", "证据条数", "有效证据", "辅助证据"], _board_rows(dag)))

    lines.extend(["", f"## 三、已确认事实（{len(cells)} 条，均可回溯回执）", ""])
    lines.append(_table(
        ["车型", "指标", "取值", "回执", "来源层级"],
        [[
            str(item.get("model") or ""),
            str(item.get("dimension") or ""),
            f"{item.get('value')}{item.get('unit') or ''}",
            str(item.get("receipt_id") or "—"),
            str(item.get("source_tier") or "—"),
        ] for item in cells[:120]],
    ))
    if len(cells) > 120:
        lines.append(f"\n_仅列前 120 条，共 {len(cells)} 条。_")

    valid_evidence = [item for item in evidence if item.get("relevance") == "有效证据"]
    lines.extend(["", f"## 四、已确认证据摘录（有效证据 {len(valid_evidence)} 条）", ""])
    lines.append(_table(
        ["板块", "事实", "原文摘录", "来源", "回执"],
        [[
            _board_label(item.get("board") or ""),
            str(item.get("summary") or ""),
            str(item.get("quote") or "—")[:160],
            str(item.get("source_name") or item.get("url_or_record_id") or "—")[:80],
            "、".join(str(ref) for ref in item.get("receipt_ids") or []) or "—",
        ] for item in valid_evidence[:60]],
    ))
    if len(valid_evidence) > 60:
        lines.append(f"\n_仅列前 60 条，共 {len(valid_evidence)} 条。_")

    lines.extend(["", f"## 五、数据缺口（{len(gaps)} 条）", ""])
    lines.extend([f"{index}. {item}" for index, item in enumerate(gaps, 1)] or ["_无_"])

    lines.extend(["", f"## 六、检索链路缺陷（{len(chain_defects)} 条，不拦交付）", ""])
    if chain_defects:
        lines.extend(
            f"{index}. {item['title']}" for index, item in enumerate(chain_defects, 1)
        )
    else:
        lines.append("_无_")
    lines.append("")
    lines.append("口径：这类缺陷是程序生成空查询导致的链路问题，不是库内无数据，也不拦交付；数据缺口见上一节。")

    chain = retrieval_chain if isinstance(retrieval_chain, dict) else {}
    lines.extend(["", "## 七、检索边界", ""])
    stages = chain.get("stages") if isinstance(chain.get("stages"), list) else []
    if stages:
        lines.append(_table(
            ["层级", "查询次数", "有命中", "含0命中", "有失败"],
            [[
                str(stage.get("label") or stage.get("key") or ""),
                str(stage.get("attempted") or 0),
                "是" if stage.get("hit") else "否",
                "是" if stage.get("empty") else "否",
                "是" if stage.get("failed") else "否",
            ] for stage in stages],
        ))
    else:
        lines.append("_检索台账缺失_")

    lines.extend([
        "",
        "## 八、下一步",
        "",
        "1. 按「一、未通过项明细」逐条补齐（矩阵文件截断、七段报告未产出是本次的主要阻断原因）。",
        "2. 补齐后重新运行；通过门禁的运行才会登记为正式交付。",
        f"3. 本报告生成时间：{datetime.now().isoformat(timespec='seconds')}。",
        "",
    ])
    return "\n".join(lines)


def write_partial_report(root: Path, markdown: str) -> Path:
    """把部分交付报告写入运行工作区 outputs/，返回路径。"""

    path = Path(root) / "outputs" / PARTIAL_REPORT_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")
    return path


def build_timeout_delivery(
    *,
    run_id: str,
    question: str,
    root: Path,
    stage: str,
    timeout_seconds: int,
    elapsed_ms: int = 0,
    dag_result: dict[str, Any] | None = None,
    retrieval_chain: dict[str, Any] | None = None,
    completed_stages: list[str] | None = None,
) -> dict[str, Any]:
    """阶段预算到点后的统一收口：转部分交付，不无限等待。

    与门禁未通过共用同一份报告结构；差异只在未通过项里写明超时阶段与预算，
    便于后续按 run_id 续跑时直接定位卡点。
    """

    done = "、".join(completed_stages or []) or "无"
    reason = (
        f"{stage} 阶段超过 {timeout_seconds}s（已完成阶段：{done}）；"
        "到点按部分交付收口，未完成部分不冒充已通过"
    )
    report_check = {
        "matrix_failures": [reason],
        "sections": {"missing": [], "empty": []},
        "conclusions": {"checked": 0, "passed": 0, "items": []},
        "depth": {},
        "sales_labels": {},
        "assembly_defects": [],
        "coverage_failures": [],
        "chain_failures": [],
    }
    return build_blocked_delivery(
        run_id=run_id,
        question=question,
        root=root,
        report_check=report_check,
        dag_result=dag_result,
        retrieval_chain=retrieval_chain,
        elapsed_ms=elapsed_ms,
    )


def build_blocked_delivery(
    *,
    run_id: str,
    question: str,
    root: Path,
    report_check: dict[str, Any],
    dag_result: dict[str, Any] | None,
    retrieval_chain: dict[str, Any] | None,
    elapsed_ms: int = 0,
) -> dict[str, Any]:
    """阻断分支的统一产出：部分交付报告 + 未通过项 + 展示用摘要。"""

    failures = collect_gate_failures(report_check)
    markdown = build_partial_report(
        run_id=run_id,
        question=question,
        root=root,
        report_check=report_check,
        dag_result=dag_result,
        retrieval_chain=retrieval_chain,
        failures=failures,
        elapsed_ms=elapsed_ms,
    )
    path = write_partial_report(root, markdown)
    dag = dag_result if isinstance(dag_result, dict) else {}
    evidence = [item for item in dag.get("evidence") or [] if isinstance(item, dict)]
    confirmed = _confirmed_cells(root)
    chain_defects = collect_chain_defects(report_check)
    return {
        "answer": markdown,
        "gate_failures": failures,
        "failure_counts": failure_summary(failures),
        "chain_defects": chain_defects,
        "chain_defect_count": len(chain_defects),
        "partial_report": {
            "path": str(path),
            "filename": PARTIAL_REPORT_NAME,
            "markdown": markdown,
            "label": "部分交付 · 未通过校验 · 仅供内部参考",
        },
        "partial_summary": {
            "evidence_count": len(evidence),
            "valid_evidence_count": len(
                [item for item in evidence if item.get("relevance") == "有效证据"]
            ),
            "confirmed_fact_count": len(confirmed),
            "gap_count": len([item for item in dag.get("gaps") or [] if item]),
            "chain_defect_count": len(chain_defects),
        },
    }
