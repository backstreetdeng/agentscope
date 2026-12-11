#!/usr/bin/env python3
"""深研契约夹具断言 runner（不接真实源、不修改生产代码）。

用途：
1. `--self-check`：校验本目录五个场景 fixture 的结构与内部一致性；
2. `--fixture ... --context ...`：对一份离线 DAG/报告上下文执行 fixture 中的断言。

上下文 JSON 建议结构：
{
  "dag": { ... run_research() 返回值 ... },
  "report": {
    "text": "报告正文",
    "validation": {"failures": [], "disclosures": []}
  },
  "tools": {
    "db_search": { ... fixture.mock.db_search ... },
    "kb_search": { ... },
    "unified_search": { ... },
    "unified_fetch": { ... }
  }
}
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

ALLOWED_TARGETS = {"dag", "report", "tools"}
ALLOWED_OPS = {
    "eq", "ne", "gte", "lte", "length_eq", "length_gte",
    "contains", "not_contains", "regex", "not_regex",
    "all_true", "non_empty", "empty", "set_eq", "all_in", "any_in",
}
ALLOWED_DELIVERY = {"pass", "pass_with_disclosure", "gap_deliverable", "needs_repair"}


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _resolve(obj: Any, path: str) -> tuple[list[Any], bool]:
    """解析点路径；`items[*]` 表示展开列表，返回所有值。"""
    current: list[Any] = [obj]
    found = True
    for token in [part for part in str(path or "").split(".") if part]:
        if token == "[*]":
            nxt: list[Any] = []
            for item in current:
                if isinstance(item, list):
                    nxt.extend(item)
                else:
                    found = False
            current = nxt
            continue
        if token.endswith("[*]"):
            key = token[:-3]
            nxt = []
            for item in current:
                value = item.get(key) if isinstance(item, dict) else None
                if isinstance(value, list):
                    nxt.extend(value)
                elif value is not None:
                    nxt.append(value)
                else:
                    found = False
            current = nxt
            continue
        nxt = []
        for item in current:
            if isinstance(item, dict) and token in item:
                nxt.append(item[token])
            elif isinstance(item, list) and token.isdigit() and int(token) < len(item):
                nxt.append(item[int(token)])
            else:
                found = False
        current = nxt
    return current, found and bool(current)


def _first(values: list[Any]) -> Any:
    return values[0] if values else None


def _check(op: str, values: list[Any], expected: Any) -> bool:
    first = _first(values)
    if op == "eq":
        return first == expected
    if op == "ne":
        return first != expected
    if op == "gte":
        return first is not None and first >= expected
    if op == "lte":
        return first is not None and first <= expected
    if op == "length_eq":
        return hasattr(first, "__len__") and len(first) == expected
    if op == "length_gte":
        return hasattr(first, "__len__") and len(first) >= expected
    if op == "contains":
        if isinstance(first, str):
            return str(expected) in first
        if isinstance(first, (list, tuple, set)):
            return expected in first
        return False
    if op == "not_contains":
        if isinstance(first, str):
            return str(expected) not in first
        if isinstance(first, (list, tuple, set)):
            return expected not in first
        return True
    if op == "regex":
        return bool(re.search(str(expected), str(first or "")))
    if op == "not_regex":
        return not re.search(str(expected), str(first or ""))
    if op == "all_true":
        return bool(values) and all(value is True for value in values)
    if op == "non_empty":
        return first is not None and hasattr(first, "__len__") and len(first) > 0
    if op == "empty":
        return first is not None and hasattr(first, "__len__") and len(first) == 0
    if op == "set_eq":
        return isinstance(first, list) and set(first) == set(expected or [])
    if op == "all_in":
        return bool(values) and all(value in (expected or []) for value in values)
    if op == "any_in":
        return any(value in (expected or []) for value in values)
    raise ValueError(f"未知断言 op：{op}")


def evaluate(fixture: dict[str, Any], context: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for assertion in fixture.get("assertions") or []:
        target_name = str(assertion.get("target") or "")
        target = context.get(target_name)
        path = str(assertion.get("path") or "")
        op = str(assertion.get("op") or "")
        expected = assertion.get("expected")
        if target is None:
            results.append({**assertion, "passed": False, "actual": None,
                            "reason": f"上下文缺少 target={target_name}"})
            continue
        values, found = _resolve(target, path)
        if not found:
            results.append({**assertion, "passed": False, "actual": None,
                            "reason": f"路径不存在：{target_name}.{path}"})
            continue
        try:
            passed = _check(op, values, expected)
        except ValueError as exc:
            results.append({**assertion, "passed": False, "actual": values,
                            "reason": str(exc)})
            continue
        results.append({**assertion, "passed": passed, "actual": values,
                        "reason": "" if passed else "断言不成立"})
    return results


def _fixture_hits(fixture: dict[str, Any]) -> int:
    mock = fixture.get("mock") or {}
    total = 0
    for tool in ("db_search", "kb_search", "unified_search"):
        total += len((mock.get(tool) or {}).get("hits") or [])
    return total


def self_check(directory: Path) -> list[str]:
    errors: list[str] = []
    files = sorted(directory.glob("scenario_*.json"))
    if len(files) != 5:
        errors.append(f"场景 fixture 应为 5 个，实际 {len(files)} 个")
    scenarios: set[str] = set()
    for path in files:
        try:
            fixture = load_json(path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{path.name}: JSON 解析失败 {exc}")
            continue
        scenario = str(fixture.get("scenario") or "")
        if not scenario:
            errors.append(f"{path.name}: 缺少 scenario")
        elif scenario in scenarios:
            errors.append(f"{path.name}: scenario 重复 {scenario}")
        scenarios.add(scenario)
        for key in ("question", "intent", "depth", "mock", "expected", "assertions"):
            if key not in fixture:
                errors.append(f"{path.name}: 缺少字段 {key}")
        expected = fixture.get("expected") or {}
        if expected.get("delivery_class") not in ALLOWED_DELIVERY:
            errors.append(f"{path.name}: delivery_class 非法 {expected.get('delivery_class')}")
        layer_hits = expected.get("layer_hits") or {}
        if sum(int(layer_hits.get(layer) or 0) for layer in ("db", "kb", "web")) != _fixture_hits(fixture):
            errors.append(f"{path.name}: layer_hits 合计与 mock.hits 数量不一致")
        mock_reasons = {
            str(miss.get("reason") or "")
            for tool in ("db_search", "kb_search", "unified_search", "unified_fetch")
            for miss in ((fixture.get("mock") or {}).get(tool) or {}).get("misses") or []
        }
        for reason in expected.get("miss_reasons") or []:
            if reason not in mock_reasons:
                errors.append(f"{path.name}: expected.miss_reasons 含未 mock 的 {reason}")
        ids: set[str] = set()
        for assertion in fixture.get("assertions") or []:
            aid = str(assertion.get("id") or "")
            if not aid:
                errors.append(f"{path.name}: 断言缺少 id")
            elif aid in ids:
                errors.append(f"{path.name}: 断言 id 重复 {aid}")
            ids.add(aid)
            if assertion.get("target") not in ALLOWED_TARGETS:
                errors.append(f"{path.name}: {aid} target 非法")
            if assertion.get("op") not in ALLOWED_OPS:
                errors.append(f"{path.name}: {aid} op 非法 {assertion.get('op')}")
    missing = {"all_hit", "db_entity_missing", "all_layers_empty_web",
               "rate_limit_timeout", "auth_401"} - scenarios
    if missing:
        errors.append(f"缺少场景：{sorted(missing)}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="深研契约夹具断言 runner")
    parser.add_argument("--dir", default=str(Path(__file__).resolve().parent))
    parser.add_argument("--fixture")
    parser.add_argument("--context")
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args()
    directory = Path(args.dir)

    if args.self_check or not args.fixture:
        errors = self_check(directory)
        print(json.dumps({"self_check": "failed" if errors else "passed", "errors": errors},
                         ensure_ascii=False, indent=2))
        return 1 if errors else 0

    fixture = load_json(Path(args.fixture))
    context = load_json(Path(args.context)) if args.context else {}
    results = evaluate(fixture, context)
    failed = [item for item in results if not item["passed"]]
    print(json.dumps({
        "scenario": fixture.get("scenario"),
        "passed": not failed,
        "total": len(results),
        "failed": failed,
        "results": results,
    }, ensure_ascii=False, indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
