# -*- coding: utf-8 -*-
"""CHRONOS-004 T006：口径标签单点定义与调用方一致性。"""
import sys
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from integrations import forecast_labels as labels
from integrations.chronos2_data import ALL_PROVINCES, FOUR_TYPES


class ForecastLabelTests(unittest.TestCase):
    def test_canonical_text(self):
        self.assertEqual(labels.FOUR_TYPES, "四类合计（不含燃料电池）")
        self.assertEqual(labels.NATIONAL, "31省份合计")
        self.assertEqual(labels.UNIT, "辆")
        self.assertEqual(labels.METRIC, "零售")
        self.assertEqual(labels.METRIC_DEFINITION, "零售=上险四类聚合")
        self.assertEqual(labels.PHEV_NOTE, "插混含增程")
        self.assertEqual(labels.DATA_STATUS_REAL, "real")
        self.assertIn(labels.FOUR_TYPES, labels.SCOPE_NOTE)
        self.assertIn(labels.UNIT, labels.SCOPE_NOTE)
        self.assertIn(labels.PHEV_NOTE, labels.POWERTRAIN_NOTE)
        self.assertEqual(labels.status_text("synthetic"), labels.STATUS_TEXT["synthetic"])

    def test_data_status_by_source(self):
        self.assertEqual(labels.data_status("PROVINCE_WORKBOOK_V1"), "real")
        self.assertEqual(labels.data_status("SAMPLE_PLACEHOLDER"), "synthetic")
        self.assertEqual(labels.data_status("sample_province_v1"), "synthetic")

    def test_data_adapters_share_constants(self):
        self.assertIs(ALL_PROVINCES, labels.NATIONAL)
        self.assertIs(FOUR_TYPES, labels.FOUR_TYPES)

    def test_callers_reference_single_module(self):
        for rel in ["integrations/chronos2_data.py", "integrations/chronos2_forecast.py",
                    "integrations/sarimax_forecast.py", "integrations/oil_forecast.py",
                    "integrations/forecast_insights.py", "integrations/forecast_engine_web.py",
                    "integrations/forecast_engine_runtime.py", "scripts/forecast_engine_worker.py"]:
            with self.subTest(file=rel):
                text = (PROJECT / rel).read_text(encoding="utf-8")
                self.assertIn("forecast_labels", text)
                self.assertNotIn("四类合计（不含燃料电池）", text)
                self.assertNotIn("31省份合计", text)
                self.assertNotIn("'real_unvalidated'", text)
                self.assertNotIn("'real'", text)

    def test_scorecard_uses_shared_labels(self):
        text = (PROJECT / "forecast-engine/eval/scorecard.py").read_text(encoding="utf-8")
        self.assertIn("from integrations.forecast_labels import", text)
        self.assertNotIn('NATIONAL = "31省份合计"', text)
        self.assertNotIn('FOUR_TYPES = "四类合计（不含燃料电池）"', text)

    def test_status_payload_exposes_labels(self):
        from integrations.forecast_engine_web import status
        data = status()
        self.assertEqual(data["labels"], labels.as_dict())
        self.assertEqual(data["data_status"], labels.data_status(data["source"]))
        self.assertIn(labels.FOUR_TYPES, data["labels"]["scope_note"])

    def test_page_renders_labels_from_api(self):
        html = (PROJECT / "pages/forecast-engine.html").read_text(encoding="utf-8")
        js = (PROJECT / "assets/forecast-engine.js").read_text(encoding="utf-8")
        for element in ("nf-scope-note", "nf-energy-hint", "nf-metric-definition"):
            with self.subTest(element=element):
                self.assertIn('id="%s"' % element, html)
                self.assertIn(element, js)
        self.assertNotIn("四类合计（不含燃料电池）", html)
        self.assertNotIn("插电式混合动力包含增程", html)


if __name__ == "__main__":
    unittest.main()
