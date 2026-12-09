"""竞品池库内解析与打分回归测试。

重点锁死反例：
- 「零跑 D19 增程 400 尊享版」必须分段命中 car_id=77357，不得退回整串匹配；
- 已停产的深蓝 S7 不得按字面替换成深蓝 S07 入池；
- 深蓝 S07 必须被车身级别与价格带两道硬筛同时挡掉，深蓝 S09 必须入池；
- 无同级候选时如实写「库内无同级候选」，不硬凑。
"""
from __future__ import annotations

import unittest

from utils.benchmark_pool import (
    build_profiles_from_rows,
    build_recommendation,
    price_intent,
    resolve_target,
    split_model_segments,
)

QUESTION = (
    '新能源市场20万级别的增程汽车 零跑 D19 增程 400 尊享版 的竞品分析，'
    '请找到三款跟它最相近的竞品分析'
)


def _row(model_name, car_id, type_name, level, seats, energy, price,
         length, width, height, wheelbase, launch):
    return {
        'model_name': model_name,
        'car_id': car_id,
        'type_name': type_name,
        'level': level,
        'seats': f'●{seats}',
        'energy': energy,
        'price': f'{price}万\n计算器',
        'length': str(length),
        'width': str(width),
        'height': str(height),
        'wheelbase': str(wheelbase),
        'launch': launch,
        'create_time': '2026-10-01',
    }


def _profiles():
    rows = [
        # 目标车：年款夹在车系与配置之间，整串压空格后不是连续子串。
        _row('零跑D19', '77357', '零跑D19 2026款 增程400尊享版 六座',
             '大型SUV', 6, '增程式', 21.98, 5252, 1995, 1800, 3110, '2026-04-16'),
        _row('零跑D19', '74726', '零跑D19 2026款 增程500智尊版 六座',
             '大型SUV', 6, '增程式', 23.98, 5252, 1995, 1780, 3110, '2026-04-16'),
        _row('零跑D19', '77361', '零跑D19 2026款 纯电620智尊版 六座',
             '大型SUV', 6, '纯电动', 23.98, 5252, 1995, 1780, 3110, '2026-04-16'),
        # 同级候选：大型 6 座增程。
        _row('风云T11', '75222', '风云T11 2026款 220后驱双IMAX影院版',
             '大型SUV', 6, '增程式', 20.99, 5205, 1998, 1800, 3120, '2025-10-30'),
        _row('深蓝S09', '76918', '深蓝S09 2026款 后驱Ultra 超长续航版',
             '大型SUV', 6, '增程式', 25.99, 5205, 1996, 1800, 3105, '2026-03-24'),
        _row('小鹏GX', '77910', '小鹏GX 2026款 增程 1585四驱Max',
             '大型SUV', 6, '增程式', 28.98, 5265, 1999, 1800, 3115, '2026-05-20'),
        # 反例：中型 5 座、15 万级，必须被车身级别与价格带同时挡掉。
        _row('深蓝S07', '77143', '深蓝S07 2026款 230Max+ 华为乾崑激光版',
             '中型SUV', 5, '增程式', 15.99, 4750, 1930, 1625, 2900, '2026-06-13'),
    ]
    return build_profiles_from_rows(rows)


class TargetSegmentationTests(unittest.TestCase):
    def test_segments_split_series_year_powertrain_config(self):
        segments = split_model_segments('零跑 D19 增程 400 尊享版')
        self.assertEqual(segments['series'], '零跑D19')
        self.assertEqual(segments['powertrain'], '增程')
        self.assertIn('400', segments['config'])
        self.assertIn('尊享', segments['config'])

    def test_full_trim_string_locks_car_id_77357(self):
        resolved = resolve_target('零跑 D19 增程 400 尊享版', _profiles())
        self.assertTrue(resolved['locked'])
        self.assertEqual(resolved['car_id'], '77357')
        self.assertEqual(resolved['type_name'], '零跑D19 2026款 增程400尊享版 六座')
        self.assertIn('动力', resolved['match']['matched'])

    def test_full_type_name_also_locks_77357(self):
        resolved = resolve_target('零跑D19 2026款 增程400尊享版 六座', _profiles())
        self.assertTrue(resolved['locked'])
        self.assertEqual(resolved['car_id'], '77357')

    def test_discontinued_s7_is_not_aliased_to_s07(self):
        resolved = resolve_target('深蓝 S7', _profiles())
        self.assertFalse(resolved['locked'])


