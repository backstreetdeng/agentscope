"""统一证据契约单测（MKT-003 P1-2）。"""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from utils.evidence_contract import (
    SCHEMA_VERSION,
    SOURCE_KINDS,
    SOURCE_ROLES,
    SOURCE_TIERS,
    canonical_evidence,
    normalize_benchmark_evidence,
    normalize_evidence_candidate,
    normalize_monthly_node,
    validate_evidence,
)

HEX64_A = "a" * 64
HEX64_B = "b" * 64


def _valid_record() -> dict:
    return canonical_evidence(
        id="EV-1",
        source_kind="web",
        source_tier="P1",
        source_role="original",
        source_name="web_fetch",
        source_url="https://example.com/a",
        retrieved_at="2026-12-01T10:00:00",
        as_of="2026-12-01",
        quote="逐字摘录",
        content_sha256=HEX64_A,
        receipt_ids=["R001"],
        lineage=["R000"],
    )


class ContractTest(unittest.TestCase):
    def test_normalize_three_sources(self) -> None:
        # 1) MKT-001 月报研究节点：domain 映射 source_kind，response_sha256 -> content_sha256
        node = {
            "id": "R001",
            "domain": "miit",
            "tool": "miit_search",
            "receipt": "runtime/receipts/R001.txt",
            "response_sha256": HEX64_A,
            "retrieved_at": "2026-12-01T10:00:00",
            "args": {"url": "https://miit.gov.cn/notice"},
        }
        monthly = normalize_monthly_node(node)
        self.assertEqual(monthly["schema_version"], SCHEMA_VERSION)
        self.assertEqual(monthly["id"], "R001")
        self.assertEqual(monthly["source_kind"], "structured")
        self.assertEqual(monthly["source_name"], "miit_search")
        self.assertEqual(monthly["source_url"], "https://miit.gov.cn/notice")
        self.assertEqual(monthly["content_sha256"], HEX64_A)
        self.assertEqual(monthly["receipt_ids"], ["R001"])
        self.assertEqual(monthly["retrieved_at"], "2026-12-01T10:00:00")
        self.assertEqual(monthly["source_tier"], "unknown")
        self.assertEqual(monthly["source_role"], "unknown")

        # 2) benchmark DAG-EV：source_type 映射 source_kind，fingerprint -> content_sha256
        ev = {
            "id": "DAG-EV-001",
            "source_type": "web_page",
            "source_tier": "P1",
            "source_name": "web_fetch",
            "url_or_record_id": "https://example.com/article",
            "published_at": "2026-09-15",
            "quote": "原文逐字片段",
            "receipt_ids": ["R002"],
            "retrieved_at": "2026-12-01T10:00:00",
            "fingerprint": HEX64_B,
        }
        benchmark = normalize_benchmark_evidence(ev)
        self.assertEqual(benchmark["id"], "DAG-EV-001")
        self.assertEqual(benchmark["source_kind"], "web")
        self.assertEqual(benchmark["source_tier"], "P1")
        self.assertEqual(benchmark["source_name"], "web_fetch")
        self.assertEqual(benchmark["source_url"], "https://example.com/article")
        self.assertEqual(benchmark["quote"], "原文逐字片段")
        self.assertEqual(benchmark["content_sha256"], HEX64_B)
        self.assertEqual(benchmark["receipt_ids"], ["R002"])

        # 3) 访谈证据候选（对象）：固定 interview 来源，其余空
        candidate = SimpleNamespace(
            evidence_id="ev-9",
            kind="interview",
            interview_id="intv-7",
            question_id=3,
            speaker="张三",
            quote="受访者原话",
        )
        interview = normalize_evidence_candidate(candidate)
        self.assertEqual(interview["id"], "ev-9")
        self.assertEqual(interview["source_kind"], "interview")
        self.assertEqual(interview["source_name"], "interview:intv-7")
        self.assertEqual(interview["receipt_ids"], ["ev-9"])
        self.assertEqual(interview["source_url"], "")
        self.assertEqual(interview["content_sha256"], "")
        self.assertEqual(interview["source_tier"], "unknown")
        self.assertEqual(interview["source_role"], "unknown")

    def test_validate_reports_problems(self) -> None:
        missing_id = _valid_record()
        missing_id["id"] = ""
        self.assertTrue(validate_evidence(missing_id))

        missing_source = _valid_record()
        missing_source["quote"] = ""
        missing_source["source_url"] = ""
        missing_source["receipt_ids"] = []
        self.assertTrue(validate_evidence(missing_source))

        bad_tier = _valid_record()
        bad_tier["source_tier"] = "P9"
        self.assertTrue(validate_evidence(bad_tier))

        bad_hash = _valid_record()
        bad_hash["content_sha256"] = "not-a-sha256"
        self.assertTrue(validate_evidence(bad_hash))

    def test_valid_record_has_no_problems(self) -> None:
        self.assertEqual(validate_evidence(_valid_record()), [])

    def test_unknown_enums_normalize_to_unknown(self) -> None:
        record = canonical_evidence(
            id="EV-X",
            source_kind="bogus",
            source_tier="P9",
            source_role="boss",
        )
        self.assertEqual(record["source_kind"], "unknown")
        self.assertEqual(record["source_tier"], "unknown")
        self.assertEqual(record["source_role"], "unknown")
        self.assertIn(record["source_kind"], SOURCE_KINDS)
        self.assertIn(record["source_tier"], SOURCE_TIERS)
        self.assertIn(record["source_role"], SOURCE_ROLES)


if __name__ == "__main__":
    unittest.main()
