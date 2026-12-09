"""wechat_articles 工具单测：空结果/auth 失败/正文缺失/过滤/sha256，全部 mock 不联网。"""
import asyncio
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from integrations import wechat_mp
from tools.capability_registry import build_tools

ARTICLES = [
    {"title": "零跑B10 上市解读", "mp_name": "汽车 industry", "url": "https://mp.weixin.qq.com/s/a", "pub_time": "2026-12-05 09:00:00"},
    {"title": "12 月政策汇总", "mp_name": "车市观察", "url": "https://mp.weixin.qq.com/s/b", "pub_time": "2026-12-01 18:00:00"},
    {"title": "旧文一篇", "mp_name": "车市观察", "url": "https://mp.weixin.qq.com/s/c", "pub_time": "2026-06-01 10:00:00"},
]


def _parse(result):
    return json.loads(result.content[0].text)


class WechatArticlesToolTest(unittest.TestCase):
    def setUp(self):
        (self.tool,) = build_tools("wechat_mp")
        self.inner = self.tool._inner  # RegisteredTool 包装，工具实现在 _inner
        self._orig = (wechat_mp.articles, wechat_mp.article_content, wechat_mp.probe_we_rss)
        self._orig_get = self.inner._http_get
        self._orig_key = None
        self._orig_secret = None
        import os

        self._orig_key = os.environ.pop("WECHAT_MP_RSS_KEY", None)
        self._orig_secret = os.environ.pop("WECHAT_MP_RSS_SECRET", None)
        # 默认断网且无凭据：单测不联网（.env fallback 被 _rss_key mock 掉）
        self.inner._rss_key = lambda: ""
        self.inner._rss_secret = lambda: ""
        self.inner._http_get = lambda url, timeout=20, headers=None: (200, "")
        self.inner._http_json = lambda url, timeout=25: (0, {})

    def tearDown(self):
        wechat_mp.articles, wechat_mp.article_content, wechat_mp.probe_we_rss = self._orig
        self.inner._http_get = self._orig_get
        import os

        if self._orig_key is not None:
            os.environ["WECHAT_MP_RSS_KEY"] = self._orig_key
        if self._orig_secret is not None:
            os.environ["WECHAT_MP_RSS_SECRET"] = self._orig_secret

    def _mock_ok(self):
        wechat_mp.articles = lambda limit=50: list(ARTICLES)
        wechat_mp.article_content = lambda url: (_ for _ in ()).throw(
            wechat_mp.WechatMpError("blocked", "公众号页面未返回正文（无 js_content 容器）", url=url))
        wechat_mp.probe_we_rss = lambda: {"url": "http://x:8002/api/v1/wx/mps", "http_status": 401,
                                          "auth_required": True}

    def test_empty_result(self):
        wechat_mp.articles = lambda limit=50: []
        wechat_mp.article_content = lambda url: {"text": "x"}
        wechat_mp.probe_we_rss = lambda: {"auth_required": True, "http_status": 401}
        data = _parse(asyncio.run(self.tool.call(keyword="不存在", with_body=False)))
        self.assertEqual(data["status"], "empty")
        self.assertEqual(data["receipt"]["status"], "empty")
        self.assertEqual(data["receipt"]["row_count"], 0)
        self.assertEqual(data["receipt"]["error_type"], "")

    def test_auth_failure_explicit(self):
        def _auth(url, params=None):
            raise wechat_mp.WechatMpError("auth", "HTTP 401: unauthorized", http_status=401, url=url)

        orig_open = wechat_mp._get_json
        wechat_mp._get_json = _auth
        try:
            data = _parse(asyncio.run(self.tool.call(with_body=False)))
        finally:
            wechat_mp._get_json = orig_open
        self.assertEqual(data["status"], "error")
        self.assertEqual(data["receipt"]["error_type"], "auth")
        self.assertIn("401", data["error"]["message"])

    def test_body_unavailable_shell_page(self):
        self._mock_ok()
        data = _parse(asyncio.run(self.tool.call(keyword="零跑", limit=10, max_bodies=3)))
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["counts"]["matched"], 1)
        item = data["items"][0]
        self.assertEqual(item["mp_name"], "汽车 industry")
        self.assertEqual(item["body"], "")
        self.assertIn("direct_fetch_blocked", item["body_unavailable"])
        self.assertTrue(item["sha256"])
        self.assertFalse(data["we_rss"]["usable"])  # 未配置 key，8002 跳过
        self.assertIn("最近 200 篇", data["limitation"])

    def test_keyword_date_filter_and_sha256(self):
        self._mock_ok()
        data = _parse(asyncio.run(self.tool.call(keyword="车市观察", date_from="2026-11-01",
                                                 date_to="2026-12-06", with_body=False)))
        self.assertEqual(data["counts"]["matched"], 1)  # 旧文 2026-06-01 被时间窗过滤
        self.assertEqual(data["items"][0]["title"], "12 月政策汇总")
        self.assertEqual(data["receipt"]["as_of"], "2026-12-01")

    def test_direct_body_success(self):
        wechat_mp.articles = lambda limit=50: list(ARTICLES)
        wechat_mp.article_content = lambda url: {"text": "正文内容 " * 200, "chars": 1000}
        wechat_mp.probe_we_rss = lambda: {"auth_required": True, "http_status": 401}
        data = _parse(asyncio.run(self.tool.call(limit=5, max_bodies=2)))
        item = data["items"][0]
        self.assertEqual(item["body_source"], "direct")
        self.assertTrue(item["body"].endswith("…"))
        self.assertEqual(item["body_unavailable"], "")

    # ---- 8002 WeRSS 正文路径（2026-12-07 探明 /rss/{feed_id}?ak=）----

    ROOT_FEED = (
        '<rss><item><title>汽车 industry</title><link>rss/MP_WXS_0001</link></item>'
        '<item><title>车市观察</title><link>rss/MP_WXS_0002</link></item></rss>'
    )

    @staticmethod
    def _feed_response(article_title, article_url, body_text):
        import html as _html

        ce = _html.escape(f"<p>{body_text}</p>")
        return (
            '<rss><item>'
            f'<title>{article_title}</title><link>{article_url}</link>'
            f'<pubDate>Tue, 01 Dec 2026 17:11:43 +0800</pubDate>'
            f'<content:encoded>{ce}</content:encoded>'
            '</item></rss>'
        )

    def test_werss_body_success(self):
        """feed 最新一篇与目标 URL 匹配 → body_source=we_rss。"""
        self._mock_ok()
        url = ARTICLES[0]["url"]
        self.inner._http_get = lambda url_, timeout=20: (
            (200, self.ROOT_FEED) if url_.endswith("/rss")
            else (200, self._feed_response("零跑B10 上市解读", url, "<p>第一段正文。</p><p>第二段正文。</p>"))
        )
        data = _parse(asyncio.run(self.tool.call(keyword="零跑", limit=5, max_bodies=3)))
        self.assertEqual(data["we_rss"]["usable"], True)
        self.assertEqual(data["we_rss"]["feeds_count"], 2)
        item = data["items"][0]
        self.assertEqual(item["body_source"], "we_rss_feed")
        self.assertIn("第一段正文", item["body"])
        self.assertEqual(item["body_unavailable"], "")
        self.assertEqual(data["counts"]["bodies_fetched"], 1)

    def test_werss_api_body_success(self):
        """AK-SK 可用：管理 API 按公众号检索历史全文 → body_source=we_rss。"""
        self._mock_ok()
        self.inner._rss_key = lambda: "test-key-123"
        self.inner._rss_secret = lambda: "test-secret-456"
        mps_json = {"data": {"list": [{"id": "MP_WXS_1", "name": "汽车 industry"}]}}
        list_json = {"data": {"list": [
            {"id": "art-1", "url": ARTICLES[0]["url"], "title": "零跑B10 上市解读",
             "mp_id": "MP_WXS_1"}]}}
        detail_json = {"data": {"article": {"title": "零跑B10 上市解读",
                                            "content": "<p>第一段历史正文。</p><p>第二段。</p>",
                                            "content_html": "<p>x</p>"}}}

        def fake_json(url, timeout=25):
            if "/api/v1/wx/mps" in url:
                return 200, mps_json
            if "/api/v1/wx/articles?mp_id=" in url:
                return 200, list_json
            if "/api/v1/wx/articles/art-1" in url:
                return 200, detail_json
            return 404, {}

        self.inner._http_json = fake_json
        data = _parse(asyncio.run(self.tool.call(keyword="零跑", limit=5, max_bodies=3)))
        self.assertEqual(data["we_rss"]["api_usable"], True)
        item = data["items"][0]
        self.assertEqual(item["body_source"], "we_rss")
        self.assertIn("历史正文", item["body"])
        self.assertEqual(item["body_unavailable"], "")

    def test_werss_api_not_in_recent(self):
        """AK-SK 可用但目标文章不在近期 400 篇内 → werss_not_in_recent_400。"""
        self._mock_ok()
        self.inner._rss_key = lambda: "test-key-123"
        self.inner._rss_secret = lambda: "test-secret-456"
        mps_json = {"data": {"list": [{"id": "MP_WXS_1", "name": "汽车 industry"}]}}
        empty_json = {"data": {"list": []}}

        def fake_json(url, timeout=25):
            if "/api/v1/wx/mps" in url:
                return 200, mps_json
            return 200, empty_json

        self.inner._http_json = fake_json
        data = _parse(asyncio.run(self.tool.call(keyword="零跑", limit=5, max_bodies=3)))
        self.assertIn("werss_not_in_recent_400", data["items"][0]["body_unavailable"])

    # ---- max_pages 可配置回溯深度（2026-12-07）----

    def _max_pages_harness(self, offsets_seen):
        """通用夹具：记录 mp_id 分页请求的 offset；每页返回 100 条非目标行（模拟扫满）。"""
        self._mock_ok()
        self.inner._rss_key = lambda: "test-key-123"
        self.inner._rss_secret = lambda: "test-secret-456"
        mps_json = {"data": {"list": [{"id": "MP_WXS_1", "name": "汽车 industry"}]}}
        page_json = {"data": {"list": [
            {"id": f"x{i}", "url": f"https://mp.weixin.qq.com/s/fake{i}"} for i in range(100)]}}

        def fake_json(url, timeout=25):
            if "/api/v1/wx/mps" in url:
                return 200, mps_json
            import re as _re

            m = _re.search(r"mp_id=MP_WXS_1&offset=(\d+)", url)
            if m:
                offsets_seen.append(int(m.group(1)))
                return 200, page_json
            return 200, page_json

        self.inner._http_json = fake_json

    def test_max_pages_default_scans_four(self):
        """默认 max_pages=4：只扫 offset 0/100/200/300，行为与旧版一致。"""
        offsets = []
        self._max_pages_harness(offsets)
        data = _parse(asyncio.run(self.tool.call(keyword="零跑", limit=5, max_bodies=1)))
        self.assertEqual(offsets, [0, 100, 200, 300])
        self.assertIn("werss_not_in_recent_400", data["items"][0]["body_unavailable"])
        self.assertIn("scanned 4 pages / 400 articles", data["items"][0]["body_unavailable"])

    def test_max_pages_upper_bound_allowed(self):
        """max_pages=20 在安全上限内，允许并扫满 20 页。"""
        offsets = []
        self._max_pages_harness(offsets)
        data = _parse(asyncio.run(self.tool.call(keyword="零跑", limit=5, max_bodies=1, max_pages=20)))
        self.assertEqual(offsets, [p * 100 for p in range(20)])
        self.assertIn("scanned 20 pages", data["items"][0]["body_unavailable"])

    def test_max_pages_over_limit_invalid(self):
        """max_pages=21 超安全上限 → invalid_input 显式报错，不发起扫描。"""
        offsets = []
        self._max_pages_harness(offsets)
        data = _parse(asyncio.run(self.tool.call(keyword="零跑", limit=5, max_bodies=1, max_pages=21)))
        self.assertEqual(data["status"], "unsupported")
        self.assertEqual(data["receipt"]["error_type"], "invalid_input")
        self.assertIn("1-20", data["error"]["message"])
        self.assertEqual(offsets, [])  # 未发起任何分页扫描

    def test_werss_latest_only(self):
        """feed 只含最新一篇，目标不是最新篇 → werss_feed_latest_only。"""
        self._mock_ok()
        self.inner._http_get = lambda url_, timeout=20, headers=None: (
            (200, self.ROOT_FEED) if url_.endswith("/rss")
            else (200, self._feed_response("别的文章", "https://mp.weixin.qq.com/s/other", "<p>别的正文</p>"))
        )
        data = _parse(asyncio.run(self.tool.call(keyword="零跑", limit=5, max_bodies=3)))
        item = data["items"][0]
        self.assertEqual(item["body"], "")
        self.assertIn("werss_feed_latest_only", item["body_unavailable"])
        self.assertEqual(data["counts"]["bodies_fetched"], 0)

    def test_werss_mp_not_subscribed(self):
        """根 feed 里没有该公众号 → werss_mp_not_subscribed。"""
        self._mock_ok()
        self.inner._http_get = lambda url_, timeout=20, headers=None: (
            (200, '<rss><item><title>无关号</title><link>rss/MP_WXS_9</link></item></rss>')
            if url_.endswith("/rss") else (200, self._feed_response("t", "u", "b"))
        )
        data = _parse(asyncio.run(self.tool.call(keyword="零跑", limit=5, max_bodies=3)))
        self.assertIn("werss_mp_not_subscribed", data["items"][0]["body_unavailable"])

    def test_werss_ak_carried_when_configured(self):
        """配置 key（无 secret）后 feed 请求应携带 ?ak=（不回显值）。"""
        self._mock_ok()
        self.inner._rss_key = lambda: "test-key-123"
        calls = []
        root = self.ROOT_FEED

        def fake_get(url_, timeout=20, headers=None):
            calls.append(url_)
            if url_.endswith("/rss"):
                return 200, root
            return 200, self._feed_response("零跑B10 上市解读", ARTICLES[0]["url"], "<p>ok</p>")

        self.inner._http_get = fake_get
        asyncio.run(self.tool.call(keyword="零跑", limit=5, max_bodies=1))
        feed_calls = [u for u in calls if "/rss/MP_WXS_" in u]
        self.assertTrue(feed_calls and feed_calls[0].split("?ak=")[-1] == "test-key-123")

    def test_invalid_date_explicit(self):
        self._mock_ok()
        data = _parse(asyncio.run(self.tool.call(date_from="2026/01/01")))
        self.assertEqual(data["status"], "unsupported")
        self.assertEqual(data["receipt"]["error_type"], "invalid_input")


if __name__ == "__main__":
    unittest.main()
