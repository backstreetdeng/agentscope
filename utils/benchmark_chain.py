"""竞品对标检索链路台账：知识库 → 正式业务库 → 联网补证。

为什么要单独建台账：链路环节散在 DAG 和 ReAct 两层，模型可以"没查知识库直接写报告"，
也可以"知识库 0 命中后不联网"，这些跳步目前只靠人记得。本模块做三件事：
1. 把每一次检索（不论 DAG 节点还是 ReAct 直接调用）都编成一条 ``RCPT-RET-*``
   记录：查询词、工具/源、返回条数、时间、命中/0 命中/失败；
2. 校验"该走的环节有没有走、该留的痕迹有没有留"，跳步直接判失败；
3. 把记录编号回填到 DAG 节点，保证页面上看到的那个点能在台账里反查到同一行。

0 命中不是失败，是正式结果：它照样有编号、有查询词、有返回条数（0），
只比命中少一个数字。真正严重的是"走了却没落记录"——那才是链路断点。

不判断答得准不准——数据不达标是允许的，环节缺失不允许。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from utils.benchmark_research_dag import (
    WEB_SEARCH_TOOLS,
    domain,
    save,
    tool_basename,
    usable_reader_text,
)

KNOWLEDGE_TOOL = "knowledge_search"
WEB_TOOLS = {
    "any_search", "tavily_search", "agent_reach_search", "web_fetch",
    "playwright_scraper", "firecrawl_scraper",
}
READER_TOOLS = {"web_fetch", "playwright_scraper", "firecrawl_scraper"}
BUSINESS_DOMAINS = ("miit", "sales", "policy", "reputation")
CHAIN_DOMAINS = ("knowledge", *BUSINESS_DOMAINS, "internet")
CHAIN_SCOPE = CHAIN_DOMAINS
DAG_NODE_PATTERN = re.compile(r"research_node=(R\d+)")
COUNT_PATTERNS = (
    re.compile(r"(?:^|[;\s])count=(\d+)"),
    re.compile(r"(?:^|[;\s])total=(\d+)"),
    re.compile(r"(?:^|[;\s])rows=(\d+)"),
    re.compile(r"(?:^|[;\s])records=(\d+)"),
    re.compile(r"(?:^|[;\s])results=(\d+)"),
    re.compile(r"(?:^|[;\s])hits=(\d+)"),
)
QUERY_PATTERNS = (
    re.compile(r"(?:^|[;\s])query=([^;]+)"),
    re.compile(r"(?:^|[;\s])keyword=([^;]+)"),
    re.compile(r"(?:^|[;\s])model=([^;]+)"),
    re.compile(r"(?:^|[;\s])car_id=([^;]+)"),
    re.compile(r"(?:^|[;\s])url=([^;]+)"),
)
_RECEIPT_COUNT_KEYS = ("items", "comparisons", "records", "rows", "data", "points", "series", "results")
_RECEIPT_TOTAL_KEYS = ("total_count", "total", "count", "total_models")


def _parse_query(detail: str) -> str:
    text = detail or ""
    # MCP 直调事件常写成 params={'keyword': '零跑', 'limit': 20}，先解出参数再走通用模式。
    params_match = re.search(r"params=(\{.*\})", text)
    if params_match:
        for key in ("keyword", "model", "query", "q", "url", "car_id"):
            match = re.search(rf"['\"]{key}['\"]\s*:\s*['\"]([^'\"]+)", params_match.group(1))
            if match:
                return match.group(1).strip()[:160]
    for pattern in QUERY_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(1).strip()[:160]
    return ""


def _parse_count(detail: str) -> int | None:
    for pattern in COUNT_PATTERNS:
        match = pattern.search(detail or "")
        if match:
            return int(match.group(1))
    return None


def _query_from_args(args: Any, fallback: str = "") -> str:
    if isinstance(args, dict):
        for key in ("query", "keyword", "model", "car_id", "url", "q"):
            value = args.get(key)
            if value not in (None, ""):
                return str(value)[:160]
        if args:
            return json.dumps(args, ensure_ascii=False)[:160]
    return str(fallback or "")[:160]


def _count_from_receipt(tool: str, receipt: Any) -> int | None:
    """从回执文件判定返回条数；结构化回执取条数，精读回执取 1/0 篇正文。"""
    if not receipt:
        return None
    path = Path(str(receipt))
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    # 工具报错回执也是“有结果”：结果是 0 条，不能当成未落条数。
    if text.lstrip().startswith("Error executing tool"):
        return 0
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        status = str(data.get("status") or "").lower()
        if status in {"no_data", "not_found", "empty", "error", "failed"}:
            return 0
        if data.get("matched") is False and isinstance(data.get("candidate_matches"), list):
            return len(data["candidate_matches"])
        for key in _RECEIPT_COUNT_KEYS:
            value = data.get(key)
            if isinstance(value, list):
                return len(value)
        for key in _RECEIPT_TOTAL_KEYS:
            value = data.get(key)
            if isinstance(value, int):
                return value
    if tool in WEB_SEARCH_TOOLS:
        web_ids = set(re.findall(r"RCPT-(?:WEB|RET)-[0-9A-Z]+-\d+", text))
        if web_ids:
            return len(web_ids)
        numbered = re.findall(r"(?m)^\s*\d+[.、]\s+\S", text)
        if numbered:
            return len(numbered)
    if tool in READER_TOOLS:
        return 1 if usable_reader_text(text) else 0
    return None


EMPTY_QUERY_MARKERS = ("缺查询词", "查询词为空", "empty_query", "empty query")


def is_empty_query_issue(text: Any) -> bool:
    """判断一条链路问题是否属于「查询词为空」这一类不拦交付缺陷。"""

    low = str(text or "").lower()
    return any(marker in low for marker in EMPTY_QUERY_MARKERS)


def split_chain_issues(chain: dict[str, Any]) -> tuple[list[str], list[str]]:
    """把链路问题拆成（阻断失败, 不拦交付缺陷）；兼容旧台账的 failures 字段。"""

    source_failures = chain.get("failures")
    if not isinstance(source_failures, list):
        source_failures = chain.get("chain_failures") or []
    source_defects = chain.get("defects")
    if not isinstance(source_defects, list):
        source_defects = chain.get("chain_defects") or []
    failures = [str(item) for item in source_failures]
    defects = [str(item) for item in source_defects]
    blocking: list[str] = []
    for item in failures:
        if is_empty_query_issue(item):
            if item not in defects:
                defects.append(item)
        else:
            blocking.append(item)
    return blocking, defects


def normalize_chain_issues(chain: dict[str, Any]) -> dict[str, Any]:
    """按新口径重排旧台账：空查询只进 defects，不再参与 passed。"""

    if not isinstance(chain, dict):
        return chain
    blocking, defects = split_chain_issues(chain)
    chain["failures"] = blocking
    chain["defects"] = defects
    chain["passed"] = not blocking
    summary = chain.get("summary")
    if isinstance(summary, dict):
        summary["defects"] = len(defects)
    return chain


def _status(value: str) -> str:
    low = str(value or "").lower()
    if low.startswith("skipped_") or low == "skipped":
        return "skipped"
    if low in ("success", "ok", "completed", "hit"):
        return "hit"
    if low in ("knowledge_empty", "no_data", "empty", "zero", "ambiguous", "irrelevant"):
        return "empty"
    if low == "timeout":
        return "error"  # 超时算“没查成”，不得冒充 0 命中
    if low == "knowledge_deprecated":
        return "deprecated"
    return "error"


def _dag_nodes(dag_result: dict[str, Any]) -> tuple[list[dict[str, Any]], Path | None]:
    """优先从 DAG 状态文件读取节点；测试/最终载荷可直接传 nodes 或 ledger。"""
    research = dag_result.get("research") if isinstance(dag_result, dict) else None
    path = Path(str((research or {}).get("path") or ""))
    if path.is_file():
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            nodes = state.get("nodes")
            if isinstance(nodes, list) and nodes:
                return nodes, path
        except (OSError, ValueError, TypeError):
            pass
    nodes = dag_result.get("nodes") if isinstance(dag_result, dict) else None
    if isinstance(nodes, list) and nodes:
        return nodes, path if path.is_file() else None
    ledger = dag_result.get("ledger") if isinstance(dag_result, dict) else None
    if isinstance(ledger, list):
        return [
            {
                "id": row.get("receipt_id"),
                "tool": row.get("tool_full") or row.get("tool"),
                "domain": row.get("domain"),
                "args": row.get("args"),
                "question": row.get("question"),
                "status": row.get("status"),
                "hits": row.get("hits"),
                "receipt": row.get("receipt"),
                "retrieved_at": row.get("retrieved_at"),
                "board": row.get("board"),
            }
            for row in ledger
            if isinstance(row, dict)
        ], None
    return [], path if path.is_file() else None


def _records_from_dag(
    nodes: list[dict[str, Any]], event_times: dict[str, str],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for node in nodes:
        status = str(node.get("status") or "pending")
        if status in ("pending",):
            continue  # 从未执行的节点不算"走了"。
        tool = tool_basename(str(node.get("tool") or ""))
        if not tool:
            continue
        node_id = str(node.get("id") or "")
        hits = node.get("hits")
        count = hits if isinstance(hits, int) else None
        basis = "dag_hits" if count is not None else ""
        if count is None:
            count = _count_from_receipt(tool, node.get("receipt"))
            basis = "receipt" if count is not None else ""
        if count is None and status in ("failed", "error"):
            count, basis = 0, "failed"
        status_value = _status(status)
        if count == 0 and status_value == "hit":
            status_value = "empty"  # 工具调用成功但返回 0 条，也是正式 0 命中。
        records.append({
            "id": "",
            "origin": "dag_node",
            "dag_node_id": node_id,
            "board": str(node.get("board") or ""),
            "query": (
                "" if str(node.get("guard") or "") == "empty_query_blocked"
                else _query_from_args(node.get("args"), str(node.get("question") or ""))
            ),
            "guard": str(node.get("guard") or ""),
            "tool": tool,
            "domain": str(node.get("domain") or domain(tool)),
            "result_count": count,
            "count_basis": basis or "unknown",
            "status": status_value,
            "time": str(node.get("retrieved_at") or event_times.get(node_id) or ""),
            "receipt": str(node.get("receipt") or ""),
            "receipt_missing": status == "completed" and not Path(str(node.get("receipt") or "")).is_file(),
            "gating": True,
        })
    return records


def _records_from_events(
    events: list[dict[str, Any]], dag_node_ids: set[str],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for event in events:
        name = str(event.get("name") or "")
        base = tool_basename(name)
        status_raw = str(event.get("status") or "")
        if status_raw == "running":
            continue  # 开跑不算结果，只记终态。
        detail = str(event.get("detail") or "")
        match = DAG_NODE_PATTERN.search(detail)
        if match and match.group(1) in dag_node_ids:
            continue  # 已由 DAG 节点落账，不重复记。
        domain_name = domain(name)
        if domain_name not in CHAIN_SCOPE:
            continue
        if domain_name == "internet" and base not in WEB_TOOLS:
            continue  # 未知工具落入 internet，不属于检索链路。
        if domain_name == "knowledge" and base != KNOWLEDGE_TOOL:
            continue
        if domain_name in ("sales", "policy") and base not in (
            "benchmark_monthly_sales", "benchmark_policy_documents",
        ) and not base.startswith(("policy_", "sales_")):
            continue
        if domain_name == "reputation" and not base.startswith("reputation_"):
            continue
        parsed = _parse_count(detail)
        count = 0 if status_raw == "knowledge_empty" else parsed
        status = _status(status_raw)
        if status in ("empty", "skipped", "error"):
            count = 0  # 失败也是“0 条结果”，保留 status=error 与失败原因，不冒充命中。
        if count is None and base in READER_TOOLS:
            count, basis = (1 if status == "hit" else 0), "reader"
        else:
            basis = (
                "explicit" if count is not None else (
                    "status" if status in ("empty", "skipped") else "unknown"
                )
            )
        if count == 0 and status == "hit":
            status = "empty"  # 工具成功但返回 0 条，同样是正式 0 命中。
        board_match = re.search(r"board=([^;]+)", detail)
        receipt_match = re.search(r"receipt=(RCPT-KB-\d+)", detail)
        # MCP 状态/摘要直调（params= / no-args）不是可计数的检索结果集：
        # 保留为台账记录，但不参与“缺查询词/缺返回条数”的交付门禁。
        non_countable_mcp = (
            (detail.startswith("params=") or detail.startswith("no-args"))
            and base not in WEB_TOOLS
            and base not in READER_TOOLS
        )
        records.append({
            "id": "",
            "receipt_id": receipt_match.group(1) if receipt_match else "",
            "origin": "tool_event",
            "dag_node_id": match.group(1) if match else "",
            "board": board_match.group(1).strip() if board_match else "",
            "query": _parse_query(detail),
            "tool": base,
            "domain": domain_name,
            "result_count": count,
            "count_basis": basis,
            "status": status,
            "time": str(event.get("time") or ""),
            "receipt": "",
            "receipt_missing": False,
            "gating": not non_countable_mcp,
        })
    return records


def _stage(key: str, label: str, records: list[dict[str, Any]], extra: dict[str, Any]) -> dict[str, Any]:
    hits = [r for r in records if r["status"] == "hit"]
    empties = [r for r in records if r["status"] == "empty"]
    errors = [r for r in records if r["status"] == "error"]
    skipped = [r for r in records if r["status"] == "skipped"]
    if not records:
        status = "not_attempted"
    elif hits:
        status = "hit"
    elif empties:
        status = "empty"
    elif skipped:
        status = "skipped"
    else:
        status = "failed"
    row = {
        "key": key,
        "label": label,
        "attempted": len(records),
        "hit": bool(hits),
        "empty": bool(empties),
        "failed": bool(errors),
        "skipped": bool(skipped),
        "status": status,
        "record_ids": [r["id"] for r in records],
        "empty_record_ids": [r["id"] for r in empties],
        "skipped_record_ids": [r["id"] for r in skipped],
        "trace": [
            {"id": r["id"], "tool": r["tool"], "query": r["query"],
             "result_count": r["result_count"], "time": r["time"]}
            for r in records[-5:]
        ],
    }
    row.update(extra)
    return row


def build_retrieval_chain(
    tool_events: list[dict[str, Any]] | None,
    dag_result: dict[str, Any] | None,
) -> dict[str, Any]:
    """按真实执行记录还原三环，逐条编号，并给出跳步/漏记判定。"""

    events = tool_events or []
    dag = dag_result or {}
    nodes, state_path = _dag_nodes(dag)
    dag_node_ids = {str(node.get("id")) for node in nodes if node.get("id")}
    event_times = {
        match.group(1): str(event.get("time") or "")
        for event in events
        for match in [DAG_NODE_PATTERN.search(str(event.get("detail") or ""))]
        if match
    }

    records = _records_from_dag(nodes, event_times) + _records_from_events(events, dag_node_ids)
    # DAG 节点的 hits 可能为空（工具失败/0 命中），但同一查询的工具事件里可能有 count=0；
    # 用查询词回填，避免把“正式 0 命中”误判成“未落返回条数”。
    event_counts: dict[str, int] = {}
    for event in events:
        detail = str(event.get("detail") or "")
        query = _parse_query(detail)
        count = _parse_count(detail)
        if query and count is not None:
            event_counts.setdefault(query, count)
    for record in records:
        if (
            record.get("origin") == "dag_node"
            and record.get("result_count") is None
            and record.get("query") in event_counts
        ):
            record["result_count"] = event_counts[record["query"]]
            record["count_basis"] = "event"
    # ReAct 节点的回执是 react_traces（react-*.txt），不是单文件 receipt；
    # 有 trace 时不应判“缺回执”，否则会把正常的证据追问节点误报成链路断点。
    react_traces = dag.get("react_traces") or {}
    for record in records:
        node_id = str(record.get("dag_node_id") or "")
        if record.get("receipt_missing") and node_id in react_traces:
            record["receipt_missing"] = False
            record["receipt"] = f"react_trace:{node_id}"
    records.sort(key=lambda item: (item["time"] or "9999", item["origin"], item["tool"]))
    for index, record in enumerate(records, start=1):
        record["id"] = record.get("receipt_id") or f"RCPT-RET-{index:04d}"

    knowledge = [r for r in records if r["domain"] == "knowledge" and r["status"] != "deprecated"]
    business = [r for r in records if r["domain"] in BUSINESS_DOMAINS]
    web = [r for r in records if r["domain"] == "internet"]
    empty_records = [r for r in records if r["status"] == "empty"]

    hard_missing = [str(item) for item in (dag.get("coverage_missing") or [])]
    soft_missing = [str(item) for item in (dag.get("coverage_soft_gaps") or [])]
    gaps = [str(item) for item in (dag.get("evidence_gaps") or [])]
    web_hit = any(r["status"] == "hit" for r in web)

    stages = [
        _stage("knowledge", "知识库检索", knowledge, {}),
        _stage("business", "正式业务库（配置/销量/政策/口碑）", business, {
            "hard_covered": not hard_missing,
            "hard_missing": hard_missing,
            "soft_missing": soft_missing,
        }),
        _stage("web", "联网补证", web, {}),
    ]

    fallbacks = [
        {
            "trigger": "knowledge_deprecated",
            "rule": "知识库已于 2026-12-01 停用（迁 WeKnora），不再作为必查环节",
            "taken": True,
            "trace": "已停用",
        },
        {
            "trigger": "business_missing",
            "rule": "正式业务库无该车型/板块时矩阵标 na，并在报告「数据缺口」写明检索词与库名",
            "taken": not hard_missing or bool(gaps),
            "trace": "、".join(hard_missing) or "无缺口",
        },
        {
            "trigger": "web_empty",
            "rule": "联网也拿不到时写降级声明（待验证/无有效证据），不得编造回执",
            "taken": bool(web) and (web_hit or bool(gaps)),
            "trace": "、".join(r["id"] for r in web) or "未联网",
        },
    ]

    failures: list[str] = []
    defects: list[str] = []
    # 2026-12-01：knowledge schema 已停用，知识库不再作为必查环节，不再因未调用而判跳步。
    if any(r["status"] == "empty" for r in knowledge) and not web:
        failures.append("知识库 0 命中后未执行联网后手：必须至少调用一次联网补证并留回执编号")
    if web and not web_hit and not gaps:
        failures.append("联网补证 0 命中但未登记数据缺口：必须写「未检索到」与检索词")
    # 覆盖不足不再作为交付拦截项：只影响报告的数据边界声明与结论强度。
    for node in nodes:
        status = str(node.get("status") or "")
        if status == "pending":
            continue
        node_id = str(node.get("id") or "")
        record = next((r for r in records if r["dag_node_id"] == node_id and r["origin"] == "dag_node"), None)
        if record is None:
            failures.append(f"执行了但未落记录：DAG 节点 {node_id or '?'}（{node.get('tool', '')}）")
        elif record["receipt_missing"]:
            failures.append(
                f"记录 {record['id']} 缺回执：DAG 节点 {node_id} 标记 completed 但找不到回执文件"
            )
    for record in records:
        if not record.get("gating", True):
            continue  # MCP 状态/摘要直调保留轨迹，但不参与“可计数”门禁。
        if not record["query"]:
            # 空查询是程序生成参数的问题，不是库内无数据，也不该拦住交付；
            # 单独记入缺陷清单，报告与页面显式展示，不算交付门禁失败。
            if record.get("status") == "skipped":
                defects.append(
                    f"记录 {record['id']} 查询词为空·已拦截（{record['tool']}）"
                )
            else:
                defects.append(
                    f"记录 {record['id']} 查询词为空（{record['tool']}），历史记录按新口径归为不拦交付缺陷"
                )
        if not isinstance(record["result_count"], int):
            failures.append(
                f"记录 {record['id']} 未落返回条数（{record['tool']}）：命中与 0 命中都必须可数"
            )
    for key, domain_name in (("knowledge", "knowledge"), ("business", None), ("web", "internet")):
        stage = next(item for item in stages if item["key"] == key)
        event_exists = any(
            (domain(str(event.get("name") or "")) == domain_name)
            if domain_name else (domain(str(event.get("name") or "")) in BUSINESS_DOMAINS)
            for event in events
            if str(event.get("status") or "") != "running"
        )
        if event_exists and stage["attempted"] == 0:
            failures.append(f"环节 {stage['label']} 有工具事件但台账 0 条记录，链路台账未落全")

    summary = {
        "queries": len(records),
        "sources": sorted({r["tool"] for r in records}),
        "hit": sum(1 for r in records if r["status"] == "hit"),
        "empty": len(empty_records),
        "error": sum(1 for r in records if r["status"] == "error"),
        "skipped": sum(1 for r in records if r["status"] == "skipped"),
        "skipped_ids": [r["id"] for r in records if r["status"] == "skipped"],
        "defects": len(defects),
        "empty_ids": [r["id"] for r in empty_records],
        "unrecorded_dag_nodes": [
            str(node.get("id")) for node in nodes
            if str(node.get("status") or "") not in ("pending", "", "running")
            and not any(r["dag_node_id"] == str(node.get("id")) and r["origin"] == "dag_node" for r in records)
        ],
    }

    return {
        "stages": stages,
        "fallbacks": fallbacks,
        "records": records,
        "empty_records": empty_records,
        "summary": summary,
        "state_path": str(state_path or ""),
        "passed": not failures,
        "failures": failures,
        "defects": defects,
    }


def link_dag_records(dag_result: dict[str, Any] | None, chain: dict[str, Any]) -> None:
    """把 RCPT-RET 编号回填 DAG 节点，页面上的点与台账行可互相反查。"""

    research = (dag_result or {}).get("research") if isinstance(dag_result, dict) else None
    path = Path(str((research or {}).get("path") or ""))
    if not path.is_file():
        return
    by_node = {
        record["dag_node_id"]: record["id"]
        for record in chain.get("records") or []
        if record.get("origin") == "dag_node" and record.get("dag_node_id")
    }
    if not by_node:
        return
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    changed = False
    for node in state.get("nodes") or []:
        record_id = by_node.get(str(node.get("id")))
        if record_id and node.get("record_id") != record_id:
            node["record_id"] = record_id
            changed = True
    if changed:
        try:
            save(path, state)
        except OSError:
            return


def render_chain_records(chain: dict[str, Any]) -> str:
    """渲染报告附录：逐条台账 + 单独的 0 命中明细；不折叠、不合并。"""

    chain = normalize_chain_issues(chain)
    records = chain.get("records") or []
    summary = chain.get("summary") or {}
    lines = ["", "**检索回执台账（RCPT-RET-*）**", ""]
    if not records:
        lines.append("本轮未产生任何检索回执，链路未执行。")
        return "\n".join(lines) + "\n"
    empty_ids = summary.get("empty_ids") or []
    lines.append(
        "本轮共检索 {queries} 次，覆盖 {sources} 个源；命中 {hit} 次、0 命中 {empty} 次、"
        "失败 {error} 次、预算/重复跳过 {skipped} 次。".format(
            queries=summary.get("queries", len(records)),
            sources=len(summary.get("sources") or []),
            hit=summary.get("hit", 0),
            empty=summary.get("empty", 0),
            error=summary.get("error", 0),
            skipped=summary.get("skipped", 0),
        )
        + (f" 0 命中编号：{'、'.join(empty_ids)}。" if empty_ids else "")
    )
    lines.extend([
        "",
        "| 编号 | 板块 | 查询词 | 工具/源 | 返回条数 | 时间 | 状态 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ])
    for record in records:
        query = str(record.get("query") or "—").replace("|", "／")[:80]
        count = record.get("result_count")
        lines.append(
            "| {id} | {board} | {query} | {tool} | {count} | {time} | {status} |".format(
                id=record.get("id", ""),
                board=str(record.get("board") or "—").replace("|", "／"),
                query=query,
                tool=str(record.get("tool") or "").replace("|", "／"),
                count="未知" if count is None else count,
                time=str(record.get("time") or "—"),
                status={"hit": "命中", "empty": "0 命中", "error": "失败",
                        "skipped": "跳过"}.get(
                    str(record.get("status")), str(record.get("status") or "")
                ),
            )
        )
    if empty_ids:
        lines.extend(["", "**0 命中明细（逐条列出，不折叠）**"])
        for record in chain.get("empty_records") or []:
            lines.append(
                f"- {record.get('id')}｜查询词「{record.get('query') or '—'}」"
                f"｜源 {record.get('tool')}｜返回 0 条｜{record.get('time') or '—'}"
            )
    failures = chain.get("failures") or []
    if failures:
        lines.extend(["", "**链路校验未通过项**"])
        lines.extend(f"- {item}" for item in failures)
    defects = chain.get("defects") or []
    if defects:
        lines.extend(["", f"**检索链路缺陷（{len(defects)} 条，不拦交付）**"])
        lines.extend(f"- {item}" for item in defects)
    return "\n".join(lines) + "\n"


def write_retrieval_chain(path: Path, chain: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(chain, ensure_ascii=False, indent=2), encoding="utf-8")
