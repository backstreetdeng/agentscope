import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.count_delivery_lines import (  # noqa: E402
    count_figures,
    count_judgments,
    count_sources,
)

SAMPLE = """## 6. 判定

| 维度 | 标签 | 说明 |
|---|---|---|
| 座舱芯片 | 待核 | 缺统一算力口径 |

## 7. 证据索引

| 回执/来源 | 说明 |
|---|---|
| MIIT-79413 | 见矩阵 evidence |
"""

FULL = """## 2. 分维度判读

| 维度 | 判断 |
|---|---|
| 车身尺寸 | 较竞品基准 长 45mm，领先，DAG-EV-180，2026-10 |
| 价格 | 同价位带低于 6.4%，落后，DAG-EV-426，2026-10 |

## 7. 证据索引

| 来源 | 说明 |
|---|---|
| miit.ods_pz_detail_info | 采集于 2026-10-20，申报口径，车长 4685mm，MIIT-79413 |
"""


class CounterTest(unittest.TestCase):
    def test_header_rows_excluded(self):
        self.assertEqual(count_sources(SAMPLE)["index_rows"], 1)

    def test_comparability_label_is_not_verdict(self):
        self.assertEqual(count_judgments(SAMPLE)["verdict_rows"], 1)
        self.assertEqual(count_judgments(SAMPLE)["qualified"], 0)

    def test_full_rows_qualify(self):
        self.assertEqual(count_judgments(FULL)["qualified"], 2)
        self.assertEqual(count_sources(FULL)["qualified"], 1)

    def test_figures_empty(self):
        self.assertEqual(count_figures(None, SAMPLE)["md_images"], 0)


if __name__ == "__main__":
    unittest.main()
