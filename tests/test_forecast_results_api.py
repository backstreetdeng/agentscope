# -*- coding: utf-8 -*-
"""CHRONOS-016/017 预测结果只读接口契约测试（多视界 + IP 鉴权）。

不启动服务、不访问数据库；直接调用 integrations.forecast_results_api.handle / check_access。
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from integrations import forecast_results_api as api


def q(**kwargs):
    return {key: [value] for key, value in kwargs.items()}


class ForecastResultsApiContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for path in (api.NATIONAL_CSV, api.PROVINCE_CSV, api.NATIONAL_JSON, api.PROVINCE_JSON):
            if not path.is_file():
                raise unittest.SkipTest(f"缺少交付文件：{path.name}")

    def assert_error(self, response, status, code):
        code_actual, payload = response
        self.assertEqual(code_actual, status, payload)
        self.assertEqual(payload.get("error"), code, payload)
        self.assertTrue(payload.get("message"))
        return payload

    # ---------- meta ----------
    def test_meta(self):
        status, payload = api.handle("/forecast/v1/meta", {})
        self.assertEqual(status, 200)
        self.assertEqual(payload["caliber"], "four_class_v2")
        self.assertEqual(payload["data_cutoff"], "2026-11")
        self.assertIn("b0", payload["available_models"]["national"])
        self.assertIn("a", payload["available_models"]["province"])
        self.assertIn("p0", payload["available_models"]["province"])
        self.assertEqual(payload["horizons_with_point_forecast"], [1, 3, 6, 12])
        self.assertEqual(payload["prediction_months"]["3"], "2027-02")
        self.assertEqual(payload["prediction_months"]["12"], "2027-11")
        self.assertEqual(payload["recommended_combination"]["national"]["3"], "N0")
        self.assertIn("不是模型增益", payload["combination_note"])
        self.assertEqual(payload["auth_mode"], "ip")
        self.assertTrue(payload["run_ids"]["delivery_national"])
        json.dumps(payload, ensure_ascii=False)

    # ---------- national ----------
    def test_national_b0_h1_fields(self):
        status, payload = api.handle("/forecast/v1/national", q(month="2026-12", model="b0"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["level"], "national")
        self.assertEqual(payload["forecast_month"], "2026-12")
        self.assertEqual(payload["horizon"], 1)
        self.assertEqual(payload["energy_type"], "total")
        self.assertEqual(payload["model_version"], "national-lightgbm-b0-v1")
        self.assertEqual(payload["data_cutoff"], "2026-11")
        self.assertEqual(payload["experiment_id"], "CHRONOS-016-B0")
        self.assertEqual(payload["forecast_value"], 2248364)
        self.assertEqual(payload["recommendation"], "recommended")
        self.assertEqual(payload["generation_method"], "lightgbm_direct_h1")
        self.assertTrue(payload["uncertainty"])
        backtest = payload["backtest"]
        for key in ("wape_pct", "mae", "rmse", "bias_pct", "window", "by_horizon"):
            self.assertIn(key, backtest)
        self.assertEqual(set(backtest["by_horizon"]), {"1", "3", "6", "12"})
        self.assertEqual(backtest["wape_pct"], 9.65)
        self.assertIn(payload["risk"]["level"], {"low", "medium", "high"})
        self.assertTrue(payload["risk"]["notes"])
        self.assertTrue(payload["applicability"])
        self.assertTrue(payload["generated_at"])
        dumped = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("share-files", dumped)
        self.assertNotIn("E:\\", dumped)

    def test_national_n0_h3_is_reference_not_gain(self):
        status, payload = api.handle("/forecast/v1/national", q(month="2027-02", model="n0", horizon="3"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["forecast_month"], "2027-02")
        self.assertEqual(payload["horizon"], 3)
        self.assertEqual(payload["forecast_value"], 1149328)
        self.assertEqual(payload["recommendation"], "shadow")
        self.assertTrue(any("季节朴素水平" in note for note in payload["risk"]["notes"]))
        self.assertIn("非模型增益", payload["applicability"])
        self.assertEqual(payload["generation_method"], "seasonal_naive_y[t-12]")
        self.assertEqual(payload["backtest"]["wape_pct"], 11.68)
        self.assertEqual(payload["backtest"]["by_horizon"]["12"]["wape_pct"], 25.23)

    def test_national_b0_h3_recursive_is_shadow(self):
        status, payload = api.handle("/forecast/v1/national", q(month="2027-02", model="b0", horizon="3"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["forecast_value"], 1303001)
        self.assertEqual(payload["recommendation"], "shadow")
        self.assertEqual(payload["generation_method"], "lightgbm_recursive_3_step")
        self.assertIn("递归", payload["uncertainty"])

    def test_national_n1_equals_b0(self):
        _, b0 = api.handle("/forecast/v1/national", q(month="2026-12", model="b0"))
        status, n1 = api.handle("/forecast/v1/national", q(month="2026-12", model="n1"))
        self.assertEqual(status, 200)
        self.assertEqual(n1["forecast_value"], b0["forecast_value"])
        self.assertEqual(n1["recommendation"], "shadow")
        self.assertEqual(n1["generation_method"], "same_as_b0_no_policy_event")

    def test_national_n2_only_h1(self):
        status, payload = api.handle("/forecast/v1/national", q(month="2026-12", model="n2"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["forecast_value"], 2198595)
        self.assertEqual(payload["recommendation"], "not_recommended")
        self.assert_error(
            api.handle("/forecast/v1/national", q(month="2027-02", model="n2", horizon="3")),
            404, "not_available",
        )

    def test_national_errors(self):
        self.assert_error(api.handle("/forecast/v1/national", {}), 400, "invalid_month")
        self.assert_error(api.handle("/forecast/v1/national", q(month="2026-13", model="b0")), 400, "invalid_month")
        self.assert_error(api.handle("/forecast/v1/national", q(month="2026-12")), 400, "invalid_model")
        self.assert_error(api.handle("/forecast/v1/national", q(month="2026-12", model="xx")), 400, "invalid_model")
        self.assert_error(api.handle("/forecast/v1/national", q(month="2026-12", model="b0", horizon="2")), 400, "invalid_horizon")
        self.assert_error(api.handle("/forecast/v1/national", q(month="2026-11", model="b0")), 404, "not_available")
        self.assert_error(api.handle("/forecast/v1/national", q(month="2026-12", model="b0", horizon="3")), 404, "not_available")
        self.assert_error(api.handle("/forecast/v1/national", q(month="2026-12", model="n0", horizon="12")), 404, "not_available")

    # ---------- province ----------
    def test_province_batch_h1(self):
        status, payload = api.handle("/forecast/v1/province", q(month="2026-12", model="a"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 31)
        self.assertEqual(len(payload["items"]), 31)
        self.assertEqual(payload["tier_summary"], {"可用": 27, "受限": 4})
        self.assertEqual(payload["horizon"], 1)
        first = payload["items"][0]
        self.assertEqual(first["level"], "province")
        self.assertEqual(first["horizon"], 1)
        self.assertIn(first["tier"], {"可用", "受限"})
        self.assertIn("usable_for_commitment", first)
        self.assertIn(first["recommended_model"], {"A", "P1", "P0"})

    def test_province_guangdong_h1(self):
        status, payload = api.handle("/forecast/v1/province", q(month="2026-12", model="a", province="广东"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["province"], "广东")
        self.assertEqual(payload["allocation"]["basis"], "share12_x_national")
        self.assertEqual(payload["allocation"]["anchor_model"], "b0")
        self.assertEqual(payload["allocation"]["anchor_value"], 2248364)
        self.assertAlmostEqual(payload["allocation"]["share"], 0.11243, places=5)
        self.assertEqual(payload["forecast_value"], 252784)
        self.assertEqual(payload["independent_value"], 206475)
        self.assertEqual(payload["tier"], "可用")
        self.assertEqual(payload["recommended_model"], "A")
        self.assertEqual(set(payload["backtest"]["by_horizon"]), {"1", "3", "6", "12"})

    def test_province_h3_uses_n0_anchor(self):
        status, payload = api.handle("/forecast/v1/province", q(month="2027-02", model="a", horizon="3", province="广东"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["horizon"], 3)
        self.assertEqual(payload["forecast_month"], "2027-02")
        self.assertEqual(payload["allocation"]["anchor_model"], "n0")
        self.assertEqual(payload["allocation"]["anchor_value"], 1149328)
        self.assertEqual(payload["backtest"]["wape_pct"], 16.0)

    def test_province_h6_p1_and_h12_p0(self):
        status, p1 = api.handle("/forecast/v1/province", q(month="2027-05", model="p1", horizon="6", province="广东"))
        self.assertEqual(status, 200)
        self.assertEqual(p1["horizon"], 6)
        self.assertEqual(p1["forecast_value"], 178436)
        self.assertEqual(p1["model_version"], "province-lightgbm-p1-v1")
        self.assertEqual(p1["experiment_id"], "CHRONOS-017-P1")
        status, p0 = api.handle("/forecast/v1/province", q(month="2027-11", model="p0", horizon="12", province="广东"))
        self.assertEqual(status, 200)
        self.assertEqual(p0["horizon"], 12)
        self.assertEqual(p0["forecast_value"], 184419)
        self.assertEqual(p0["model_version"], "province-seasonal-naive-p0-v1")
        self.assertEqual(p0["recommended_model"], "P0")

    def test_province_allocation_sums_to_anchor(self):
        for month, horizon, anchor in (("2026-12", "1", 2248364), ("2027-02", "3", 1149328),
                                       ("2027-05", "6", 1511151), ("2027-11", "12", 1686499)):
            status, payload = api.handle("/forecast/v1/province", q(month=month, model="a", horizon=horizon))
            self.assertEqual(status, 200)
            total = sum(item["forecast_value"] for item in payload["items"])
            self.assertLessEqual(abs(total - anchor), 5, (month, total, anchor))

    def test_province_errors(self):
        self.assert_error(api.handle("/forecast/v1/province", q(month="2026-12")), 400, "invalid_model")
        self.assert_error(api.handle("/forecast/v1/province", q(month="2026-12", model="xx")), 400, "invalid_model")
        self.assert_error(
            api.handle("/forecast/v1/province", q(month="2026-12", model="a", province="火星")),
            404, "province_not_found",
        )
        self.assert_error(api.handle("/forecast/v1/province", q(month="2026-11", model="a")), 404, "not_available")
        self.assert_error(
            api.handle("/forecast/v1/province", q(month="2026-12", model="a", horizon="5")),
            400, "invalid_horizon",
        )

    def test_province_restricted_tier(self):
        status, payload = api.handle("/forecast/v1/province", q(month="2026-12", model="a", province="上海"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["tier"], "受限")
        self.assertEqual(payload["recommended_model"], "P1")
        self.assertEqual(payload["risk"]["level"], "high")
        self.assertIn("仅作参考", payload["applicability"])
        self.assert_error(
            api.handle("/forecast/v1/province", q(month="2026-12", model="a", province="上海", commit="1")),
            422, "tier_restricted",
        )

    # ---------- 通用 ----------
    def test_api_prefix_alias_and_unknown_path(self):
        status, payload = api.handle("/api/forecast/v1/national", q(month="2026-12", model="b0"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["scope"], "national")
        self.assert_error(api.handle("/forecast/v1/unknown", {}), 404, "not_found")
        self.assert_error(api.handle("/other", {}), 404, "not_found")

    def test_data_unavailable_returns_503(self):
        original = api.NATIONAL_CSV
        api.NATIONAL_CSV = Path("__missing_forecast_delivery__.csv")
        try:
            self.assert_error(api.handle("/forecast/v1/meta", {}), 503, "data_unavailable")
        finally:
            api.NATIONAL_CSV = original


class ForecastResultsApiAuthTest(unittest.TestCase):
    def test_default_allowlist(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FORECAST_RESULTS_API_AUTH", None)
            os.environ.pop("FORECAST_RESULTS_API_ALLOWED_IPS", None)
            self.assertEqual(api.auth_mode(), "ip")
            for ip in ("127.0.0.1", "::1", "10.1.2.3", "172.20.0.9", "192.168.31.20", "::ffff:192.168.1.5"):
                self.assertEqual(api.check_access(ip), (True, None), ip)
            for ip in ("8.8.8.8", "203.0.113.9", "not-an-ip", None):
                allowed, payload = api.check_access(ip)
                self.assertFalse(allowed, ip)
                self.assertEqual(payload["error"], "ip_not_allowed")

    def test_auth_off_allows_all(self):
        with mock.patch.dict(os.environ, {"FORECAST_RESULTS_API_AUTH": "off"}):
            self.assertEqual(api.auth_mode(), "off")
            self.assertEqual(api.check_access("8.8.8.8"), (True, None))

    def test_custom_allowlist(self):
        env = {
            "FORECAST_RESULTS_API_AUTH": "ip",
            "FORECAST_RESULTS_API_ALLOWED_IPS": "203.0.113.0/24, 127.0.0.1/32",
        }
        with mock.patch.dict(os.environ, env):
            self.assertEqual(api.check_access("203.0.113.9"), (True, None))
            allowed, payload = api.check_access("192.168.1.5")
            self.assertFalse(allowed)
            self.assertEqual(payload["error"], "ip_not_allowed")


class ForecastResultsExtraContractTest(unittest.TestCase):
    """省级能源四类交付与影子候选接口（CHRONOS-017-BU / TFT / MinT）。"""

    @classmethod
    def setUpClass(cls):
        for path in (api.PROVINCE_ENERGY_DELIVERY_CSV, api.PROVINCE_ENERGY_DELIVERY_JSON,
                     api.SHADOW_INDEX_CSV, api.TFT_COMPARE_JSON):
            if not path.is_file():
                raise unittest.SkipTest(f"缺少扩展产物：{path.name}")

    def test_meta_extra_capabilities(self):
        status, payload = api.handle("/forecast/v1/meta", {})
        self.assertEqual(status, 200)
        self.assertTrue(payload["extra_capabilities"]["province_energy"])
        self.assertTrue(payload["extra_capabilities"]["shadow"])
        self.assertIn("CHRONOS-017-BU", payload["experiment_ids"]["extra"])
        self.assertIn("CHRONOS-017-P2", payload["experiment_ids"]["extra"])

    def test_province_energy_contract(self):
        status, payload = api.handle("/forecast/v1/province/energy", {})
        self.assertEqual(status, 200)
        self.assertFalse(payload["production"])
        self.assertEqual(payload["model"], "BU_recon_hybrid")
        self.assertEqual(payload["experiment_id"], "CHRONOS-017-BU")
        self.assertEqual(payload["horizon"], 1)
        self.assertEqual(payload["total"], 124)
        self.assertEqual(payload["tier_summary"], {"可用": 34, "受限": 82, "不可用": 8})
        self.assertEqual(sum(payload["method_summary"].values()), 124)
        self.assertIn("bu_recon", payload["method_summary"])
        self.assertIn("share_fallback", payload["method_summary"])
        per_province = {}
        for item in payload["items"]:
            self.assertIn(item["energy"], {"ice", "bev", "phev_incl_erev", "hev"})
            self.assertIn(item["tier"], {"可用", "受限", "不可用"})
            self.assertIn(item["method"], {"bu_recon", "share_fallback"})
            self.assertIsNotNone(item["forecast_value"])
            self.assertGreaterEqual(item["forecast_value"], 0)
            self.assertIsNotNone(item["td_a_value"])
            per_province.setdefault(item["province"], []).append(item)
        # 每省四类加总精确等于省级总量锚 A_share
        for province, rows in per_province.items():
            self.assertEqual(len(rows), 4, province)
            self.assertEqual(sum(row["forecast_value"] for row in rows),
                             rows[0]["a_share_total"], province)
        dumped = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("share-files", dumped)
        self.assertNotIn("E:\\", dumped)

    def test_province_energy_filters(self):
        status, payload = api.handle("/forecast/v1/province/energy", q(energy="bev"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 31)
        self.assertTrue(all(item["energy"] == "bev" for item in payload["items"]))
        status, payload = api.handle("/forecast/v1/province/energy", q(province="广东"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 4)
        self.assertEqual({item["energy"] for item in payload["items"]},
                         {"ice", "bev", "phev_incl_erev", "hev"})
        status, payload = api.handle("/forecast/v1/province/energy", q(horizon="3"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 124)
        self.assertEqual(payload["forecast_month"], "2027-02")
        code, payload = api.handle("/forecast/v1/province/energy", q(energy="xx"))
        self.assertEqual(code, 400)
        self.assertEqual(payload["error"], "invalid_energy")
        code, payload = api.handle("/forecast/v1/province/energy", q(horizon="2"))
        self.assertEqual(code, 400)
        self.assertEqual(payload["error"], "invalid_horizon")

    def test_shadow_contract(self):
        status, payload = api.handle("/forecast/v1/shadow", {})
        self.assertEqual(status, 200)
        self.assertFalse(payload["production"])
        names = {item["name"] for item in payload["candidates"]}
        self.assertIn("TFT(3.146)", names)
        self.assertIn("MinT_WLS", names)
        for item in payload["candidates"]:
            self.assertIn(item["status"], {"shadow_only", "shadow_only_h3_h6", "rejected"})
            self.assertTrue(item["decision"])
        self.assertGreaterEqual(len(payload["shadow_runs"]), 2)
        dumped = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("E:\\", dumped)


if __name__ == "__main__":
    unittest.main()
