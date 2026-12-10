"""预算守卫：调用前按单次最大可能消耗预留，保证最后一次调用不越线。"""
from __future__ import annotations

import asyncio
import unittest

from utils.benchmark_evidence import _call_reserve, _token_guard
from utils.harness import set_active_harness


class _Harness:
    def __init__(self) -> None:
        self.total = 0
        self.calls = 0

    def add(self, tokens: int) -> None:
        self.total += int(tokens)
        self.calls += 1

    def summary(self, _events=None) -> dict:
        return {
            "total_tokens": self.total,
            "input_tokens": self.total,
            "output_tokens": 0,
            "model_calls": self.calls,
        }


class TokenGuardReserveTest(unittest.TestCase):
    def tearDown(self) -> None:
        set_active_harness(None)

    def _run_guard(self, harness: _Harness, budget: int, max_output: int,
                   spend: int, prompt: str):
        set_active_harness(harness)
        called = {"n": 0}

        async def inner(*_args, **_kwargs):
            called["n"] += 1
            harness.add(spend)
            return "ok"

        guarded = _token_guard(lambda: inner, budget, None, max_output_tokens=max_output)()
        result = asyncio.run(guarded(prompt))
        return result, called["n"]

    def test_reserve_formula_upper_bound(self) -> None:
        # 1 字符按 1 token 预留：不做分词，宁严不松。
        self.assertEqual(_call_reserve(("abcd",), 100), 4 + 100)
        payload = '{"a": "你好"}'
        self.assertEqual(_call_reserve(({"a": "你好"},), 10), len(payload) + 10)

    def test_guard_never_overshoots_budget(self) -> None:
        harness = _Harness()
        budget, prompt, max_output = 5000, "x" * 200, 800  # 每次预留 200+800
        set_active_harness(harness)
        calls = {"n": 0}

        async def inner(*_args, **_kwargs):
            calls["n"] += 1
            harness.add(1000)
            return "ok"

        guarded = _token_guard(lambda: inner, budget, None, max_output_tokens=max_output)()
        for _ in range(20):
            try:
                asyncio.run(guarded(prompt))
            except RuntimeError:
                break
        self.assertEqual(calls["n"], 4)  # 每次预留 (200+800)*1.02=1020，4 次 4080，第 5 次 5100>5000
        self.assertLessEqual(harness.total, budget)
        self.assertEqual(harness.total, 4000)

    def test_call_within_reserve_proceeds(self) -> None:
        harness = _Harness()
        harness.total = 100
        result, calls = self._run_guard(harness, 2000, 100, 300, "x" * 40)
        self.assertEqual(result, "ok")
        self.assertEqual(calls, 1)
        self.assertLessEqual(harness.total, 2000)

    def test_two_accounting_fields_are_not_mixed(self) -> None:
        harness = _Harness()
        usage: dict = {}
        set_active_harness(harness)

        async def inner(*_args, **_kwargs):
            harness.add(300)
            return "ok"

        guarded = _token_guard(
            lambda: inner, 5000, usage, max_output_tokens=100)()
        asyncio.run(guarded("x" * 40))
        # 预留 = (40+100)*1.02=142；实际 = 300；两者独立记账。
        self.assertEqual(usage.get("guard_reserved_tokens"), 142)
        self.assertEqual(usage.get("actual_tokens"), 300)
        self.assertEqual(usage.get("total_tokens"), 300)

    def test_last_call_is_blocked_before_overshoot(self) -> None:
        harness = _Harness()
        harness.total = 1500
        prompt = "x" * 100           # 预留 = 100 + 600 = 700
        set_active_harness(harness)
        called = {"n": 0}

        async def inner(*_args, **_kwargs):
            called["n"] += 1
            harness.add(900)         # 若放行必越线
            return "ok"

        guarded = _token_guard(lambda: inner, 2000, None, max_output_tokens=600)()
        with self.assertRaises(RuntimeError) as ctx:
            asyncio.run(guarded(prompt))
        self.assertIn("would be exceeded", str(ctx.exception))
        self.assertEqual(called["n"], 0)
        self.assertEqual(harness.total, 1500)   # 未发生调用，总量不变
        self.assertLessEqual(harness.total, 2000)

    def test_usage_tracks_blocked_total(self) -> None:
        harness = _Harness()
        harness.total = 1500
        usage: dict = {}
        set_active_harness(harness)

        async def inner(*_args, **_kwargs):
            return "ok"

        guarded = _token_guard(
            lambda: inner, 2000, usage, max_output_tokens=600)()
        with self.assertRaises(RuntimeError):
            asyncio.run(guarded("x" * 100))
        self.assertEqual(usage.get("total_tokens"), 1500)
        self.assertEqual(usage.get("model_calls"), 0)

    def test_budget_none_disables_guard(self) -> None:
        harness = _Harness()
        called = {"n": 0}

        async def inner(*_args, **_kwargs):
            called["n"] += 1
            return "ok"

        guarded = _token_guard(lambda: inner, None)()
        self.assertEqual(asyncio.run(guarded("x")), "ok")
        self.assertEqual(called["n"], 1)


if __name__ == "__main__":
    unittest.main()
