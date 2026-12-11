"""MD/HTML 同源门禁测试（2026-12-11）。"""
from __future__ import annotations

import unittest

from utils.same_source_report import (
    SameSourceError,
    assert_same_source,
    compare_rendered,
    compare_rendered_with_figures,
    markdown_to_html,
    strip_figure_text,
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

    def test_figure_text_stripped_before_diff(self) -> None:
        markdown = "# 样张\n\n图 1 · 续航\n\n| 分组 | 值 |\n|---|---|\n| 续航 | 702 |\n"
        html = markdown_to_html(markdown).replace(
            "</div></body>",
            '<figure><svg><text>702</text><text>0</text></svg></figure></div></body>',
        )
        self.assertFalse(compare_rendered(markdown, html)["passed"])
        figure_aware = compare_rendered_with_figures(markdown, html)
        self.assertTrue(figure_aware["passed"], figure_aware)
        self.assertGreaterEqual(figure_aware["figure_numbers_stripped"], 2)

    def test_figure_rule_does_not_hide_prose_mismatch(self) -> None:
        markdown = "# 样张\n\n正文 12.99 万\n"
        html = markdown_to_html(markdown).replace("12.99", "13.99").replace(
            "</div></body>", "<figure><svg><text>702</text></svg></figure></div></body>"
        )
        result = compare_rendered_with_figures(markdown, html)
        self.assertFalse(result["passed"])
        self.assertIn("12.99", result["md_only"])

    def test_strip_figure_text_keeps_tables(self) -> None:
        html = markdown_to_html("| 车型 | 值 |\n|---|---|\n| Ray7 | 702 |\n")
        html += "<figure><svg><text>702</text></svg></figure>"
        stripped = strip_figure_text(html)
        self.assertIn("702", stripped)  # 表格里的数字保留
        self.assertNotIn("<svg", stripped)

    def test_figure_numbers_must_exist_in_md_block(self) -> None:
        import importlib.util
        from pathlib import Path

        spec = importlib.util.spec_from_file_location(
            "build_delivery_report_fig",
            Path(__file__).resolve().parent.parent / "scripts" / "build_delivery_report.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        svg = '<svg><text class="value">702</text><text class="tick">0</text></svg>'
        self.assertIn("<figure", module._figure(svg, 2, {"702", "0"}))
        with self.assertRaises(ValueError):
            module._figure(svg, 2, {"702"})  # 0 未落进 MD 数据块
        with self.assertRaises(ValueError):
            module._figure(svg, 2, {"702", "1"})


if __name__ == "__main__":
    unittest.main()
