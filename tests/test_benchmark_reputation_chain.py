"""②c：口碑四级链（KB → BCI → 认证口碑 → 社媒 → 联网）行为测试。"""
from __future__ import annotations

import unittest

from utils.benchmark_reputation_chain import (
    _level,
    _receipt,
    bci_series_keys,
    enrich_matrix_reputation,
    normalize_model_name,
    run_reputation_chain,
)


def make_level(name: str, count: int, status: str | None = None, **extra):
    receipt = _receipt(
        f"RCPT-{name.upper()}", "Ray7", name.upper(), count, "2026-12-09",
        "social_comment", name, f"{name} {count}",
        "supported" if count else "empty",
    )
    return _level(name, receipt, status or ("ok" if count else "empty"), count, **extra)


def runner(name: str, count: int, status: str | None = None, **extra):
    return lambda _model: make_level(name, count, status, **extra)


def zero_chain(**overrides):
    levels = {
        "kb": runner("kb", 0), "bci": runner("bci", 0),
        "rep": runner("rep", 0), "soc": runner("soc", 0),
        "web": runner("web", 0),
    }
    levels.update(overrides)
    return run_reputation_chain("Ray7", **levels)


class ChainCompletionTests(unittest.TestCase):
    def test_all_zero_is_no_data_with_five_receipts(self):
        result = zero_chain()
        self.assertEqual(result["status"], "no_data")
        self.assertEqual(len(result["receipts"]), 5)
        for name in ("kb", "bci", "rep", "soc", "web"):
            self.assertIn(name, result["levels"])

    def test_error_is_blocked_not_no_data(self):
        result = zero_chain(rep=runner("rep", 0, "error"))
        self.assertEqual(result["status"], "blocked")
        self.assertNotEqual(result["status"], "no_data")
        self.assertEqual(len(result["receipts"]), 5)

    def test_hit_does_not_short_circuit_remaining_levels(self):
        calls: list[str] = []

        def track(name: str, count: int):
            def _run(_model):
                calls.append(name)
                return make_level(name, count)
            return _run

        result = run_reputation_chain(
            "Ray7", kb=track("kb", 2), bci=track("bci", 2313),
            rep=track("rep", 0), soc=track("soc", 5), web=track("web", 1),
        )
        self.assertEqual(calls, ["kb", "bci", "rep", "soc", "web"])
        self.assertEqual(len(result["receipts"]), 5)
        self.assertEqual(result["status"], "ok")

    def test_two_tables_are_not_merged(self):
        result = zero_chain(
            rep=runner("rep", 252, sources={"autohome": 200, "dongchedi": 52}),
            bci=runner(
                "bci", 2313,
                platforms={"dy": 1850, "xhs": 463, "wb": 0},
                time_window={"from": "2026-11-11T18:20:25+08:00",
                             "to": "2026-11-17T09:47:49+08:00"},
            ),
        )
        self.assertEqual(result["certified"]["count"], 252)
        self.assertEqual(result["social"]["count"], 2313)
        self.assertNotEqual(result["certified"]["count"], result["social"]["count"])
        self.assertEqual(result["social"]["sample_scope"], "非车主样本")


class AliasTests(unittest.TestCase):
    def test_ray7_aliases_normalize(self):
        for name in ("埃安RAY7", "埃安Ray7", "Ray7"):
            self.assertEqual(normalize_model_name(name), "Ray7")
            self.assertEqual(bci_series_keys(name), ["ray7", "埃安ray7"])

    def test_n7_does_not_match_n70(self):
        self.assertNotIn("n7", bci_series_keys("日产N7"))
        self.assertEqual(bci_series_keys("日产N7"), ["日产n7"])


class MatrixTwoTableTests(unittest.TestCase):
    def test_certified_and_social_written_as_separate_cells(self):
        matrix = {
            "models": [{"name": "Ray7"}],
            "dimensions": [],
            "cells": [],
            "evidence": [],
        }
        summary = enrich_matrix_reputation(
            matrix, ["Ray7"],
            kb=runner("kb", 1),
            bci=runner(
                "bci", 2313,
                platforms={"dy": 1850, "xhs": 463, "wb": 0},
                time_window={"from": "2026-11-11T18:20:25+08:00",
                             "to": "2026-11-17T09:47:49+08:00"},
            ),
            rep=runner("rep", 0, sources={"autohome": 0, "dongchedi": 0}),
            soc=runner("soc", 0),
            web=runner("web", 0),
        )
        self.assertEqual(summary["Ray7"]["social"]["count"], 2313)
        cert = next(c for c in matrix["cells"] if c["dimension"] == "认证车主口碑")
        social = next(c for c in matrix["cells"] if c["dimension"] == "社媒声量")
        self.assertEqual(cert["status"], "na")
        self.assertEqual(social["value"], 2313)
        self.assertIn("非车主样本", social["note"])
        self.assertEqual(len(matrix["evidence"]), 5)

    def test_fictional_model_all_zero_outputs_no_data_chain(self):
        matrix = {"models": [{"name": "ZZZ不存在9999"}], "dimensions": [], "cells": [], "evidence": []}
        summary = enrich_matrix_reputation(
            matrix, ["ZZZ不存在9999"],
            kb=runner("kb", 0), bci=runner("bci", 0), rep=runner("rep", 0),
            soc=runner("soc", 0), web=runner("web", 0),
        )
        self.assertEqual(summary["ZZZ不存在9999"]["status"], "no_data")
        for cell in matrix["cells"]:
            self.assertEqual(cell["status"], "na")
            self.assertIn("0 命中", cell["missing_reason"])
        self.assertEqual(len(matrix["evidence"]), 5)


if __name__ == "__main__":
    unittest.main()
