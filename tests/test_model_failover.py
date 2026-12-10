# -*- coding: utf-8 -*-
"""API678 主备 key：预检切换、失败切换、脱敏留痕。"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agentscope.credential import OpenAICredential

from utils import model_failover
from utils.model_failover import (
    FailoverOpenAIChatModel,
    is_quota_error,
    key_id,
    preflight_provider,
)

MAIN_KEY = "sk-main-1111"
SUB_KEY = "sk-sub-2222"


class KeyHelpersTests(unittest.TestCase):
    def test_quota_error_detection(self):
        self.assertTrue(is_quota_error(Exception("余额不足，请充值")))
        self.assertTrue(is_quota_error(Exception("402 Payment Required")))
        self.assertTrue(is_quota_error(Exception("quota exceeded")))
        self.assertFalse(is_quota_error(Exception("connection timeout")))

    def test_key_id_contains_only_suffix_and_hash(self):
        mark = key_id(MAIN_KEY)
        self.assertTrue(mark.endswith("1111-") or "1111" in mark)
        self.assertNotIn(MAIN_KEY, mark)
        self.assertNotIn("sk-main", mark)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(os.environ, {
            "MODEL_KEY_EVENT_DIR": self.tmp.name,
            "TEST_API678_KEY": MAIN_KEY,
            "TEST_API678_KEY_SUB": SUB_KEY,
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("API678_KEY_PREFERRED", None)
        self.provider = {
            "api_key_env": "TEST_API678_KEY",
            "api_key_env_sub": "TEST_API678_KEY_SUB",
            "base_url": "https://example.invalid/v1",
            "model": "test-model",
        }

    def _events_text(self) -> str:
        return "".join(
            path.read_text(encoding="utf-8")
            for path in Path(self.tmp.name).glob("*.jsonl")
        )

    def test_main_quota_switches_to_sub(self):
        calls: list[str] = []

        def fake_request(_provider, key, _timeout):
            calls.append(key)
            if key == MAIN_KEY:
                raise Exception("insufficient balance: 余额不足")

        with mock.patch.object(model_failover, "_minimal_request", fake_request):
            result = preflight_provider(self.provider)
        self.assertTrue(result["ok"])
        self.assertEqual(result["key_role"], "sub")
        self.assertTrue(result["switched"])
        self.assertEqual(calls, [MAIN_KEY, SUB_KEY])
        self.assertEqual(os.environ.get("API678_KEY_PREFERRED"), "sub")
        text = self._events_text()
        self.assertNotIn(MAIN_KEY, text)
        self.assertNotIn(SUB_KEY, text)

    def test_both_unavailable_blocks_start(self):
        def fake_request(_provider, _key, _timeout):
            raise Exception("quota exceeded")

        with mock.patch.object(model_failover, "_minimal_request", fake_request):
            result = preflight_provider(self.provider)
        self.assertFalse(result["ok"])
        self.assertIn("quota", result["error"].lower())
        text = self._events_text()
        self.assertNotIn(MAIN_KEY, text)
        self.assertNotIn(SUB_KEY, text)

    def test_non_quota_main_failure_does_not_switch(self):
        calls: list[str] = []

        def fake_request(_provider, key, _timeout):
            calls.append(key)
            raise Exception("connection refused")

        with mock.patch.object(model_failover, "_minimal_request", fake_request):
            result = preflight_provider(self.provider)
        self.assertFalse(result["ok"])
        self.assertEqual(calls, [MAIN_KEY])


class FailoverModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(os.environ, {
            "MODEL_KEY_EVENT_DIR": self.tmp.name,
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.model = FailoverOpenAIChatModel(
            credential=OpenAICredential(api_key=MAIN_KEY, base_url="https://example.invalid/v1"),
            fallback_credential=OpenAICredential(api_key=SUB_KEY, base_url="https://example.invalid/v1"),
            model="test-model",
            stream=False,
            max_retries=0,
        )

    def _events_text(self) -> str:
        return "".join(
            path.read_text(encoding="utf-8")
            for path in Path(self.tmp.name).glob("*.jsonl")
        )

    async def test_switches_once_then_succeeds(self):
        from agentscope.model import OpenAIChatModel

        calls: list[str] = []

        async def fake_call(model_self, messages, tools=None, tool_choice=None, **kwargs):
            calls.append(model_self.credential.api_key.get_secret_value())
            if len(calls) == 1:
                raise Exception("余额不足")
            return "ok"

        with mock.patch.object(OpenAIChatModel, "__call__", fake_call):
            result = await self.model([], None, None)
        self.assertEqual(result, "ok")
        self.assertEqual(calls, [MAIN_KEY, SUB_KEY])
        self.assertEqual(self.model.credential.api_key.get_secret_value(), SUB_KEY)
        text = self._events_text()
        self.assertIn("switch", text)
        self.assertNotIn(MAIN_KEY, text)
        self.assertNotIn(SUB_KEY, text)

    async def test_both_fail_raises_readable_error(self):
        from agentscope.model import OpenAIChatModel

        async def fake_call(_model_self, _messages, tools=None, tool_choice=None, **kwargs):
            raise Exception("quota exceeded")

        with mock.patch.object(OpenAIChatModel, "__call__", fake_call):
            with self.assertRaises(RuntimeError) as ctx:
                await self.model([], None, None)
        self.assertIn("主/备 API678 key 均不可用", str(ctx.exception))
        text = self._events_text()
        self.assertNotIn(MAIN_KEY, text)
        self.assertNotIn(SUB_KEY, text)


class ModelFactoryPreferredKeyTests(unittest.TestCase):
    def test_preflight_preferred_sub_becomes_primary(self):
        from utils.model_factory import build_model

        provider = {
            "type": "openai_compatible",
            "base_url": "https://example.invalid/v1",
            "model": "test-model",
            "api_key_env": "TEST_API678_KEY",
            "api_key_env_sub": "TEST_API678_KEY_SUB",
            "stream": False,
        }
        with mock.patch.dict(os.environ, {
            "TEST_API678_KEY": MAIN_KEY,
            "TEST_API678_KEY_SUB": SUB_KEY,
            "API678_KEY_PREFERRED": "sub",
        }, clear=False):
            built = build_model({
                "active_provider": "p",
                "providers": {"p": provider},
            })
        self.assertEqual(built.credential.api_key.get_secret_value(), SUB_KEY)
        self.assertEqual(
            built._fallback_credential.api_key.get_secret_value(), MAIN_KEY,
        )


if __name__ == "__main__":
    unittest.main()
