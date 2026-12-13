"""生产 job 接入阶段契约：成功 / 失败 / 取消三条路径都按注册表收口。

覆盖：
- 成功路径按 s6/s8/s9 契约核对交付产物，写 contract-audit.json，不产生恢复记录；
- 契约违规时按注册表 failure_policy 走（s9=abort 直接抛错，不吞异常、不降级成 warning）；
- blocked 交付不越过既有产品语义（不因缺报告把 blocked 变 failed）；
- 失败路径保留原始异常类型与消息，只追加 recovery.jsonl；
- 取消路径仍抛 BenchmarkJobCancelled，不写审计与恢复记录；
- BENCHMARK_JOB_STAGE_CONTRACT=off 可整体退回旧整跑行为。
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

import app

RUN_ID = "bm-20260101-000000-aaaaaaaa"
SKILL_RUN_ID = "skill-20260101-000000-bbbbbbbb"


def _write(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class _FakeJobs:
    def __init__(self) -> None:
        self.attached: list[tuple[str, object]] = []
        self.meta: dict = {}

    def attach_future(self, run_id: str, future) -> None:
        self.attached.append((run_id, future))

    def set_meta(self, run_id: str, **fields) -> None:
        self.meta.update(fields)


class BenchmarkJobContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.run_root = self.root / "skill-run"
        (self.run_root / "outputs").mkdir(parents=True)
        self.events: list[dict] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _payload(self) -> dict:
        return {"question": "零跑B10 对 铂智3X 续航快充", "resume_run_id": SKILL_RUN_ID}

    def _run_job(self, stream) -> _FakeJobs:
        jobs = _FakeJobs()

        def emit(event: dict) -> None:
            self.events.append(event)

        with mock.patch.object(app, "load_json_config", return_value={}), \
                mock.patch.object(app, "_preflight_benchmark_model_key", lambda *a, **k: None), \
                mock.patch.object(app, "stream_benchmark_query", stream):
            app._execute_benchmark_job(jobs, RUN_ID, self._payload(), emit)
        return jobs

    def _stream(self, *, blocked: bool = False, error: BaseException | None = None):
        async def stream(question, emit, **kwargs):
            emit({
                "type": "start",
                "run_id": SKILL_RUN_ID,
                "workspace": str(self.run_root),
            })
            if error is not None:
                raise error
            emit({
                "type": "final",
                "run_id": SKILL_RUN_ID,
                "workspace": str(self.run_root),
                "blocked": blocked,
                "validation": {"status": "passed" if not blocked else "failed"},
                "delivery": "delivered" if not blocked else "partial",
            })

        return stream

    def _audit(self) -> dict:
        return json.loads(
            (self.run_root / "outputs" / "contract-audit.json").read_text(encoding="utf-8")
        )

    def _recovery(self) -> list[dict]:
        return _read_jsonl(self.run_root / "recovery.jsonl")

    def test_success_path_writes_contract_audit_without_recovery(self):
        _write(self.run_root / "outputs" / "benchmark-matrix.json", "{}")
        _write(self.run_root / "outputs" / "benchmark-report.md", "# 报告")

        self._run_job(self._stream())

        audit = self._audit()
        self.assertEqual(audit["contract_version"], "benchmark-stage-contract@1")
        self.assertEqual(audit["run_id"], SKILL_RUN_ID)
        self.assertEqual(audit["violations"], [])
        self.assertFalse(audit["fatal"])
        self.assertEqual(
            [item["stage"] for item in audit["checks"]], ["s6", "s8", "s9"],
        )
        self.assertEqual(self._recovery(), [])

    def test_missing_report_aborts_per_s9_policy(self):
        _write(self.run_root / "outputs" / "benchmark-matrix.json", "{}")

        with self.assertRaises(app.BenchmarkContractViolation) as caught:
            self._run_job(self._stream())

        message = str(caught.exception)
        self.assertIn("benchmark-report.md", message)
        audit = self._audit()
        self.assertTrue(audit["fatal"])
        self.assertEqual(audit["action"], "abort")
        stages = [item["stage"] for item in audit["violations"]]
        self.assertEqual(stages, ["s8", "s9"])
        records = self._recovery()
        self.assertTrue(records)
        self.assertEqual(records[-1]["stage"], "s9")
        self.assertEqual(records[-1]["action"], "abort")
        self.assertEqual(records[-1]["failure_class"], "gate_blocked")
        violations = [item for item in self.events if item.get("type") == "contract_violation"]
        self.assertTrue(violations)
        self.assertTrue(violations[-1]["fatal"])

    def test_blocked_delivery_keeps_existing_semantics(self):
        _write(self.run_root / "outputs" / "benchmark-matrix.json", "{}")

        self._run_job(self._stream(blocked=True))

        audit = self._audit()
        self.assertEqual(audit["skipped"], "blocked")
        self.assertEqual(audit["violations"], [])
        self.assertEqual(self._recovery(), [])

    def test_failure_path_keeps_original_error_and_records_recovery(self):
        with self.assertRaises(RuntimeError) as caught:
            self._run_job(self._stream(error=RuntimeError("上游服务 timed out")))

        self.assertEqual(str(caught.exception), "上游服务 timed out")
        records = self._recovery()
        self.assertTrue(records)
        self.assertEqual(records[-1]["failure_class"], "timeout")
        self.assertEqual(records[-1]["stage"], "job")
        self.assertFalse((self.run_root / "outputs" / "contract-audit.json").is_file())

    def test_cancel_path_still_cancels_without_audit(self):
        with self.assertRaises(app.BenchmarkJobCancelled):
            self._run_job(self._stream(error=asyncio.CancelledError()))

        self.assertFalse((self.run_root / "outputs" / "contract-audit.json").is_file())
        self.assertEqual(self._recovery(), [])

    def test_rollback_switch_restores_legacy_behavior(self):
        _write(self.run_root / "outputs" / "benchmark-matrix.json", "{}")

        with mock.patch.dict(os.environ, {app.BENCHMARK_JOB_CONTRACT_SWITCH: "off"}):
            self._run_job(self._stream())

        self.assertFalse((self.run_root / "outputs" / "contract-audit.json").is_file())
        self.assertEqual(self._recovery(), [])


if __name__ == "__main__":
    unittest.main()
