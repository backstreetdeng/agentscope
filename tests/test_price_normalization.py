from __future__ import annotations

import unittest
from pathlib import Path

from utils.price_normalization import (
    LANDING_MISSING,
    MSRP_NOTE,
    classify_price_source,
    estimate_landing_from_guide,
    load_landing_params,
    normalize_editor_market_price,
    normalize_msrp,
    normalize_transaction_price,
    parse_price_range,
    summarize_landing_from_rows,
    validate_landing_price,
    validate_price_fields,
)


class SourceClassificationTest(unittest.TestCase):
    def test_three_sources_map_to_three_columns(self) -> None:
        self.assertEqual(classify_price_source("dongchedi_koubei")["column"], "dongchedi_owner_price")
        self.assertEqual(classify_price_source("public.autohome_koubei")["column"],
                         "user_submitted_price")
        self.assertEqual(classify_price_source("xl16888")["column"], "editor_market_price")
        self.assertEqual(
            classify_price_source("policy_monitor.website_vehicle_discount_events")["column"],
            "editor_market_price")
        self.assertEqual(classify_price_source("price_activity_ledger")["column"],
                         "editor_market_price")

    def test_unknown_source_is_unclassified(self):
        record = classify_price_source("some_unknown_source")
        self.assertFalse(record["classified"])
        self.assertEqual(record["column"], "unclassified")


class TransactionPriceTest(unittest.TestCase):
    def _rows(self, source: str, values: list[tuple[float, str, str, str]]) -> list[dict]:
        return [
            {"source": source, "price_wan": value, "date": when,
             "city": city, "config": config,
             "collected_at": "2026-12-01T10:00:00+08:00"}
            for value, when, city, config in values
        ]

    def test_dongchedi_stats_only_inside_source(self) -> None:
        rows = self._rows("dongchedi_koubei", [
            (13.0, "2026-09", "北京", "625 Max"),
            (15.0, "2026-10", "上海", "625 Max"),
            (14.0, "2026-10", "杭州", "510 Max"),
        ])
        record = normalize_transaction_price(
            rows, column="dongchedi_owner_price", value_keys=("price_wan",))
        self.assertTrue(record["available"])
        self.assertNotIn("median", record)
        source = record["by_source"]["dongchedi_koubei"]
        self.assertEqual(source["n"], 3)
        self.assertEqual(source["median"], 14.0)
        self.assertEqual((source["date_min"], source["date_max"]), ("2026-09", "2026-10"))
        self.assertEqual(source["city_n"], 3)
        self.assertEqual(source["config_n"], 2)
        self.assertEqual(validate_price_fields(record), [])

    def test_other_column_rows_fall_into_unclassified(self) -> None:
        rows = self._rows("dongchedi_koubei", [(13.0, "2026-09", "北京", "A")])
        rows += self._rows("autohome_koubei", [(12.0, "2026-09", "北京", "A")])
        record = normalize_transaction_price(rows, column="dongchedi_owner_price")
        self.assertEqual(record["by_source"]["dongchedi_koubei"]["n"], 1)
        self.assertNotIn("autohome_koubei", record["by_source"])
        self.assertEqual(len(record["unclassified"]), 1)
        self.assertEqual(record["unclassified"][0]["column"], "user_submitted_price")

    def test_landing_never_estimated(self) -> None:
        rows = self._rows("dongchedi_koubei", [(13.0, "2026-09", "北京", "A")])
        record = normalize_transaction_price(rows, column="dongchedi_owner_price")
        self.assertFalse(record["landing"]["available"])
        self.assertIn("估算", record["landing"]["reason"])
        self.assertEqual(record["landing"]["reason"], LANDING_MISSING)

        rows[0]["landing_price_wan"] = 14.5
        with_landing = normalize_transaction_price(
            rows, column="dongchedi_owner_price", landing_keys=("landing_price_wan",))
        self.assertTrue(with_landing["landing"]["available"])
        self.assertEqual(with_landing["landing"]["median"], 14.5)
        self.assertEqual(with_landing["landing"]["source"], "dongchedi_koubei")
        self.assertEqual(validate_price_fields(with_landing), [])

    def test_user_submitted_column_keeps_own_source(self) -> None:
        rows = self._rows("autohome_koubei", [
            (16.8, "2026-08", "北京", "Ultra"),
            (16.78, "2026-07", "上海", "Ultra"),
        ])
        record = normalize_transaction_price(rows, column="user_submitted_price")
        self.assertEqual(record["by_source"]["autohome_koubei"]["n"], 2)
        self.assertNotIn("median", record)
        self.assertEqual(validate_price_fields(record), [])


