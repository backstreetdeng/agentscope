import unittest

from utils.vehicle_model_mapping import map_name, map_names, normalize_name, parse_price


ROWS = [
    {"series_id": "8757", "series_name": "Ray7", "brand_name": "埃安",
     "min_price": "14.89万", "vehicle_class": "", "status": 0,
     "updated_at": "2026-12-01", "launch_date": "2026-11-01"},
    {"series_id": "8658", "series_name": "银河TT", "brand_name": "吉利银河",
     "min_price": "18.80万", "vehicle_class": "中大型SUV", "status": 0,
     "updated_at": "2026-12-02", "launch_date": "2026-10-01"},
    {"series_id": "8140", "series_name": "长安启源A06", "brand_name": "",
     "min_price": "12.99万", "vehicle_class": "中型车", "status": 0,
     "updated_at": "2026-12-03", "launch_date": "2026-09-01"},
    {"series_id": "7000", "series_name": "同名车", "brand_name": "旧品牌",
     "min_price": "10万", "vehicle_class": "紧凑型SUV", "status": 0,
     "updated_at": "2026-01-01", "launch_date": "2025-01-01"},
    {"series_id": "7001", "series_name": "同名车", "brand_name": "新品牌",
     "min_price": "11万", "vehicle_class": "紧凑型SUV", "status": 0,
     "updated_at": "2026-12-01", "launch_date": "2026-11-01"},
]


class VehicleModelMappingTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_name(" 银河-TT "), "银河tt")

    def test_exact_match_and_price(self):
        result = map_name("Ray7", ROWS)
        self.assertTrue(result["matched"])
        self.assertEqual(result["series_id"], "8757")
        self.assertEqual(result["price"]["wan"], 14.89)
        self.assertEqual(result["price"]["yuan"], 148900.0)
        self.assertEqual(result["vehicle_class"], "unknown")

    def test_alias_match(self):
        result = map_name("银河TT", ROWS)
        self.assertEqual(result["how"], "series")
        self.assertEqual(result["series_id"], "8658")

    def test_conflict_picks_latest(self):
        result = map_name("同名车", ROWS)
        self.assertEqual(result["series_id"], "7001")
        self.assertEqual(len(result["conflicts"]), 1)
        self.assertEqual(result["conflicts"][0]["series_id"], "7000")

    def test_unmatched_reason(self):
        result = map_name("不存在的车", ROWS)
        self.assertFalse(result["matched"])
        self.assertIn("未命中", result["reason"])

    def test_map_names_hit_rate(self):
        summary = map_names(["Ray7", "银河TT", "长安启源A06", "不存在的车"], ROWS)
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["matched"], 3)
        self.assertEqual(summary["hit_rate"], 0.75)
        self.assertEqual(len(summary["unmatched"]), 1)


if __name__ == "__main__":
    unittest.main()
