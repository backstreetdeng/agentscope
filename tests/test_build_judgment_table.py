import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.build_judgment_table import fmt, num  # noqa: E402


class JudgmentTableTest(unittest.TestCase):
    def test_num_parses_units(self):
        self.assertEqual(num({"value": "4960mm"}), 4960.0)
        self.assertEqual(num({"value": "●1个"}), 1.0)
        self.assertEqual(num({"value": "8.8英寸"}), 8.8)

    def test_num_rejects_na(self):
        self.assertIsNone(num({"value": "na"}))
        self.assertIsNone(num({"value": ""}))

    def test_voice_regions(self):
        self.assertEqual(num({"value": "…（双区域唤醒）", "dimension": "语音"}), 2.0)
        self.assertEqual(num({"value": "…（四区域唤醒）", "dimension": "语音"}), 4.0)

    def test_fmt_trims(self):
        self.assertEqual(fmt(62.0), "62")
        self.assertEqual(fmt(15.185), "15.185")


if __name__ == "__main__":
    unittest.main()