class EditorMarketPriceTest(unittest.TestCase):
    def test_editor_sources_are_separate(self) -> None:
        rows = [
            {"source": "policy_monitor.website", "offer_price_wan": 10.99,
             "discount_amount_wan": 1.0, "date": "2026-09-10",
             "collected_at": "2026-12-01T10:00:00+08:00"},
            {"source": "policy_monitor.website", "offer_price_wan": 11.99,
             "discount_amount_wan": 0.8, "date": "2026-09-11",
             "collected_at": "2026-12-01T10:00:00+08:00"},
            {"source": "xl16888", "activity_text": "限时优惠 1 万",
             "collected_at": "2026-12-02T09:00:00+08:00"},
        ]
        record = normalize_editor_market_price(rows)
        self.assertNotIn("median", record)
        self.assertEqual(sorted(record["by_source"]), ["policy_monitor.website", "xl16888"])
        policy = record["by_source"]["policy_monitor.website"]
        self.assertEqual(policy["offer"]["n"], 2)
        self.assertEqual((policy["offer"]["min"], policy["offer"]["max"]), (10.99, 11.99))
        self.assertEqual(policy["discount"]["median"], 0.9)
        self.assertEqual(record["by_source"]["xl16888"]["activity_samples"], ["限时优惠 1 万"])
        self.assertEqual(validate_price_fields(record), [])


    def test_16888_deal_rows_keep_guide_discount_and_confidence(self) -> None:
        rows = [
            {"source": "16888", "deal_price_wan": 12.5, "guide_price_wan": 13.38,
             "discount_wan": 0.88, "city": "保定", "config": "625 Max",
             "date": "2026-12", "collected_at": "2026-12-11T16:44:04+08:00"},
            {"source": "16888", "deal_price_wan": 13.0, "guide_price_wan": 13.38,
             "discount_wan": 0.38, "city": "洛阳", "config": "510 Max",
             "date": "2026-12", "collected_at": "2026-12-11T16:44:05+08:00"},
        ]
        record = normalize_editor_market_price(rows)
        source = record["by_source"]["16888"]
        self.assertEqual(source["n"], 2)
        self.assertEqual(source["offer"]["median"], 12.75)
        self.assertEqual(source["price_basis"], "editor_market")
        self.assertEqual(source["confidence"], "C")
        self.assertFalse(source["p0_eligible"])
        sample = source["samples"][0]
        self.assertEqual(sample["guide_price_wan"], 13.38)
        self.assertEqual(sample["discount_wan"], 0.88)
        self.assertEqual(sample["city"], "保定")
        self.assertNotIn("median", record)
        self.assertEqual(validate_price_fields(record), [])


