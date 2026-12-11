"""竞品对标报告分章独立上下文写作。

背景：单 Agent 串行写全篇时，每轮把已有草稿、全量证据、矩阵上下文整包重灌，
单轮输入从 2.9 万涨到 6.4 万 token，报告阶段会在 600s 预算内被截断。
本模块改为「一章一会话」：每章新建 Agent，只带固定共享摘要（口径/对象/来源状态）
与本章证据切片，章间不复制全文草稿；失败只影响本章，由装配链的确定性分章兜底。

对外只暴露 write_chaptered_report，不改变报告门禁与矩阵契约。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

from utils.text import strip_thinking

# 章节按优先级排序：预算不足时先保结论与矩阵，次要章节降级为占位，
# 后续装配链会用确定性章节补齐，不会让整篇报告缺失结构。
CHAPTER_SPECS: tuple[dict[str, Any], ...] = (
    {
        "part": "02-结论先行", "title": "结论先行", "priority": 1, "max_tokens": 1100,
        "instruction": (
            "用无序列表写 3-5 条战略判断，每条一行、以「- 」开头，格式："
            "- **判断**：点名目标车与竞品 + 方向（领先/落后/持平）+ 幅度（数字或明确机制），"
            "证据：<回执编号>，置信度：高/中/低。"
            "证据回执只能取自下面给出的回执清单。禁止用表格、禁止写「竞争激烈」这类套话。"
        ),
    },
    {
        "part": "07-核心判定矩阵", "title": "核心判定矩阵", "priority": 2, "max_tokens": 1000,
        "instruction": (
            "只输出判定矩阵表：| 维度 | 车型/款型 | 判定 | 依据回执 |。判定只用领先/落后/持平/待验证；"
            "至少 6 行、至少 2 类判定，数值与回执必须与下面矩阵摘要一致。"
        ),
    },
    {
        "part": "05-分维度判读", "title": "分维度判读", "priority": 3, "max_tokens": 1400,
        "instruction": (
            "按价格与权益、动力与续航、配置差异、销量、口碑、底盘与尺寸逐维写："
            "每维一段判读 + 一张硬对位表（| 维度 | 目标车 | 竞品 | 差异 | 依据回执 |），"
            "并至少写 3 段具体购车/用车场景推演。缺证据的维度直说缺口，不许编造。"
        ),
    },
    {
        "part": "09-证据索引", "title": "证据索引", "priority": 4, "max_tokens": 1100,
        "instruction": (
            "只输出证据索引表：| 回执编号 | 来源 | 记录号或 URL | 日期 |。"
            "回执编号必须逐字照抄下面清单，不得新造。"
        ),
    },
    {
        "part": "01-摘要", "title": "摘要", "priority": 5, "max_tokens": 700,
        "instruction": "写 3-5 条高管摘要，每条一句话结论 + 关键数字，末尾标注证据回执。",
    },
    {
        "part": "10-数据缺口", "title": "数据缺口", "priority": 6, "max_tokens": 700,
        "instruction": (
            "逐条列数据缺口：缺哪条数据、已试哪些源、为什么没拿到、对结论强度的影响。"
            "不要写成「数据充分」。"
        ),
    },
    {
        "part": "04-数据与口径", "title": "数据与口径", "priority": 7, "max_tokens": 600,
        "instruction": (
            "写各数据源状态（款型配置/库内销量/政策/口碑/联网）、as_of、销量批次与截止月份、"
            "未接入声明。只写下面给出的状态，不补造来源。"
        ),
    },
    {
        "part": "03-目标与竞品池", "title": "目标与竞品池", "priority": 8, "max_tokens": 500,
        "instruction": "列出目标车与每款竞品，每款一句入选依据并标注对应回执编号。",
    },
    {
        "part": "06-档位判断", "title": "档位判断", "priority": 9, "max_tokens": 450,
        "instruction": "写目标车在价格带/级别/配置档位中的相对位置，必须用矩阵数值支撑，不许用无依据标签。",
    },
)
# 派生指标表由装配链确定性生成（白名单+算式复算），模型不重写，避免新造指标。
SHARED_DIGEST_LIMIT = 3200
CHAPTER_DIGEST_LIMIT = 7000
MAX_CHAPTER_SECONDS = 150


def _clip(text: str, limit: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[: limit - 20].rstrip() + "……（已截断）"


def _cell_line(cell: dict[str, Any]) -> str:
    model = cell.get("model") or cell.get("trim") or ""
    dim = cell.get("dimension") or cell.get("dim") or ""
    value = cell.get("value") if cell.get("value") not in (None, "") else cell.get("display")
    return (
        f"- {dim} | {model} | {value} | 回执={cell.get('receipt_id') or cell.get('receipt') or '无'} | "
        f"等级={cell.get('source_tier') or cell.get('tier') or '未标'}"
    )


def build_shared_digest(matrix: dict[str, Any], dag_result: dict[str, Any], question: str) -> str:
    """固定共享摘要：对象、口径、来源状态。所有章节复用同一份，避免整包复制全文。"""
    target = str((dag_result or {}).get("target") or matrix.get("target_model") or "")
    competitors = [str(item) for item in (dag_result or {}).get("competitors") or []]
    models = [str(item.get("name")) for item in matrix.get("models") or [] if item.get("name")]
    as_of = str(matrix.get("generated_at") or matrix.get("as_of") or "")
    cells = [cell for cell in matrix.get("cells") or [] if isinstance(cell, dict)]
    evidence = matrix.get("evidence") or []
    lines = [
        f"研究问题：{_clip(question, 200)}",
        f"目标车型：{target or '未识别'}；竞品：{'、'.join(competitors) or '未识别'}；"
        f"矩阵车型：{'、'.join(models[:10]) or '无'}",
        f"数据截止：{as_of or '未标注'}；矩阵 {len(cells)} 格、证据 {len(evidence)} 条。",
        "口径：库内销量以矩阵 as_of/截止月份为准；价格只认云端价格权益台账与官方指导价；"
        "无回执的数值不得写成确定结论。",
    ]
    status = (dag_result or {}).get("source_status") or (dag_result or {}).get("sources")
    if isinstance(status, dict):
        lines.append("来源状态：" + "；".join(f"{k}={v}" for k, v in list(status.items())[:9]))
    return _clip("\n".join(lines), SHARED_DIGEST_LIMIT)


def build_chapter_digest(spec: dict[str, Any], matrix: dict[str, Any]) -> str:
    """本芯片段：只给该章需要的矩阵格、回执与缺口，不让模型看其它章草稿。"""
    cells = [cell for cell in matrix.get("cells") or [] if isinstance(cell, dict)]
    receipts: list[str] = []
    for cell in cells:
        rid = str(cell.get("receipt_id") or cell.get("receipt") or "")
        if rid and rid not in receipts:
            receipts.append(rid)
    for item in matrix.get("evidence") or []:
        if isinstance(item, dict):
            rid = str(item.get("receipt_id") or item.get("id") or "")
            if rid and rid not in receipts:
                receipts.append(rid)
    title = spec["title"]
    if title == "证据索引":
        rows = []
        for item in matrix.get("evidence") or []:
            if isinstance(item, dict):
                rows.append(
                    f"- {item.get('receipt_id') or item.get('id')} | {item.get('source_name') or item.get('source') or ''} | "
                    f"{item.get('url_or_record_id') or item.get('record_id') or ''} | {item.get('published_at') or item.get('as_of') or ''}"
                )
        return _clip("证据清单（逐字照抄）：\n" + "\n".join(rows[:60]), CHAPTER_DIGEST_LIMIT)
    selected = cells
    if title in ("结论先行", "核心判定矩阵"):
        # 矩阵格多数只有 value、没有 verdict；用确定性对比结果作为本章证据。
        verdicts = _verdict_rows(matrix, 14 if title == "结论先行" else 30)
        lines = [
            f"- {item['dimension']} | {item['model']} | {item['value']}（目标车 {item['target_value']}）"
            f"| 相对目标车{item['direction']} | 回执={item['receipt_id']}"
            for item in verdicts
        ]
        return _clip("对比结果：\n" + "\n".join(lines) + "\n回执清单：" + "、".join(receipts[:40]),
                     CHAPTER_DIGEST_LIMIT)
    if title == "分维度判读":
        selected = cells[:36]
    elif title == "数据缺口":
        gaps = (matrix.get("coverage_missing") or []) + (matrix.get("so_what_gaps") or [])
        return _clip("已知缺口：" + "；".join(str(item)[:120] for item in gaps[:20]), CHAPTER_DIGEST_LIMIT)
    lines = [_cell_line(cell) for cell in selected]
    return _clip("矩阵摘要：\n" + "\n".join(lines) + "\n回执清单：" + "、".join(receipts[:40]), CHAPTER_DIGEST_LIMIT)


def _chapter_prompt(spec: dict[str, Any], shared: str, digest: str) -> str:
    return (
        f"你是竞品对标报告的分章作者，只写「{spec['title']}」这一章，不要写其它章节，不要解释。\n"
        f"输出以 `# {spec['title']}` 开头。\n\n"
        f"【共享口径】\n{shared}\n\n【本章可用证据】\n{digest}\n\n"
        f"【本章要求】\n{spec['instruction']}\n\n"
        "硬约束：只用上面证据里的数值与回执；没有回执就写「待核」，禁止编造数字或回执编号。"
    )


def _number(value: Any) -> float | None:
    text = str(value or "").replace(",", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else None


def _clean_label(text: Any, limit: int = 30) -> str:
    """矩阵里可能混入换行、括号说明或“计算器”噪声，结论标签必须干净。"""
    value = re.sub(r"\s+", "", str(text or ""))
    value = re.split(r"[（(：:，,]", value)[0]
    # 车型名被模型写成“Ray7在指导价为15.38万”时只保留车名部分。
    value = re.split(r"在|为|是", value)[0]
    if not value or "计算器" in value:
        return ""
    return value[:limit]


def _clean_value(value: Any) -> str:
    """矩阵值可能混入换行与“计算器”等解析噪声，结论里只保留干净短值。"""
    text = re.sub(r"\s+", "", str(value or ""))
    text = text.split("计算器")[0]
    return text[:24]


def _clean_receipt(value: Any) -> str:
    """回执可能是字符串、列表或 '['DAG-EV-180']' 之类脏值，统一取第一个编号。"""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    match = re.search(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+", str(value or ""))
    return match.group(0) if match else ""


def _verdict_rows(matrix: dict[str, Any], limit: int = 12) -> list[dict[str, Any]]:
    """按维度把各车型值与被对标车对比，确定性得出高于/低于与领先/落后。

    矩阵格未必有 verdict 字段（多数只有 value），所以兜底结论不能依赖它。
    """
    target = str(matrix.get("target_model") or "")
    cells = [cell for cell in matrix.get("cells") or [] if isinstance(cell, dict)]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for cell in cells:
        if _number(cell.get("value")) is None:
            continue
        dimension = _clean_label(cell.get("dimension"))
        model = _clean_label(cell.get("model") or cell.get("trim"))
        if not dimension or not model:
            continue
        grouped.setdefault(dimension, []).append({**cell, "_model": model})
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for dimension, items in grouped.items():
        base = next((item for item in items if item["_model"] == target), None)
        if base is None:
            # 目标车名与矩阵车型名不一致时，用矩阵第一款车型作参照，保证有可回溯结论。
            fallback_name = str((matrix.get("models") or [{}])[0].get("name") or "")
            base = next((item for item in items if item["_model"] == fallback_name), items[0])
        base_value = _number(base.get("value"))
        base_model = base["_model"]
        for item in items:
            if _number(item.get("value")) is None:
                continue
            if item["_model"] == base_model:
                # 同车型重复格不得自比：否则会生成「Ray7 vs Ray7 持平，差值 0」的伪结论。
                continue
            receipt = _clean_receipt(item.get("receipt_id") or item.get("receipt"))
            if not receipt:
                # 无回执的格不能生成结论：结论必须可回溯，宁缺不编。
                continue
            model = item["_model"]
            if (dimension, model) in seen:
                continue
            seen.add((dimension, model))
            value = _number(item.get("value"))
            if value == base_value:
                verdict, direction = "持平", "持平"
            elif value > base_value:
                verdict, direction = "领先", "高于"
            else:
                verdict, direction = "落后", "低于"
            unit = str(item.get("unit") or "").strip()
            rows.append({
                "dimension": dimension, "model": model,
                "value": _clean_value(item.get("value")),
                "unit": unit,
                "target": _clean_label(base.get("model") or base.get("trim")),
                "target_value": _clean_value(base.get("value")),
                "target_receipt": _clean_receipt(base.get("receipt_id") or base.get("receipt")),
                # 判断三件套：比较结论必须带差值，不能只写方向。
                "delta": f"{abs(value - base_value):g}",
                "verdict": verdict, "direction": direction,
                "receipt_id": receipt,
            })
            if len(rows) >= limit:
                return rows
    return rows


def _fallback_part(spec: dict[str, Any], matrix: dict[str, Any], reason: str) -> str:
    """单章失败只写占位并注明原因；不截断其它章节，装配链会确定性补齐。"""
    header = f"# {spec['title']}\n\n> 本章未完成（{reason}），以下为已落盘事实的最小呈现。\n"
    verdicts = _verdict_rows(matrix)
    if spec["title"] == "证据索引":
        rows = [
            f"| {item.get('receipt_id') or item.get('id')} | {item.get('source_name') or ''} | "
            f"{item.get('url_or_record_id') or item.get('record_id') or ''} | {item.get('published_at') or ''} |"
            for item in matrix.get("evidence") or [] if isinstance(item, dict)
        ][:40]
        return header + "\n| 回执编号 | 来源 | 记录号或 URL | 日期 |\n|---|---|---|---|\n" + "\n".join(rows)
    if spec["title"] == "核心判定矩阵":
        rows = [
            f"| {item['dimension']} | {item['model']} | {item['verdict']} | {item['receipt_id']} |"
            for item in verdicts
        ]
        return header + "\n| 维度 | 车型/款型 | 判定 | 依据回执 |\n|---|---|---|---|\n" + "\n".join(rows)
    if spec["title"] == "结论先行":
        rows = [_conclusion_line(item) for item in verdicts]
        return header + "\n" + "\n".join(rows)
    if spec["title"] == "数据缺口":
        return header + _gap_table(matrix)
    return header


def _measured(value: Any, unit: str) -> str:
    """值 + 单位；值里已带单位（15.38万、62.98kWh）时不再重复拼接。"""
    text = str(value or "")
    if unit and not text.endswith(unit) and not text.endswith(unit[0]):
        return f"{text}{unit}"
    return text


def _conclusion_line(item: dict[str, Any]) -> str:
    """兜底结论：方向 + 参照对象 + 差值 + 双回执，满足判断三件套门禁。"""
    unit = item.get("unit") or ""
    target = item.get("target") or "目标车"
    head = (
        f"{item['model']} {item['dimension']} {_measured(item['value'], unit)}，"
        f"{target} {_measured(item['target_value'], unit)}"
    )
    if item["direction"] == "持平":
        head += "，判定持平，差值 0"
    else:
        head += f"，{item['direction']}{item['delta']}{unit}"
    receipts = "、".join(
        receipt for receipt in (item.get("target_receipt"), item["receipt_id"]) if receipt
    )
    return f"- **{head}**：证据：{receipts or '无'}，置信度：中"


# 缺口关键词 → 影响的结论；顺序敏感（先命中先归属）。
_GAP_IMPACT_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("销量",), "销量位次与销量对比结论"),
    (("政策",), "政策受益结论"),
    (("座舱",), "智能座舱对比结论"),
    (("电机功率",), "动力性能排序结论"),
    (("驱动形式",), "驱动布局对比结论"),
    (("智驾", "算力"), "智驾硬件对比结论"),
    (("充电", "快充", "800V"), "补能与充电结论"),
    (("制动", "EMB"), "制动与底盘结论"),
    (("先享价", "限时价", "经销商价", "权益", "价格阶梯"), "价格阶梯与权益结论"),
    (("指导价", "价差"), "价格对位与价差结论"),
    (("候选", "竞品", "点名"), "竞品池完整性结论"),
    (("座椅", "后备厢", "空间"), "尺寸与空间结论"),
    (("热搜",), "舆情热度结论"),
    (("知识库",), "知识库情报结论"),
    (("款型",), "款型级对比结论"),
)


def _gap_table(matrix: dict[str, Any]) -> str:
    """把矩阵缺口清单渲染成「字段 / 状态 / 影响结论」三列，缺口不得留白。"""
    rows: list[tuple[str, str, str]] = []
    for raw in matrix.get("gaps") or []:
        text = str(raw or "").strip()
        if not text:
            continue
        prefix = re.split(r"[：:]", text)[0]
        field = prefix[:40].rstrip("、，,;；:：（(") + ("…" if len(prefix) > 40 else "")
        state = "替代" if any(key in text for key in ("均值", "替代", "降级")) else "缺席"
        impact = next(
            (label for keys, label in _GAP_IMPACT_RULES if any(key in text for key in keys)),
            "对应维度的横向比较结论",
        )
        rows.append((field, state, impact))
    body = "\n".join(f"| {field} | {state} | {impact} |" for field, state, impact in rows)
    if not body:
        body = "| 全部维度 | 缺席 | 无结论受影响：本轮矩阵未记录缺口 |"
    return "\n| 缺口字段 | 状态 | 影响结论 |\n|---|---|---|\n" + body


def _retryable(exc: BaseException) -> bool:
    """只有超时与上游 5xx 可重试；鉴权/参数/内容错误不重试。"""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return True
    text = str(exc)
    return bool(re.search(r"HTTP[：:]\s*5\d\d|Bad Gateway|服务不可用|bad_response_body", text))


async def _write_one(
    spec: dict[str, Any], *, config: dict, shared: str, matrix: dict[str, Any], parts_dir: Path,
    deadline: float,
) -> dict[str, Any]:
    from agentscope.agent import Agent
    from agentscope.message import UserMsg

    from utils.model_factory import build_model
    from utils.model_routing import route_model

    prompt = _chapter_prompt(spec, shared, build_chapter_digest(spec, matrix))
    started = time.monotonic()
    last_error = ""
    attempts = 0
    while attempts < 3:
        attempts += 1
        remaining = deadline - time.monotonic()
        if remaining < 25:
            last_error = last_error or "总预算不足，本章降级为占位"
            break
        budget = max(15.0, min(MAX_CHAPTER_SECONDS, remaining - 8))
        try:
            agent = Agent(
                name=f"竞品对标分章作者·{spec['title']}",
                system_prompt="你是竞品对标报告分章作者，只输出本章 Markdown，不输出解释。",
                model=build_model(
                    route_model(config, complex_task=False),
                    max_tokens_override=spec["max_tokens"],
                ),
            )
            reply = await asyncio.wait_for(
                agent.reply(UserMsg(name="业务用户", content=prompt)), timeout=budget,
            )
            text = strip_thinking(reply.get_text_content()).strip()
            if len(text) < 80:
                raise ValueError(f"输出过短（{len(text)} 字符）")
            usage = getattr(reply, "usage", None)
            tokens_in = int(getattr(usage, "input_tokens", 0) or 0)
            tokens_out = int(getattr(usage, "output_tokens", 0) or 0)
            try:
                from utils.harness import record_agent_usage

                record_agent_usage(reply, "报告装配")
            except Exception:  # noqa: BLE001 - 计量失败不影响交付
                pass
            return {
                "part": spec["part"], "ok": True, "chars": len(text), "text": text,
                "attempts": attempts, "input_tokens": tokens_in, "output_tokens": tokens_out,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
        except Exception as exc:  # noqa: BLE001 - 单章失败隔离，不打断其它章
            last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            if attempts >= 3 or not _retryable(exc):
                break
            # 指数退避，且不越过本轮总截止时间。
            delay = min(8, 2 ** (attempts - 1))
            if deadline - time.monotonic() <= delay + 15:
                break
            await asyncio.sleep(delay)
    return {
        "part": spec["part"], "ok": False, "reason": last_error, "attempts": attempts,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


def _chapter_body(spec: dict[str, Any], result: dict[str, Any], matrix: dict[str, Any]) -> str:
    if result.get("ok"):
        return str(result.get("text") or "")
    return _fallback_part(spec, matrix, str(result.get("reason") or "失败"))


async def write_chaptered_report(
    config: dict,
    *,
    question: str,
    matrix: dict[str, Any],
    dag_result: dict[str, Any],
    parts_dir: Path,
    output_path: Path,
    deadline: float,
    max_concurrency: int = 3,
) -> dict[str, Any]:
    """分章独立上下文写报告；返回统计与是否可用（不抛异常）。"""
    parts_dir.mkdir(parents=True, exist_ok=True)
    shared = build_shared_digest(matrix, dag_result, question)
    semaphore = asyncio.Semaphore(max(1, max_concurrency))
    started = time.monotonic()
    results: dict[str, dict[str, Any]] = {}

    async def run(spec: dict[str, Any]) -> None:
        async with semaphore:
            results[spec["part"]] = await _write_one(
                spec, config=config, shared=shared, matrix=matrix, parts_dir=parts_dir,
                deadline=deadline,
            )

    await asyncio.gather(*(run(spec) for spec in CHAPTER_SPECS))
    written: list[str] = []
    failed: list[dict[str, Any]] = []
    for spec in CHAPTER_SPECS:
        result = results.get(spec["part"]) or {"ok": False, "reason": "未执行"}
        body = _chapter_body(spec, result, matrix)
        if spec["title"] == "结论先行":
            # 结论条目必须是可核对的列表项；模型若写成表格或套话，直接用
            # 矩阵 verdict 格确定性兜底，避免整份报告因结论不可回溯被拦。
            try:
                from utils.benchmark_validation import check_report_conclusions

                if int((check_report_conclusions(body, matrix) or {}).get("checked") or 0) <= 0:
                    body = _fallback_part(spec, matrix, "结论条目不可回溯，已用矩阵判定兜底")
                    result = {**result, "ok": False, "reason": "结论不可回溯，已兜底"}
            except Exception:  # noqa: BLE001 - 校验失败不阻断装配
                pass
        (parts_dir / f"{spec['part']}.md").write_text(body.strip() + "\n", encoding="utf-8")
        written.append(spec["part"])
        if not result.get("ok"):
            failed.append({"part": spec["part"], "reason": result.get("reason")})
    merged = "\n\n".join(
        (parts_dir / f"{spec['part']}.md").read_text(encoding="utf-8").strip() for spec in CHAPTER_SPECS
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(merged + "\n", encoding="utf-8")
    ok_count = sum(1 for result in results.values() if result.get("ok"))
    details = [
        {
            "part": spec["part"], "ok": bool((results.get(spec["part"]) or {}).get("ok")),
            "attempts": (results.get(spec["part"]) or {}).get("attempts", 0),
            "input_tokens": (results.get(spec["part"]) or {}).get("input_tokens", 0),
            "output_tokens": (results.get(spec["part"]) or {}).get("output_tokens", 0),
            "elapsed_ms": (results.get(spec["part"]) or {}).get("elapsed_ms", 0),
            "reason": (results.get(spec["part"]) or {}).get("reason", ""),
        }
        for spec in CHAPTER_SPECS
    ]
    return {
        "passed": ok_count >= max(4, len(CHAPTER_SPECS) - 3),
        "chapters": written,
        "failed": failed,
        "details": details,
        "ok_count": ok_count,
        "total": len(CHAPTER_SPECS),
        "chars": len(merged),
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "shared_chars": len(shared),
    }
