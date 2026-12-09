# -*- coding: utf-8 -*-
"""数据落地区 / 入库管道 / 新鲜度账单测（不连业务库，不写生产数据）。"""
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "forecast-engine"))

from ingest import card_seed, detail, freshness, landing, pipeline  # noqa: E402
from ingest import status  # noqa: E402


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8-sig")
    return path


class MonthHelperTests(unittest.TestCase):
    def test_month_shift_across_year(self):
        self.assertEqual(pipeline.month_shift("2026-01", -1), "2025-12")
        self.assertEqual(pipeline.month_shift("2025-12", 1), "2026-01")

    def test_months_between(self):
        self.assertEqual(pipeline.months_between("2026-10", "2026-08"), 2)
        self.assertEqual(pipeline.months_between("2026-08", "2026-10"), -2)

    def test_expected_month_is_previous_month(self):
        self.assertEqual(freshness.expected_month("monthly", date(2026, 11, 30)), "2026-10")
        self.assertIsNone(freshness.expected_month("batch", date(2026, 11, 30)))


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_model_energy_aggregates_duplicates(self):
        path = _write(self.dir / "销量.csv",
                      "年,月,车型,新能源类型,数量\n"
                      "2026,1,测试车,纯电动,100\n"
                      "2026,1,测试车,纯电动,50\n"
                      "2026,2,测试车,插电式,200\n")
        parsed = pipeline.parse_model_energy(path)
        self.assertEqual(len(parsed["records"]), 2)
        self.assertEqual(parsed["total"], 350)
        self.assertEqual(parsed["months"], ["2026-01", "2026-02"])
        self.assertEqual(parsed["duplicate_keys"], 1)
        by_energy = {r["energy_type"]: r["sales"] for r in parsed["records"]}
        self.assertEqual(by_energy["纯电动"], 150)
        self.assertEqual(by_energy["插电式混合动力"], 200)

    def test_model_energy_rejects_bad_quantity(self):
        path = _write(self.dir / "bad.csv",
                      "年,月,车型,新能源类型,数量\n2026,1,测试车,纯电动,-3\n")
        with self.assertRaises(ValueError):
            pipeline.parse_model_energy(path)

    def test_wide_month_model_counts_month_index(self):
        path = _write(self.dir / "典型车型.csv",
                      "日期组合_新 (月),车A,车B\n"
                      "2026-01,10,\n"
                      "2026-02,20,30\n")
        parsed = pipeline.parse_wide_month_model(path)
        self.assertEqual(parsed["total"], 60)
        by_key = {(r["model"], r["month"]): r["month_index"] for r in parsed["records"]}
        self.assertEqual(by_key[("车A", "2026-01")], 1)
        self.assertEqual(by_key[("车A", "2026-02")], 2)
        self.assertEqual(by_key[("车B", "2026-02")], 1)


class CompareTests(unittest.TestCase):
    def _parsed(self):
        return {
            "months": ["2026-01", "2026-02"],
            "records": [
                {"model_key": "测试车", "model": "测试车", "energy_type": "纯电动",
                 "month": "2026-01", "sales": 150},
                {"model_key": "测试车", "model": "测试车", "energy_type": "纯电动",
                 "month": "2026-02", "sales": 200},
            ],
        }

    def test_consistent_overlap_marks_new_month(self):
        existing = {
            "kind": "energy",
            "values": {("测试车", "纯电动", "2026-01"): 150},
            "months": {"2026-01"},
        }
        diff = pipeline.compare(self._parsed(), existing)
        self.assertEqual(diff["matched_keys"], 1)
        self.assertEqual(diff["conflicts"], [])
        self.assertEqual(diff["new_months"], ["2026-02"])

    def test_conflicting_overlap_stops(self):
        existing = {
            "kind": "energy",
            "values": {("测试车", "纯电动", "2026-01"): 151},
            "months": {"2026-01"},
        }
        diff = pipeline.compare(self._parsed(), existing)
        self.assertEqual(len(diff["conflicts"]), 1)
        self.assertEqual(diff["conflicts"][0]["db"], 151)

    def test_batch_keeps_sha_prefix(self):
        batch = pipeline.new_batch("abcdef1234567890", date(2026, 11, 30))
        self.assertEqual(batch, "20261130-abcdef123456")