class LandingPriceTest(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(__file__).resolve().parent.parent
        self.params = load_landing_params(str(root / "model_config/landing_price_params.json"))

    def test_derived_from_guide_has_three_bands_and_params(self) -> None:
        record = estimate_landing_from_guide(15.38, self.params)
        self.assertTrue(record["estimate"])
        self.assertEqual(record["estimate_basis"], "derived_from_guide_price")
        self.assertEqual(sorted(record["bands"]), ["high", "low", "mid"])
        low, mid, high = (record["bands"][key]["value_wan"]
                          for key in ("low", "mid", "high"))
        self.assertLess(low, mid)
        self.assertLess(mid, high)
        self.assertEqual(validate_landing_price(record), [])
        for band in record["bands"].values():
            for key in ("purchase_tax_wan", "insurance_wan", "license_fee_wan",
                        "assumptions"):
                self.assertIn(key, band)

    def test_source_rows_use_p25_median_p75(self) -> None:
        rows = [
            {"landing_price_wan": 12.0, "deal_price_wan": 11.0,
             "purchase_tax_wan": 0.5, "insurance_wan": 0.4, "license_fee_wan": 0.05},
            {"landing_price_wan": 13.0, "deal_price_wan": 12.0,
             "purchase_tax_wan": 0.6, "insurance_wan": 0.5, "license_fee_wan": 0.05},
            {"landing_price_wan": 14.0, "deal_price_wan": 13.0,
             "purchase_tax_wan": 0.7, "insurance_wan": 0.6, "license_fee_wan": 0.05},
        ]
        record = summarize_landing_from_rows(rows, self.params)
        self.assertEqual(record["estimate_basis"], "editor_formula")
        self.assertEqual(record["n"], 3)
        self.assertEqual(record["bands"]["low"]["value_wan"], 12.5)
        self.assertEqual(record["bands"]["mid"]["value_wan"], 13.0)
        self.assertEqual(record["bands"]["high"]["value_wan"], 13.5)
        self.assertIn("effective_tax_rate_median", record["observed_parameters"])
        self.assertEqual(validate_landing_price(record), [])


class PriceContractTest(unittest.TestCase):
    def test_parse_range(self) -> None:
        record = parse_price_range("11.99-15.89万")
        self.assertEqual((record["msrp_min"], record["msrp_max"]), (11.99, 15.89))
        single = parse_price_range("13.38万")
        self.assertEqual((single["msrp_min"], single["msrp_max"]), (13.38, 13.38))

    def test_msrp_keeps_range(self) -> None:
        record = normalize_msrp(["12.38万", "15.38万"], series_id="8757")
        self.assertEqual(record["price_kind"], "msrp_start")
        self.assertEqual(record["msrp_min"], 12.38)
        self.assertEqual(record["msrp_max"], 15.38)
        self.assertEqual(record["raw"], ["12.38万", "15.38万"])
        self.assertIn(MSRP_NOTE, record["note"])
        self.assertEqual(validate_price_fields(record), [])

    def test_cross_source_median_is_rejected(self) -> None:
        rows = [{"source": "dongchedi_koubei", "price_wan": 13.0,
                 "date": "2026-09", "city": "北京", "config": "A",
                 "collected_at": "2026-12-01T10:00:00+08:00"}]
        record = normalize_transaction_price(rows, column="dongchedi_owner_price")
        record["median"] = 13.0
        self.assertTrue(any("跨源分位数" in item for item in validate_price_fields(record)))

    def test_cross_column_leak_is_rejected(self) -> None:
        rows = [{"source": "dongchedi_koubei", "price_wan": 13.0,
                 "date": "2026-09", "city": "北京", "config": "A",
                 "collected_at": "2026-12-01T10:00:00+08:00"}]
        record = normalize_transaction_price(rows, column="dongchedi_owner_price")
        record["by_source"]["autohome_koubei"] = dict(record["by_source"]["dongchedi_koubei"])
        self.assertTrue(any("混入" in item for item in validate_price_fields(record)))

    def test_missing_source_metadata_is_rejected(self) -> None:
        rows = [{"source": "dongchedi_koubei", "price_wan": 13.0}]
        record = normalize_transaction_price(rows, column="dongchedi_owner_price")
        del record["by_source"]["dongchedi_koubei"]["city_n"]
        self.assertTrue(any("city_n" in item for item in validate_price_fields(record)))

    def test_msrp_mixing_terminal_fields_is_rejected(self) -> None:
        record = normalize_msrp(["12.38万"]) | {"median": 11.0}
        self.assertTrue(any("混入" in item for item in validate_price_fields(record)))

    def test_activity_text_stays_reference(self) -> None:
        rows = [{"source": "price_activity_ledger", "activity_text": "上市限时11.47万起",
                 "collected_at": "2026-12-10T10:00:00+08:00"}]
        record = normalize_editor_market_price(rows)
        self.assertEqual(record["by_source"]["price_activity_ledger"]["n"], 1)
        self.assertNotIn("median", record)
        self.assertEqual(validate_price_fields(record), [])


if __name__ == "__main__":
    unittest.main()
