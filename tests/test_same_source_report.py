"""MD/HTML 同源门禁测试（2026-12-11）。"""
from __future__ import annotations

import unittest

from utils.same_source_report import (
    SameSourceError,
    assert_same_source,
    compare_rendered,
    markdown_to_html,
)


class SameSourceReportTest(unittest.TestCase):
    def test_rendered_pair_passes(self) -> None:
        markdown = "# 样张\n\n- 银河TT n=96 中位 14.25\n- 落地价留空\n"
        html = markdown_to_html(markdown)
        result = compare_rendered(markdown, html)
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["md_total"], result["html_total"])

    def test_hand_edit_html_fails(self) -> None:
        markdown = "# 样张\n\n- 银河TT n=96 中位 14.25\n"
        html = markdown_to_html(markdown).replace("14.25", "14.00")
        result = compare_rendered(markdown, html)
        self.assertFalse(result["passed"])
        self.assertEqual(result["md_only"].get("14.25"), 1)
        self.assertEqual(result["html_only"].get("14.00"), 1)

    def test_assert_raises_with_detail(self) -> None:
        with self.assertRaisesRegex(SameSourceError, "仅 MD 有"):
            assert_same_source("样本 1", "<p>样本 2</p>")

    def test_style_and_head_numbers_ignored(self) -> None:
        markdown = "# 样张\n\n正文 12.99 万\n"
        html = markdown_to_html(markdown)
        self.assertTrue(compare_rendered(markdown, html)["passed"])


if __name__ == "__main__":
    unittest.main()
