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
        self.assertEqual(_call_reserve(("abcd",), 100), 2 + 100)
        payload = '{"a": "你好"}'
        self.assertEqual(_call_reserve(({"a": "你好"},), 10), (len(payload) + 1) // 2 + 10)

    def test_call_within_reserve_proceeds(self) -> None:
        harness = _Harness()
        harness.total = 100
        result, calls = self._run_guard(harness, 2000, 100, 300, "x" * 40)
        self.assertEqual(result, "ok")
        self.assertEqual(calls, 1)
        self.assertLessEqual(harness.total, 2000)

    def test_last_call_is_blocked_before_overshoot(self) -> None:
        harness = _Harness()
        harness.total = 1500
        prompt = "x" * 100           # 预留 = 50 + 600 = 650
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