class DeriveLegacyTests(unittest.TestCase):
    def test_exact_overlap_and_new_month(self):
        retail = {("车A", "2026-01"): 10, ("车A", "2026-02"): 20}
        legacy = {("车A", "2026-01"): (10, 1)}
        diff = pipeline.derive_legacy_rows(retail, legacy)
        self.assertEqual(diff["matched"], 1)
        self.assertEqual(diff["conflicts"], [])
        self.assertEqual([(r["month"], r["month_index"], r["sales"]) for r in diff["new_rows"]],
                         [("2026-02", 2, 20)])

    def test_conflict_stops(self):
        retail = {("车A", "2026-01"): 11}
        legacy = {("车A", "2026-01"): (10, 1)}
        diff = pipeline.derive_legacy_rows(retail, legacy)
        self.assertEqual(len(diff["conflicts"]), 1)
        self.assertEqual(diff["new_rows"], [])

    def test_pre_tracking_month_ignored(self):
        retail = {("车A", "2025-01"): 5, ("车A", "2025-07"): 10}
        legacy = {("车A", "2025-07"): (10, 1), ("车B", "2025-01"): (3, 1)}
        diff = pipeline.derive_legacy_rows(retail, legacy)
        self.assertEqual(diff["missing"], [])
        self.assertEqual(diff["pre_tracking"], [("车A", "2025-01")])

    def test_history_and_gap(self):
        retail = {("车A", "2024-12"): 5, ("车A", "2026-02"): 20}
        legacy = {("车A", "2026-01"): (10, 1), ("车A", "2026-03"): (30, 2)}
        diff = pipeline.derive_legacy_rows(retail, legacy)
        self.assertEqual(diff["history"], [("车A", "2024-12")])
        self.assertEqual(len(diff["missing"]), 1)
        self.assertEqual(diff["new_rows"], [])


class DetailTests(unittest.TestCase):
    HEADER = ("企业简称,年,月,车型,新能源类型,排量L,排量段,品牌,车型系别,车型类别,车型级别,"
              "价格段,是否豪华,进口国产,新车型系别（使用-月报）,电动汽车续驶里程,价格区间,数量\n")
    FULL = "车企甲,2025,1,车A,纯电动,2.0T,1.0-1.6L,甲,自主,轿车,A级,10-20万,非豪华,国产,自主,500,10-20万,100\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_parses_energy_and_full_tier(self):
        path = _write(self.dir / "明细.csv", self.HEADER + self.FULL)
        parsed = detail.parse_detail(path)
        record = parsed["records"][0]
        self.assertEqual(record["energy_type"], "纯电动")
        self.assertEqual(record["series_new"], "自主")
        self.assertEqual(record["data_tier"], "full")
        self.assertEqual(parsed["missing_columns"], [])

    def test_missing_energy_downgrades_to_core_total(self):
        values = ["车企甲", "2025", "1", "车A"] + [""] * 13 + ["100"]
        path = _write(self.dir / "无能源.csv", self.HEADER + ",".join(values) + "\n")
        parsed = detail.parse_detail(path)
        self.assertEqual(parsed["records"][0]["data_tier"], "core_total")
        self.assertIsNone(parsed["records"][0]["energy_type"])

    def test_missing_model_stops(self):
        row = "车企甲,2025,1,,纯电动,2.0T,1.0-1.6L,甲,自主,轿车,A级,10-20万,非豪华,国产,自主,500,10-20万,100\n"
        path = _write(self.dir / "缺车型.csv", self.HEADER + row)
        with self.assertRaises(ValueError):
            detail.parse_detail(path)

    def test_compare_ignores_db_ahead_months(self):
        file_cells = {("车A", "2025-01"): 10, ("车A", "2025-02"): 20}
        db_cells = {("车A", "2025-01"): 10, ("车A", "2025-02"): 20, ("车A", "2025-03"): 30}
        matched, conflicts, missing, new = detail._compare_cells(file_cells, db_cells)
        self.assertEqual((matched, conflicts, missing, new), (2, [], [], []))

    def test_compare_incremental_after_db_max_ignores_history(self):
        file_cells = {("车A", "2026-06"): 10, ("车A", "2026-07"): 20}
        db_cells = {("车A", "2026-05"): 30}
        matched, conflicts, missing, new = detail._compare_cells(file_cells, db_cells)
        self.assertEqual(matched, 0)
        self.assertEqual(conflicts, [])
        self.assertEqual(missing, [])
        self.assertEqual(new, [("车A", "2026-06"), ("车A", "2026-07")])

    def test_aggregate_excludes_month_with_missing_energy(self):
        records = [
            {"model": "车A", "energy_type": "纯电动", "sales_volume": 10, "_month": "2025-01"},
            {"model": "车A", "energy_type": None, "sales_volume": 5, "_month": "2025-01"},
            {"model": "车A", "energy_type": "纯电动", "sales_volume": 20, "_month": "2025-02"},
        ]
        agg = detail.aggregate_records(records)
        self.assertNotIn(("车A", "纯电动", "2025-01"), agg["by_energy"])
        self.assertEqual(agg["by_model"][("车A", "2025-01")], 15)
        self.assertEqual(agg["no_energy_months"], ["2025-01"])


class LandingScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cards = card_seed.CARDS

    def tearDown(self):
        self.tmp.cleanup()

    def test_docs_ignored_and_unknown_pending(self):
        _write(self.dir / "TASKS.md", "# 任务\n")
        _write(self.dir / "随便看看.csv", "姓名,部门\n张三,市场\n")
        _write(self.dir / "车型销量.csv",
               "年,月,车型,新能源类型,数量\n2026,1,车A,纯电动,10\n")
        result = landing.scan(self.dir, self.cards)
        names = {item["file_name"] for item in result["candidates"]}
        pending = {item["file_name"] for item in result["pending"]}
        ignored = set(result["ignored_files"])
        self.assertIn("车型销量.csv", names)
        self.assertIn("随便看看.csv", pending)
        self.assertIn("TASKS.md", ignored)

    def test_latest_file_wins_and_old_is_superseded(self):
        older = _write(self.dir / "a.csv", "年,月,车型,新能源类型,数量\n2026,1,车A,纯电动,10\n")
        newer = _write(self.dir / "b.csv", "年,月,车型,新能源类型,数量\n2026,2,车A,纯电动,20\n")
        os.utime(older, (1_700_000_000, 1_700_000_000))
        os.utime(newer, (1_800_000_000, 1_800_000_000))
        result = landing.scan(self.dir, self.cards)
        self.assertEqual([item["file_name"] for item in result["candidates"]], ["b.csv"])
        self.assertEqual([item["file_name"] for item in result["superseded"]], ["a.csv"])

    def test_candidate_card_status_is_active(self):
        _write(self.dir / "车型销量.csv",
               "年,月,车型,新能源类型,数量\n2026,1,车A,纯电动,10\n")
        result = landing.scan(self.dir, self.cards)
        self.assertEqual(result["candidates"][0]["card_id"], "sales_model_energy")


