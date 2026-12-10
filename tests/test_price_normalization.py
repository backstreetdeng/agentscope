from __future__ import annotations

import unittest
from datetime import date

from utils.price_normalization import (
    MSRP_NOTE,
    normalize_activity,
    normalize_dealer_offers,
    normalize_msrp,
    normalize_owner_transactions,
    parse_price_range,
    validate_price_fields,
)


class PriceNormalizationTest(unittest.TestCase):
    def test_range_is_not_compressed(self) -> None:
        record = normalize_msrp(["12.38万", "15.38万"], series_id="8757")
        self.assertEqual(record["price_kind"], "msrp_start")
        self.assertEqual(record["msrp_min"], 12.38)
        self.assertEqual(record["msrp_max"], 15.38)
        self.assertEqual(record["raw"], ["12.38万", "15.38万"])
        self.assertIn(MSRP_NOTE, record["note"])
        self.assertNotEqual(record["msrp_min"], record["msrp_max"])

    def test_parse_range(self) -> None:
        record = parse_price_range("11.99-15.89万")
        self.assertEqual((record["msrp_min"], record["msrp_max"]), (11.99, 15.89))
        single = parse_price_range("13.38万")
        self.assertEqual((single["msrp_min"], single["msrp_max"]), (13.38, 13.38))

    def test_activity_c_never_p0(self) -> None:
        record = normalize_activity(
            "优惠价11.69万；到店礼", as_of="2026-12-06", confidence="C",
            today=date(2026, 12, 10))
        self.assertEqual(record["source_tier"], "P2")
        self.assertFalse(record["p0_eligible"])
        self.assertEqual(record["activity_price_wan"], 11.69)
        self.assertEqual(validate_price_fields(record), [])

    def test_activity_stale(self) -> None:
        old = normalize_activity("优惠1万元", as_of="2026-11-01", today=date(2026, 12, 10))
        self.assertTrue(old["stale"])
        warned = normalize_activity(
            "优惠价10.99万", as_of="2026-12-08", date_warn="Y", today=date(2026, 12, 10))
        self.assertTrue(warned["stale"])
        fresh = normalize_activity(
            "优惠价10.99万", as_of="2026-12-08", today=date(2026, 12, 10))
        self.assertFalse(fresh["stale"])

    def test_owner_transaction_quantiles(self) -> None:
        rows = [
            {"value": "10.00万", "date": "2026-01-01", "source": "autohome"},
            {"value": "12.00万", "date": "2026-02-01", "source": "autohome"},
            {"value": "14.00万", "date": "2026-03-01", "source": "dongchedi"},
            {"value": "16.00万", "date": "2026-04-01", "source": "dongchedi"},
        ]
        record = normalize_owner_transactions(rows)
        self.assertEqual(record["n"], 4)
        self.assertEqual(record["median"], 13.0)
        self.assertEqual(record["p25"], 11.5)
        self.assertEqual(record["p75"], 14.5)
        self.assertEqual(record["date_min"], "2026-01-01")
        self.assertEqual(record["date_max"], "2026-04-01")
        self.assertNotIn("value", record)
        self.assertEqual(validate_price_fields(record), [])

    def test_price_fields_do_not_mix(self) -> None:
        mixed = normalize_msrp(["12.38万"]) | {"activity_price_wan": 11.69}
        self.assertTrue(any("混入" in item for item in validate_price_fields(mixed)))
        activity = normalize_activity("优惠价11.69万", as_of="2026-12-06")
        activity["source_tier"] = "P0"
        self.assertTrue(any("不得进 P0" in item for item in validate_price_fields(activity)))

    def test_dealer_offer_range(self) -> None:
        record = normalize_dealer_offers([
            {"offer_price_wan": 10.99, "date": "2026-12-01", "source": "website"},
            {"offer_price_wan": 12.99, "date": "2026-12-02", "source": "wechat"},
        ])
        self.assertEqual(record["n"], 2)
        self.assertEqual((record["min"], record["max"]), (10.99, 12.99))
        self.assertEqual(validate_price_fields(record), [])


if __name__ == "__main__":
    unittest.main()
