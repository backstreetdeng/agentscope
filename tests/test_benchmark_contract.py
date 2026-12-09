"""证据等级契约单测：格只存回执，等级由台账纯函数派生，顺序无关。"""
from __future__ import annotations

import itertools
import re
import unittest
from pathlib import Path

from utils.benchmark_contract import (
    CONTRACT_VERSION,
    cell_tier,
    cell_receipt_tiers,
    evidence_tier,
    ledger_index,
    manual_tier_assignments,
    materialize_tiers,
    primary_receipt,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _ledger() -> dict:
    return ledger_index([
        {"id": "P0-A", "source_kind": "structured", "source": "miit.test",
         "published_at": "2026-09-01"},
        {"id": "P0-B", "source_kind": "structured", "source": "miit.test",
         "published_at": "2026-10-01"},
        {"id": "P1-A", "source_name": "官方配置页", "published_at": "2026-09-15"},
        {"id": "P2-A", "source_kind": "web", "published_at": "2026-11-01"},
    ])


class EvidenceTierTests(unittest.TestCase):
    def test_classification(self):
        self.assertEqual(
            evidence_tier({"source_kind": "structured", "source": "miit.test"}), "P0",
        )
        self.assertEqual(evidence_tier({"source_name": "官方配置页"}), "P1")
        self.assertEqual(evidence_tier({"source_kind": "web"}), "P2")
        self.assertEqual(evidence_tier({"tier": "p1", "source_kind": "web"}), "P1")

    def test_structured_is_not_blanket_p0(self):
        # 库内非 MIIT 结构化数据（上险销量）只能 P1，不得误升 P0。
        self.assertEqual(
            evidence_tier({
                "source_kind": "structured",
                "source": "public.new_car_monthly_sales_detail",
            }),
            "P1",
        )

    def test_third_party_aggregator_is_p1(self):
        self.assertEqual(
            evidence_tier({
                "source_kind": "third_party_aggregator",
                "source": "external_data.xl16888_model_sales_monthly",
            }),
            "P1",
        )

    def test_social_and_reputation_are_p2(self):
        self.assertEqual(evidence_tier({"source_kind": "social_comment"}), "P2")
        self.assertEqual(evidence_tier({"source_kind": "reputation_review"}), "P2")

    def test_contract_version_present(self):
        self.assertTrue(CONTRACT_VERSION)


class CellTierTests(unittest.TestCase):
    def test_p0_wins_in_any_write_order(self):
        ledger = _ledger()
        tiers = {
            cell_tier({"receipt_id": list(order)}, ledger)
            for order in itertools.permutations(["P0-A", "P1-A", "P2-A"])
        }
        self.assertEqual(tiers, {"P0"})

    def test_all_six_orders_are_identical(self):
        ledger = _ledger()
        results = [
            cell_tier({"receipt_id": list(order)}, ledger)
            for order in itertools.permutations(["P1-A", "P2-A", "P0-B"])
        ]
        self.assertEqual(len(results), 6)
        self.assertEqual(set(results), {"P0"})

    def test_unknown_receipts_default_p2(self):
        self.assertEqual(cell_tier({"receipt_id": "MIIT-79413"}, _ledger()), "P2")

    def test_receipt_tiers_excludes_unknown(self):
        rows = cell_receipt_tiers({"receipt_id": ["P0-A", "MIIT-X"]}, _ledger())
        self.assertEqual(rows, [("P0-A", "P0")])

    def test_primary_receipt_latest_within_top_tier(self):
        ledger = _ledger()
        self.assertEqual(primary_receipt({"receipt_id": ["P0-A", "P0-B"]}, ledger), "P0-B")
        self.assertEqual(primary_receipt({"receipt_id": ["P0-A", "P2-A"]}, ledger), "P0-A")


class NoManualTierTests(unittest.TestCase):
    def test_declared_lower_tier_is_flagged(self):
        matrix = {
            "cells": [{"model": "X", "dimension": "d", "receipt_id": "P0-A", "source_tier": "P2"}],
            "evidence": [{"id": "P0-A", "source_kind": "structured", "source": "miit.test"}],
        }
        issues = manual_tier_assignments(matrix)
        self.assertTrue(issues)
        self.assertIn("P0", issues[0])

    def test_materialize_is_idempotent_and_derived(self):
        matrix = {
            "cells": [{"model": "X", "dimension": "d", "receipt_id": ["P0-A", "P2-A"]}],
            "evidence": [
                {"id": "P0-A", "source_kind": "structured", "source": "miit.test"},
                {"id": "P2-A", "source_kind": "web"},
            ],
        }
        self.assertEqual(materialize_tiers(matrix), 1)
        self.assertEqual(matrix["cells"][0]["source_tier"], "P0")
        self.assertEqual(materialize_tiers(matrix), 0)
        self.assertEqual(manual_tier_assignments(matrix), [])

    def test_no_literal_tier_assignment_in_implementation(self):
        pattern = re.compile(r"""source_tier["']?\s*\]?\s*[:=]\s*["']P[0-9]""")
        skip = {"tests", "runtime", "outputs", "backup", "docs", ".git", "logs", "temp"}
        hits: list[str] = []
        for path in PROJECT_ROOT.rglob("*.py"):
            if any(part in skip for part in path.parts):
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for number, line in enumerate(lines, start=1):
                if pattern.search(line):
                    hits.append(f"{path.relative_to(PROJECT_ROOT)}:{number}")
        self.assertEqual(hits, [], f"仍有手写 tier：{hits}")


if __name__ == "__main__":
    unittest.main()