class DataContractTests(unittest.TestCase):
    """三方对账：卡登记 / 实际表 / 消费方声明（不连库，探测结果注入）。"""

    CARD = {
        "card_id": "sales_model_detail",
        "name": "明细",
        "target_table": "public.new_car_monthly_sales_detail",
        "caliber_kind": "retail_insurance",
        "latest_data_month": "2026-05",
        "status": "active",
        "consumed_by": [{"consumer": "benchmark_monthly_sales", "module": "tools"}],
    }

    def _verify(self, card, probe):
        class FakeCache:
            def __init__(self, _conn):
                pass

            def probe(self, _table):
                return probe

            def close(self):
                pass

        with mock.patch.object(status, "ProbeCache", FakeCache):
            return status.verify_consumer(None, "benchmark_monthly_sales", [card],
                                          "public.new_car_monthly_sales_detail")

    def test_batch_code_normalized_to_month(self):
        self.assertEqual(status._month_text("20261111T113525"), "2026-11")
        self.assertEqual(status._month_text("2026-11"), "2026-11")
        self.assertIsNone(status._month_text(None))

    def test_consistent_three_way_passes(self):
        probe = {"rows": 1, "models": 1580, "min_month": "2022-01",
                 "max_month": "2026-05", "error": None}
        result = self._verify(dict(self.CARD), probe)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["checks"][0]["problems"], [])

    def test_card_latest_not_match_actual_errors(self):
        probe = {"rows": 1, "models": 1580, "min_month": "2022-01",
                 "max_month": "2026-04", "error": None}
        result = self._verify(dict(self.CARD), probe)
        self.assertEqual(result["status"], "error")
        self.assertIn("卡登记最新月", result["error"])

    def test_caliber_mismatch_errors(self):
        card = dict(self.CARD, caliber_kind="wholesale")
        probe = {"rows": 1, "models": 1580, "min_month": "2022-01",
                 "max_month": "2026-05", "error": None}
        result = self._verify(card, probe)
        self.assertEqual(result["status"], "error")
        self.assertIn("口径不符", result["error"])

    def test_below_declared_min_month_errors(self):
        probe = {"rows": 1, "models": 1580, "min_month": "2022-01",
                 "max_month": "2026-03", "error": None}
        card = dict(self.CARD, latest_data_month="2026-03")
        result = self._verify(card, probe)
        self.assertEqual(result["status"], "error")
        self.assertIn("声明下限", result["error"])

    def test_consumer_not_registered_on_card_errors(self):
        card = dict(self.CARD, consumed_by=[])
        probe = {"rows": 1, "models": 1580, "min_month": "2022-01",
                 "max_month": "2026-05", "error": None}
        result = self._verify(card, probe)
        self.assertEqual(result["status"], "error")
        self.assertIn("consumed_by", result["error"])

    def test_state_rules(self):
        card = {"consumed_by": [{"consumer": "x"}], "caliber_kind": "retail"}
        probe_ok = {"error": None}
        self.assertEqual(status._state(card, probe_ok, 0)[0], status.HEALTHY)
        self.assertEqual(status._state(card, probe_ok, 2)[0], status.STALE)
        self.assertEqual(status._state(dict(card, consumed_by=[]), probe_ok, 0)[0], status.UNUSED)
        self.assertEqual(status._state(card, {"error": "无权限"}, 0)[0], status.UNDETERMINED)

    def test_wiring_gaps_detect_missing_declaration(self):
        cards = [dict(self.CARD, consumed_by=[{"consumer": "no.such.consumer"}])]
        gaps = status.wiring_gaps(cards)
        self.assertTrue(any("无声明" in gap["problem"] for gap in gaps))
        self.assertTrue(any(gap["consumer"] == "no.such.consumer" for gap in gaps))

    def test_validate_cards_requires_consumed_by_and_caliber(self):
        bad = {"card_id": "x", "status": "registered"}
        problems = status.validate_cards([bad])
        self.assertTrue(any("consumed_by" in p for p in problems))
        self.assertTrue(any("caliber_kind" in p for p in problems))
        self.assertEqual(status.validate_cards([{"card_id": "y", "status": "deprecated"}]), [])
        self.assertEqual(status.validate_cards([dict(self.CARD, status="registered")]), [])

    def test_markdown_contains_principle_and_rows(self):
        rows = [{
            "card_id": "sales_model_detail", "name": "车型级上险明细",
            "target_table": "public.new_car_monthly_sales_detail",
            "caliber": "上险/零售", "models": 1580, "month_range": ["2022-01", "2026-05"],
            "latest_data_month": "2026-05", "expected_month": "2026-10", "lag_months": 5,
            "state": "过期", "state_reason": "落后应到月 5 个月",
            "consumed_by": ["benchmark_monthly_sales"], "updated_at": "2026-11-30T17:00:00",
        }]
        text = status.render_markdown(rows, [])
        self.assertIn("判表原则", text)
        self.assertIn("| 车型级上险明细 |", text)
        self.assertIn("过期", text)


if __name__ == "__main__":
    unittest.main()
