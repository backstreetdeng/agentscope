"""recall_search 工具单测：扫描/过滤/时间窗/sha256/显式错误，全部 mock 不联网。"""
import asyncio
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from integrations import recall_center
from tools.capability_registry import build_tools


def _parse(result):
    return json.loads(result.content[0].text)


def _list_page_factory(items_by_page):
    def factory(page, page_size=15):
        return items_by_page.get(page, [])
    return factory


LIST_ITEMS = {
    1: [
        {"date": "2026-12-01", "title": "某品牌召回部分电动轿车", "url": "https://www.samrdprc.org.cn/zhxx/jdczh/jdczh/art/1.html"},
        {"date": "2026-11-28", "title": "东风KR系列货车召回", "url": "https://www.samrdprc.org.cn/zhxx/jdczh/jdczh/art/2.html"},
        {"date": "2026-11-20", "title": "某品牌召回部分SUV汽车", "url": "https://www.samrdprc.org.cn/zhxx/jdczh/jdczh/art/3.html"},
    ],
    2: [
        {"date": "2026-10-10", "title": "进口底盘召回", "url": "https://www.samrdprc.org.cn/zhxx/jdczh/jdczh/art/4.html"},
        {"date": "2026-10-01", "title": "某品牌召回部分MPV", "url": "https://www.samrdprc.org.cn/zhxx/jdczh/jdczh/art/5.html"},
    ],
}

DETAIL = {
    "url": "",
    "title": "",
    "recall_no": "E2026M0148V",
    "vehicle_count": 18274,
    "prod_date_range": "2023年5月5日至2024年10月16日",
    "content": "召回编号 E2026M0148V 共计18274辆 生产日期范围 2023年5月5日至2024年10月16日。风险：制动软管。",
}


class RecallSearchToolTest(unittest.TestCase):
    def setUp(self):
        (self.tool,) = build_tools("recall_site")
        self._orig = (recall_center.fetch_list, recall_center.fetch_detail, recall_center.is_passenger)

    def tearDown(self):
        recall_center.fetch_list, recall_center.fetch_detail, recall_center.is_passenger = self._orig

    def _mock(self, detail_map=None):
        recall_center.fetch_list = _list_page_factory(LIST_ITEMS)
        recall_center.fetch_detail = lambda url, title="": {**DETAIL, "url": url, "title": title or ""}
        recall_center.is_passenger = recall_center.is_passenger  # 用真实实现

    def test_scan_filters_commercial_and_window(self):
        self._mock()
        data = _parse(asyncio.run(self.tool.call(pages=2, max_details=0, with_detail=False)))
        self.assertEqual(data["status"], "ok")
        titles = [item["title"] for item in data["items"]]
        self.assertIn("某品牌召回部分电动轿车", titles)
        self.assertNotIn("东风KR系列货车召回", titles)  # 默认排除商用车
        self.assertNotIn("进口底盘召回", titles)
        self.assertEqual(data["counts"]["pages_scanned"], 2)
        receipt = data["receipt"]
        self.assertEqual(receipt["status"], "ok")
        self.assertEqual(receipt["tool"], "recall_search")
        self.assertEqual(receipt["tier"], "P1")
        self.assertEqual(receipt["as_of"], "2026-12-01")

    def test_date_window_stops_early(self):
        self._mock()
        data = _parse(asyncio.run(self.tool.call(date_from="2026-11-01", date_to="2026-12-05",
                                                 pages=5, max_details=0, with_detail=False)))
        titles = [item["title"] for item in data["items"]]
        self.assertNotIn("某品牌召回部分MPV", titles)  # 2026-10-01 早于窗口，且扫描提前停止
        self.assertLessEqual(data["counts"]["pages_scanned"], 2)

    def test_detail_enrichment_and_sha256(self):
        self._mock()
        data = _parse(asyncio.run(self.tool.call(keyword="电动", pages=1, max_details=5)))
        self.assertEqual(data["counts"]["matched"], 1)
        item = data["items"][0]
        self.assertEqual(item["recall_no"], "E2026M0148V")
        self.assertEqual(item["vehicle_count"], 18274)
        self.assertTrue(item["sha256"])
        self.assertIn("制动软管", item["content"])
        self.assertEqual(data["receipt"]["row_count"], 1)

    def test_invalid_date_explicit_error(self):
        self._mock()
        data = _parse(asyncio.run(self.tool.call(date_from="2026/01/01")))
        self.assertEqual(data["status"], "unsupported")
        self.assertEqual(data["receipt"]["error_type"], "invalid_input")
        self.assertFalse(data.get("success", True))

    def test_network_error_mapped(self):
        recall_center.fetch_list = lambda page, page_size=15: (_ for _ in ()).throw(
            recall_center.RecallCenterError("timeout", "请求超时"))
        data = _parse(asyncio.run(self.tool.call(pages=1, with_detail=False)))
        self.assertEqual(data["status"], "error")
        self.assertEqual(data["receipt"]["error_type"], "timeout")

    def test_empty_result_is_empty_not_error(self):
        recall_center.fetch_list = _list_page_factory({1: []})
        data = _parse(asyncio.run(self.tool.call(pages=1, with_detail=False)))
        self.assertEqual(data["status"], "empty")
        self.assertEqual(data["receipt"]["status"], "empty")
        self.assertEqual(data["receipt"]["row_count"], 0)
        self.assertEqual(data["receipt"]["error_type"], "")


if __name__ == "__main__":
    unittest.main()
