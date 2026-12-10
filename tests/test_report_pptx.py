# -*- coding: utf-8 -*-
"""研报 md → pptx 最小闭环单测（utils/report_pptx.py，MKT-002 2026-12-10）。

覆盖：解析（标题/口径/结论句提取/要点/表格/visual 块）与构建（页数=章节+2、
表格落原生表、图表占位标注、页脚页码）。不依赖文件与网络。
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pptx import Presentation  # noqa: E402

from utils.report_pptx import build_pptx, parse_report_md  # noqa: E402
from utils.report_structure import DECK_TEMPLATE, REPORT_TEMPLATE, WRITING_RULES  # noqa: E402

FIXTURE = """# 测试车：某段位位置研究

**结论日期：2026-12-10｜数据截止：2026-10 销量｜口径：行业综合销量**

---

## 一、先给答案

**名义上 3 个位置，能下注的只有 1 个。**

- 核心段合计月销 36,521 台（来源：行业综合销量，2026-10）[cite:1]
- 双寡头合计占 94.9% [cite:2]

## 二、位置地图

### 2.1 对齐

**赢的两款是承载式，输的两款带大梁。** 这不是产品力的胜负。

| 车系 | 指导价 | 销量 |
|---|---|---|
| 甲 | 20.98万 | 11,006 |
| 乙 | 19.98万 | 1,200 |
| 丙 | 24.98万 | 70 |

```visual
{"type":"visual","kind":"chart","chart":"line","title":"赢家与输家走势","caption":"来源：行业综合销量","series":[{"name":"甲","data":[1,2,3]}]}
```

判读：差距是 20 倍。

## 九、监测表

| 指标 | 当前值 | 阈值 |
|---|---|---|
| 甲月销 | 11,006 | <8,000 松动 |
| 乙月销 | 1,200 | <800 失效 |

## 十、来源清单

- 行业综合销量，2026-01 至 2026-10
- 汽车之家参数库，抓取 2026-12-10
"""


class ParseTest(unittest.TestCase):
    def test_parse_fields(self):
        rep = parse_report_md(FIXTURE)
        self.assertEqual(rep["title"], "测试车：某段位位置研究")
        self.assertIn("口径", rep["meta_line"])
        heads = [s["heading"] for s in rep["sections"]]
        self.assertEqual(len(heads), 4)
        self.assertEqual(rep["sections"][0]["conclusion"], "名义上 3 个位置，能下注的只有 1 个。")
        self.assertEqual(len(rep["sections"][0]["bullets"]), 2)
        self.assertIn("[cite:", rep["sections"][0]["bullets"][0])

    def test_table_and_visual_extracted(self):
        rep = parse_report_md(FIXTURE)
        sec_map = {s["heading"]: s for s in rep["sections"]}
        t = sec_map["二、位置地图"]["table"]
        self.assertEqual(t["header"][0], "车系")
        self.assertEqual(len(t["rows"]), 3)
        v = sec_map["二、位置地图"]["visual"]
        self.assertEqual(v["kind"], "chart")
        self.assertEqual(v["series"][0]["name"], "甲")
        self.assertEqual(sec_map["二、位置地图"]["conclusion"], "赢的两款是承载式，输的两款带大梁。")


class BuildTest(unittest.TestCase):
    def test_build_minimal_deck(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "deck.pptx"
            info = build_pptx(FIXTURE, out)
            self.assertTrue(out.exists() and out.stat().st_size > 10_000)
            self.assertEqual(info["slides"], 4 + 2)  # 4 章节 + 封面 + 附录收尾
            prs = Presentation(str(out))
            self.assertEqual(len(prs.slides), info["slides"])
            texts = []
            for s in prs.slides:
                for sh in s.shapes:
                    if sh.has_text_frame:
                        texts.append(sh.text_frame.text)
                    if sh.has_table:
                        self.assertEqual(len(sh.table.columns), 3)
            joined = "\n".join(texts)
            self.assertIn("核心结论：名义上 3 个位置", joined)
            self.assertIn("[图表占位·chart]", joined)
            self.assertIn("PAGE 02 / 06", joined)
            self.assertIn("附录：来源清单与信息缺口", joined)

    def test_visual_with_sources_renders_native_chart(self):
        """visual 块带 sources+数值序列 → 原生图表；无 sources → 占位（P1-1 纪律）。"""
        md = FIXTURE.replace(
            '"series":[{"name":"甲","data":[1,2,3]}]',
            '"series":[{"name":"甲","data":[1,2,3]}],"sources":[1]',
        )
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "deck2.pptx"
            info = build_pptx(md, out)
            self.assertEqual(info["native_charts"], 1)
            prs = Presentation(str(out))
            charts = [sh for sl in prs.slides for sh in sl.shapes if sh.has_chart]
            self.assertEqual(len(charts), 1)
            self.assertEqual(len(charts[0].chart.series), 1)


class TemplateTest(unittest.TestCase):
    def test_template_complete_and_rules_machine_readable(self):
        keys = [s["key"] for s in REPORT_TEMPLATE]
        for must in ("answer", "caliber", "counter", "monitor", "gaps", "sources"):
            self.assertIn(must, keys)
        self.assertIn("conclusion_first", WRITING_RULES)
        layouts = [d["layout"] for d in DECK_TEMPLATE]
        self.assertIn("cover", layouts)
        self.assertIn("scenario", layouts)


if __name__ == "__main__":
    unittest.main()
