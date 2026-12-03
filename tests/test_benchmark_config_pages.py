"""配置表接口解析与有效级规则单测。"""
import unittest

from utils.benchmark_config_pages import (
    CONFIG_PAGE_PATTERN, SERIES_ALL_JSON_PATTERN, autohome_api_url,
    config_page_facts, config_page_gaps, parse_autohome_api,
    parse_dongchedi_series_all, series_all_json_url,
)
from utils.benchmark_evidence_pack import EvidencePack, question_coverage
from utils.benchmark_research_dag import _TIER_PAD_QUERIES


def _payload(power_titleid=None, energy='57.545', soc='10-97'):
    items = [
        {'titleid': 9, 'itemid': 79, 'itemname': '电池快充时间(小时)'},
        {'titleid': 10, 'itemid': 80, 'itemname': '电池快充电量范围(%)'},
        {'titleid': 51, 'itemid': 76, 'itemname': '电池能量(kWh)'},
        {'titleid': 11, 'itemid': 50, 'itemname': '最大功率(kW)'},
    ]
    if power_titleid:
        items.append({'titleid': power_titleid, 'itemid': 124, 'itemname': '快充功率(kW)'})
    specs = []
    for sid, name in ((75165, '2026款 540KM 领先型'), (77914, '2026款 540KM 超越型')):
        pl = [
            {'titleid': 9, 'itemname': '0.15'},
            {'titleid': 10, 'itemname': soc},
            {'titleid': 51, 'itemname': energy},
            {'titleid': 11, 'itemname': '200'},
        ]
        if power_titleid:
            pl.append({'titleid': power_titleid, 'itemname': '80'})
        specs.append({'specid': sid, 'specname': name, 'paramconflist': pl})
    return {'result': {
        'bread': {'brandname': '比亚迪', 'seriesname': '元PLUS', 'seriesid': 6298, 'specid': 75165},
        'titlelist': [{'items': items}], 'datalist': specs,
    }}


class ConfigPageTests(unittest.TestCase):
    def test_api_url_and_pattern(self):
        url = autohome_api_url(75165)
        self.assertIn('mode=1&site=2&specid=75165', url)
        self.assertTrue(CONFIG_PAGE_PATTERN.search(url))

    def test_dongchedi_params_not_in_config_chain(self):
        # 懂车帝参数矩阵匿名跳登录，已从参数取数链摘除。
        self.assertFalse(CONFIG_PAGE_PATTERN.search(
            'https://www.dongchedi.com/auto/params-carIds-75165'))
        self.assertFalse(CONFIG_PAGE_PATTERN.search(
            'https://www.dongchedi.com/auto/series/6298/param'))
        auxiliary = series_all_json_url(4342)
        self.assertTrue(SERIES_ALL_JSON_PATTERN.search(auxiliary))
        parsed = parse_dongchedi_series_all({'data': {'tab_list': [{'car_id': 72989,
                                                                   'car_name': '理想L7 2025款 Pro',
                                                                   'guide_price': '30.18万'}]}})
        self.assertFalse(parsed['contains_param_matrix'])
        self.assertEqual(parsed['parameters'], {})
        self.assertEqual(parsed['trims'][0]['car_id'], '72989')

    def test_tier_pad_queries_drop_dongchedi(self):
        self.assertFalse(any('懂车帝' in query for query in _TIER_PAD_QUERIES))

    def test_api_maps_by_titleid_not_position(self):
        # 快充功率放在非固定 titleid=999，仍应按 titlelist 映射取到，证明不是按位置。
        parsed = parse_autohome_api(_payload(power_titleid=999), '比亚迪元PLUS 2026款', 75165)
        self.assertEqual(parsed['fields']['charge_power']['value'], '80')
        self.assertEqual(parsed['fields']['battery_energy']['value'], '57.545')
        self.assertNotIn('charge_minutes', parsed['fields'])
        self.assertEqual(parsed['fields']['soc_range']['value'], '10-97')

    def test_missing_charge_power_is_source_not_declared(self):
        parsed = parse_autohome_api(_payload(), '比亚迪元PLUS 2026款', 75165)
        self.assertNotIn('charge_power', parsed['fields'])
        gaps = {g['slot']: g for g in config_page_gaps(parsed)}
        self.assertEqual(gaps['charge_power']['kind'], 'source_not_declared')
        self.assertEqual(gaps['charge_800v']['kind'], 'source_not_declared')

    def test_config_facts_grade_battery_effective_time_auxiliary(self):
        url = autohome_api_url(75165)
        parsed = parse_autohome_api(_payload(), '比亚迪元PLUS 2026款', 75165)
        facts = config_page_facts(parsed, '比亚迪元PLUS 2026款', url)
        pack = EvidencePack(board='动力与续航', research_object='比亚迪元PLUS 2026款',
                            questions=[{'question': '快充', 'metrics': ['快充', '充电']}])
        for fact in facts:
            pack.add_fact(dict(fact), year='', scope_text=fact['claim'])
        graded = {f['metric']: f for f in pack.facts}
        self.assertEqual(graded['电池能量']['relevance'], '有效证据')
        time_metric = next(k for k in graded if k.startswith('快充时间'))
        self.assertEqual(graded[time_metric]['relevance'], '辅助证据')
        self.assertIn('30-80%', graded[time_metric]['condition'])
        self.assertEqual(question_coverage(pack.facts, ['快充', '充电'])['status'], 'uncovered')


if __name__ == '__main__':
    unittest.main()