class CompetitorRecommendationTests(unittest.TestCase):
    def _rec(self):
        return build_recommendation(
            QUESTION, '零跑 D19 增程 400 尊享版',
            ['理想 L6', '问界 M7', '深蓝 S7'], _profiles(),
            sales_loader=lambda rows: {},
        )

    def test_price_intent_level_band(self):
        intent = price_intent('新能源市场20万级别的增程汽车')
        self.assertEqual(intent['kind'], 'level')
        self.assertEqual(intent['low'], 18.0)
        self.assertEqual(intent['high'], 30.0)
        self.assertEqual(price_intent('20万内')['high'], 20.0)
        self.assertEqual(price_intent('18-25万')['low'], 18.0)

    def test_selected_same_class_six_seat_erev(self):
        rec = self._rec()
        self.assertEqual(rec['status'], 'ok')
        names = [item['name'] for item in rec['selected']]
        self.assertIn('风云T11', names)
        self.assertIn('深蓝S09', names)
        self.assertIn('小鹏GX', names)
        self.assertNotIn('深蓝S07', names)
        for item in rec['selected']:
            self.assertGreater(item['score'], 0)
            self.assertTrue(item['reasons'])
            self.assertTrue(item['sources'])

    def test_s07_rejected_by_both_level_and_price(self):
        rec = self._rec()
        s07 = next(item for item in rec['evaluated'] if item['name'] == '深蓝S07')
        self.assertFalse(s07['included'])
        self.assertFalse(s07['filter_results']['body_level']['passed'])
        self.assertFalse(s07['filter_results']['price_band']['passed'])
        self.assertIn('中型SUV', s07['filter_results']['body_level']['reason'])
        self.assertIn('不重叠', s07['filter_results']['price_band']['reason'])

    def test_s09_included(self):
        rec = self._rec()
        s09 = next(item for item in rec['evaluated'] if item['name'] == '深蓝S09')
        self.assertTrue(s09['included'])
        self.assertTrue(all(item['passed'] for item in s09['filter_results'].values()))

    def test_s7_entry_reports_no_same_name_and_nearest(self):
        rec = self._rec()
        s7 = next(item for item in rec['evaluated'] if item['name'] == '深蓝 S7')
        self.assertFalse(s7['included'])
        self.assertFalse(s7['filter_results']['exists']['passed'])
        self.assertEqual(s7['nearest_series'], '深蓝S07')
        self.assertIn('未按字面替换', s7['reasons_note'])

    def test_no_same_level_does_not_hard_fill(self):
        profiles = build_profiles_from_rows([
            _row('零跑D19', '77357', '零跑D19 2026款 增程400尊享版 六座',
                 '大型SUV', 6, '增程式', 21.98, 5252, 1995, 1800, 3110, '2026-04-16'),
            _row('深蓝S07', '77143', '深蓝S07 2026款 230Max+ 华为乾崑激光版',
                 '中型SUV', 5, '增程式', 15.99, 4750, 1930, 1625, 2900, '2026-06-13'),
        ])
        rec = build_recommendation(
            QUESTION, '零跑 D19 增程 400 尊享版', ['深蓝 S7'], profiles,
            sales_loader=lambda rows: {},
        )
        self.assertEqual(rec['status'], 'no_peer')
        self.assertEqual(rec['message'], '库内无同级候选')
        self.assertEqual(rec['selected'], [])


if __name__ == '__main__':
    unittest.main()
