"""②b：MIIT 座舱/底盘多槽位映射与同款型 car_id 仲裁。"""
from __future__ import annotations

import unittest

from utils.benchmark_chapter_enrich import (
    _miit_detail_slots,
    _pick_car_id,
)


class MiitSlotMappingTests(unittest.TestCase):
    def test_cockpit_chip_only_uses_vehicle_chip_not_adas_chip(self):
        values = {
            "车机智能芯片": "●高通骁龙8295P",
            "辅助驾驶芯片": "●高通骁龙8650P",
            "中控屏幕尺寸": "●15.6英寸",
            "芯片总算力": "●200 TOPS",
        }
        result, sources, partials = _miit_detail_slots(values)
        self.assertEqual(result["座舱芯片"], "高通骁龙8295P")
        self.assertEqual(result["车机智能芯片"], "高通骁龙8295P")
        self.assertEqual(result["辅助驾驶芯片"], "高通骁龙8650P")
        self.assertNotEqual(result["座舱芯片"], result["辅助驾驶芯片"])
        self.assertEqual(result["中控屏幕尺寸"], "15.6")
        self.assertEqual(result["芯片总算力"], "200")
        self.assertEqual(sources["座舱芯片"], "车机智能芯片")
        self.assertEqual(partials, {})

    def test_adas_chip_absent_does_not_fill_cockpit_chip(self):
        result, _sources, _partials = _miit_detail_slots(
            {"辅助驾驶芯片": "●高通骁龙8650P"}
        )
        self.assertNotIn("座舱芯片", result)
        self.assertNotIn("车机智能芯片", result)
        self.assertEqual(result["辅助驾驶芯片"], "高通骁龙8650P")

    def test_partial_suspension_is_marked(self):
        result, _sources, partials = _miit_detail_slots(
            {"前悬架类型": "●麦弗逊式独立悬架"}
        )
        self.assertEqual(result["悬架形式"], "前 麦弗逊式独立悬架")
        self.assertNotIn("后悬架", result)
        self.assertEqual(partials["悬架形式"], "后悬架")

    def test_full_suspension_combines_front_and_rear(self):
        result, sources, partials = _miit_detail_slots({
            "前悬架类型": "●双叉臂式独立悬架",
            "后悬架类型": "●五连杆式独立悬架",
        })
        self.assertEqual(result["悬架形式"], "前 双叉臂式独立悬架 / 后 五连杆式独立悬架")
        self.assertEqual(sources["悬架形式"], "前悬架类型+后悬架类型")
        self.assertEqual(partials, {})


class CarIdArbitrationTests(unittest.TestCase):
    def _rows(self):
        return [
            {"car_id": "78692", "type_name": "Ray7 2027款 702 后驱激光宁德版",
             "create_time": "2026-12-06"},
            {"car_id": "79413", "type_name": "Ray7 2027款 702 后驱激光宁德版",
             "create_time": "2026-12-06"},
            {"car_id": "79509", "type_name": "Ray7 2027款 530 后驱驾趣版",
             "create_time": "2026-12-06"},
        ]

    def test_same_trim_duplicate_picks_max_car_id_and_records_candidates(self):
        picked = _pick_car_id(self._rows(), "Ray7 2027款 702 后驱激光宁德版")
        self.assertEqual(picked["car_id"], "79413")
        self.assertEqual(picked["duplicate_car_ids"], ["79413", "78692"])

    def test_other_trim_is_not_mixed(self):
        picked = _pick_car_id(self._rows(), "Ray7 2027款 530 后驱驾趣版")
        self.assertEqual(picked["car_id"], "79509")
        self.assertNotIn("duplicate_car_ids", picked)

    def test_no_trim_falls_back_to_latest_then_max_car_id(self):
        picked = _pick_car_id(self._rows(), "")
        self.assertEqual(picked["car_id"], "79509")


if __name__ == "__main__":
    unittest.main()
