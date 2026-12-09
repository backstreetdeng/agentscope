# -*- coding: utf-8 -*-
"""预测侧门禁的失败样例测试：证明门禁能拦住坏输入，而不只是文档里写着。

覆盖的门禁：
  1. 证据分级 T1-T4：events/verify_evidence.py:judge
  2. 生产只消费 T1：events/adjust.py（is_reviewed / apply_events）
  3. 系数唯一真值源：events/coefficient_source.py
  4. 三情景产物必须互异：run_province.py:assert_scenarios_distinct（无 T1 系数时同值属预期）
  5. 恒等式守卫：四类合计=省总量、分省加总=全国、省内结构=省总量
  6. T1 空窗横幅：events/evidence_status.py
  7. 结构 h12 标注：排量段/系别产物必须标 seasonal 基线 + h1 naive 警示
"""
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

ENGINE = Path(__file__).resolve().parents[1] / "forecast-engine"
sys.path.insert(0, str(ENGINE))
TASK = ENGINE / "share-files" / "tasks"

from events import coefficient_source as cs  # noqa: E402
from events import evidence_status as ev  # noqa: E402
from events import verify_evidence as ve  # noqa: E402
from events.adjust import apply_events, is_reviewed  # noqa: E402
from province import routing  # noqa: E402
import run_province  # noqa: E402

URL = "https://example.org/policy"
ACTIVE = "p1-2026-11-23"


def _page(text="政策原文：自 2026 年 1 月起减半征收。"):
    return {"ok": True, "status": 200, "final_url": URL, "bytes": 600,
            "title": "政策原文", "text": text}


def _forecast():
    columns = pd.MultiIndex.from_product(
        [["bev", "phev", "hev", "ice", "total"], [0.1, 0.5, 0.9]])
    return pd.DataFrame(100.0, index=["2026-10", "2026-11"], columns=columns)


def _event(tier, event_id="e1", scope="bev", url=URL):
    return {"event_id": event_id, "date_start": "2026-10", "date_end": "2026-11",
            "scope": scope, "mult_base": 2.0, "mult_bull": 2.0, "mult_bear": 0.5,
            "evidence_tier": tier, "evidence_url": url}


class EvidenceTierGateTests(unittest.TestCase):
    """缺链接 / 打不开 / 缺 quote / 缺 recalc 都不能过 T1。"""

    def test_no_link_degrades_to_t4(self):
        tier, verdict, found = ve.judge({"evidence_url": ""}, _page())
        self.assertEqual(tier, "T4")
        self.assertIn("无链接", verdict)
        self.assertIsNone(found)

    def test_unreachable_link_degrades_to_t3(self):
        got = {"ok": False, "status": 404, "error": "HTTPError: 404"}
        tier, verdict, found = ve.judge(
            {"evidence_url": URL, "quote": "减半", "recalc": "1+1"}, got)
        self.assertEqual(tier, "T3")
        self.assertIn("链接不可用", verdict)
        self.assertIs(found, False)

    def test_link_only_without_quote_is_t2(self):
        tier, verdict, found = ve.judge(
            {"evidence_url": URL, "quote": "", "recalc": "1+1"}, _page())
        self.assertEqual(tier, "T2")
        self.assertIn("无 quote", verdict)
        self.assertIsNone(found)

    def test_quote_not_in_page_is_t2(self):
        tier, verdict, found = ve.judge(
            {"evidence_url": URL, "quote": "另一句原文", "recalc": "1+1"},
            _page("政策原文：自 2026 年 1 月起减半征收。"))
        self.assertEqual(tier, "T2")
        self.assertIn("找不到 quote", verdict)
        self.assertIs(found, False)

    def test_quote_without_recalc_is_t2(self):
        tier, verdict, found = ve.judge(
            {"evidence_url": URL, "quote": "减半征收", "recalc": "  "},
            _page())
        self.assertEqual(tier, "T2")
        self.assertIn("缺 recalc", verdict)
        self.assertIs(found, True)

    def test_full_evidence_passes_t1(self):
        tier, _, found = ve.judge(
            {"evidence_url": URL, "quote": "减 半 征 收", "recalc": "1+1"},
            _page())
        self.assertEqual(tier, "T1")
        self.assertIs(found, True)


class ProductionT1OnlyGateTests(unittest.TestCase):
    """有链接、但分级不是 T1 的事件不得进入生产三情景。"""

    def test_link_present_but_tier_t2_is_blocked(self):
        events = pd.DataFrame([_event("T2")])
        self.assertFalse(is_reviewed(events).any())
        out, log = apply_events(_forecast(), events, "base")
        self.assertEqual(out.loc["2026-10", ("bev", 0.5)], 100.0)
        self.assertEqual(log.attrs["skipped_unreviewed"], ["e1"])
        self.assertEqual(len(log), 0)

    def test_no_t1_keeps_three_scenarios_identical(self):
        events = pd.DataFrame([_event("T2"), _event("T4", "e2", "all")])
        frames = [apply_events(_forecast(), events, s)[0]
                  for s in ("base", "bull", "bear")]
        pd.testing.assert_frame_equal(frames[0], frames[1])
        pd.testing.assert_frame_equal(frames[0], frames[2])

    def test_missing_tier_column_fails_closed_even_with_url(self):
        events = pd.DataFrame([_event("T2")]).drop(columns=["evidence_tier"])
        self.assertFalse(is_reviewed(events).any())

    def test_unknown_scope_fails_loud_when_unreviewed_included(self):
        events = pd.DataFrame([_event("T2", scope="nev_total_unknown")])
        with self.assertRaises(ValueError):
            apply_events(_forecast(), events, "base", include_unreviewed=True)


class CoefficientSourceGateTests(unittest.TestCase):
    """version / usable 任一不符即拦截；缺列整表拦截。"""

    def test_wrong_version_blocked(self):
        ok, reason = cs.check_row({"version": "p0-2026-01-01", "usable": "yes"}, ACTIVE)
        self.assertFalse(ok)
        self.assertIn("不等于当前生效版本", reason)

    def test_missing_version_blocked(self):
        ok, reason = cs.check_row({"usable": "yes"}, ACTIVE)
        self.assertFalse(ok)
        self.assertIn("缺少 version", reason)

    def test_usable_no_blocked(self):
        ok, reason = cs.check_row({"version": ACTIVE, "usable": "no"}, ACTIVE)
        self.assertFalse(ok)
        self.assertIn("不在 (yes,conditional)", reason)

    def test_missing_usable_blocked(self):
        ok, reason = cs.check_row({"version": ACTIVE}, ACTIVE)
        self.assertFalse(ok)
        self.assertIn("缺少 usable", reason)

    def test_gate_frame_missing_columns_blocks_whole_table(self):
        frame = pd.DataFrame([{"event_id": "e1", "mult_base": 1.1}])
        passed, skipped = cs.gate_frame(frame, "data/events.csv", ACTIVE)
        self.assertEqual(len(passed), 0)
        self.assertEqual(len(skipped), 1)
        self.assertIn("缺少列", skipped[0]["reason"])

    def test_gate_frame_only_active_usable_rows_pass(self):
        frame = pd.DataFrame([
            {"event_id": "a", "scope": "bev", "version": ACTIVE, "usable": "yes"},
            {"event_id": "b", "scope": "bev", "version": ACTIVE, "usable": "conditional"},
            {"event_id": "c", "scope": "bev", "version": ACTIVE, "usable": "no"},
            {"event_id": "d", "scope": "bev", "version": "p0", "usable": "yes"},
        ])
        passed, skipped = cs.gate_frame(frame, "data/events.csv", ACTIVE)
        self.assertEqual(passed["event_id"].tolist(), ["a", "b"])
        self.assertEqual({r["event_id"] for r in skipped}, {"c", "d"})


class ScenarioDistinctGateTests(unittest.TestCase):
    """三份省层产物完全相同或缺失时，必须报错而不是静默通过。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        self.patch_out = mock.patch.object(run_province, "OUT", str(self.out))
        self.patch_out.start()

    def tearDown(self):
        self.patch_out.stop()
        self.tmp.cleanup()

    def _write(self, scenario, text):
        (self.out / ("province_forecast_%s.csv" % scenario)).write_text(
            text, encoding="utf-8")

    def test_identical_three_scenarios_rejected(self):
        for scenario in ("base", "bull", "bear"):
            self._write(scenario, "ym,province,total\n2026-11,A,100\n")
        with self.assertRaises(RuntimeError) as ctx:
            run_province.assert_scenarios_distinct()
        self.assertIn("完全相同", str(ctx.exception))

    def test_missing_file_rejected(self):
        self._write("base", "ym,province,total\n2026-11,A,100\n")
        with self.assertRaises(RuntimeError) as ctx:
            run_province.assert_scenarios_distinct()
        self.assertIn("缺少省层情景产物", str(ctx.exception))

    def test_distinct_scenarios_pass(self):
        for i, scenario in enumerate(("base", "bull", "bear")):
            self._write(scenario, "ym,province,total\n2026-11,A,%d\n" % (100 + i))
        digests = run_province.assert_scenarios_distinct()
        self.assertEqual(len(set(digests.values())), 3)


class ScenarioZeroT1ToleranceTests(unittest.TestCase):
    """无 T1 系数时三情景同值是政策敏感性工具的预期状态，不得硬失败；
    存在 T1 系数却仍同值才必须报错（与 run_forecast.py 同语义）。"""

    def setUp(self):
        self.patches = [
            mock.patch.object(run_province, "run", return_value=None),
            mock.patch.object(run_province, "assert_scenarios_distinct",
                              side_effect=RuntimeError("三情景省层产物内容完全相同")),
            mock.patch.object(run_province, "scenario_digests",
                              return_value={s: "same" for s in ("base", "bull", "bear")}),
            mock.patch.object(run_province, "load_events",
                              return_value=pd.DataFrame([{"event_id": "e"}])),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def test_no_t1_does_not_raise(self):
        with mock.patch.object(run_province, "is_reviewed",
                               return_value=pd.Series([False])):
            digests = run_province.main()
        self.assertEqual(set(digests.values()), {"same"})

    def test_verified_t1_still_raises(self):
        with mock.patch.object(run_province, "is_reviewed",
                               return_value=pd.Series([True])):
            with self.assertRaises(RuntimeError):
                run_province.main()


class OutputIdentityGateTests(unittest.TestCase):
    """分省加总≠全国、省内结构≠省总量时，不落盘并报错。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        pd.DataFrame({"total_p50": [100.0]}, index=["2026-11"]).to_csv(
            self.out / "forecast_base.csv", index_label="ym")

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, province_total, each_share):
        hist = pd.DataFrame({"total": [100.0, 100.0]}, index=["2026-09", "2026-10"])
        result = pd.DataFrame({"ym": ["2026-11"], "province": ["A"],
                               "total": [province_total]})
        struct = pd.DataFrame({"bev": [each_share], "phev": [each_share],
                               "hev": [each_share], "ice": [each_share]},
                              index=["A"])
        with mock.patch.object(run_province, "OUT", str(self.out)), \
                mock.patch.object(run_province, "load_wide", return_value=hist), \
                mock.patch.object(run_province, "load_province_wide", return_value=hist), \
                mock.patch.object(run_province, "share_history", return_value=None), \
                mock.patch.object(run_province, "forecast_provinces",
                                  return_value=result), \
                mock.patch.object(run_province, "routing_enabled", return_value=False), \
                mock.patch.object(run_province, "province_structure",
                                  return_value=struct):
            return run_province.run("base")

    def test_province_sum_must_match_national(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._run(90.0, 0.25)
        self.assertIn("分省加总与全国不一致", str(ctx.exception))
        self.assertFalse((self.out / "province_forecast_base.csv").exists())

    def test_structure_sum_must_match_province_total(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._run(100.0, 0.30)  # 四类合计 1.20，超出容差
        self.assertIn("省内动力结构之和与省总量不一致", str(ctx.exception))
        self.assertFalse((self.out / "province_forecast_base.csv").exists())

    def test_identity_holding_writes_output(self):
        self._run(100.0, 0.25)
        self.assertTrue((self.out / "province_forecast_base.csv").exists())


class RoutingHistoryIdentityGateTests(unittest.TestCase):
    """四类合计与省总量不一致时，拒绝启用路由。"""

    @staticmethod
    def _fake(total_value):
        months = ["2026-09", "2026-10"]
        provinces = ["A"]
        frames = {pt: pd.DataFrame([[10.0], [10.0]], index=months, columns=provinces)
                  for pt in routing.PTS}
        total = pd.DataFrame([[total_value], [total_value]],
                             index=months, columns=provinces)
        # 四类口径下生产取 phev_incl_erev 合并列（插混含增程）
        incl = pd.DataFrame([[10.0], [10.0]], index=months, columns=provinces)
        return {"months": months, "provinces": provinces, "frames": frames,
                "phev_incl_erev": incl}, total

    def _load(self, total_value):
        data, total = self._fake(total_value)
        with mock.patch.object(routing.five_class, "load_local", return_value=data), \
                mock.patch.object(routing, "load_province_wide", return_value=total):
            return routing._load_history()

    def test_mismatch_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self._load(41.0)  # 四类合计 40 ≠ 41
        self.assertIn("四类合计与省总量不一致", str(ctx.exception))

    def test_match_accepted(self):
        months, provinces, frames = self._load(40.0)
        self.assertEqual(months, ["2026-09", "2026-10"])
        self.assertEqual(provinces, ["A"])
        self.assertEqual(set(frames), set(routing.PTS))


class BannerGateTests(unittest.TestCase):
    """空窗状态不得因状态文件过期而被清掉；T1 计数来自台账本身。"""

    def setUp(self):
        # STATE_PATH 是定义时默认参数，必须替换读写函数，避免写生产 config/evidence_state.json
        self.state = {"t1_empty_since": None}
        self.patch_read = mock.patch.object(
            ev, "_read_state", side_effect=lambda path=None: dict(self.state))
        self.patch_read.start()
        self.patch_write = mock.patch.object(
            ev, "_write_state",
            side_effect=lambda state, path=None: self.state.update(state))
        self.patch_write.start()
        self.patch_t1 = mock.patch.object(ev, "t1_row_count", return_value=0)
        self.patch_t1.start()

    def tearDown(self):
        self.patch_t1.stop()
        self.patch_write.stop()
        self.patch_read.stop()

    def test_stale_cleared_state_reappears_when_no_t1(self):
        banner = ev.compute_banner(dt.date(2026, 12, 1))
        self.assertTrue(banner["visible"])
        self.assertEqual(banner["since"], "2026-12-01")
        self.assertEqual(banner["severity"], "notice")


class T1CounterTests(unittest.TestCase):
    """T1 计数直接读台账，注释行不算、大小写与空格归一。"""

    def test_t1_row_count_reads_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "events.csv")
            with open(path, "w", encoding="utf-8-sig", newline="") as stream:
                stream.write("# 自动生成，勿手改\n")
                stream.write("event_id,evidence_tier\na,T1\nb,T2\nc,t1 \n")
            self.assertEqual(ev.t1_row_count(path), 2)


class StructuralH12LabelTests(unittest.TestCase):
    """排量段/系别两套结构产物：h12 必须标 seasonal 基线 + 警示，且数值等于 h1 naive。"""

    FILES = [
        TASK / "CHRONOS-013" / "outputs" / "province_forecast_displacement_share.csv",
        TASK / "CHRONOS-014" / "outputs" / "province_forecast_series_share.csv",
    ]

    def test_h12_marked_and_equal_to_h1(self):
        for path in self.FILES:
            with self.subTest(file=path.name):
                df = pd.read_csv(path, encoding="utf-8-sig")
                h12 = df[df["h"] == 12]
                self.assertFalse(h12.empty)
                self.assertTrue((h12["baseline_used"] == "seasonal").all())
                self.assertTrue(h12["h12_caveat"].astype(str).str.contains("h1 naive").all())
                self.assertTrue((h12["window_used"] == "full58").all())
                self.assertTrue((df[df["h"] != 12]["h12_caveat"].fillna("") == "").all())
                key = "bin" if "bin" in df.columns else "series"
                h1 = df[df["h"] == 1][["province", key, "origin_ym", "share_forecast"]]
                merged = h12[["province", key, "origin_ym", "share_forecast"]].merge(
                    h1, on=["province", key, "origin_ym"], suffixes=("_h12", "_h1"))
                self.assertFalse(merged.empty)
                diff = (merged["share_forecast_h12"] - merged["share_forecast_h1"]).abs().max()
                self.assertLess(float(diff), 1e-9)


class FourClassH12RouteTests(unittest.TestCase):
    """四类 496 格的 h12 走路由模型，不落入结构 naive；增程已并入插混。"""

    def test_h12_routes_are_model_based(self):
        self.assertEqual(routing.route_of("ice", 12), "share")
        self.assertEqual(routing.route_of("bev", 12), "abs")
        self.assertEqual(routing.route_of("hev", 12), "abs")
        self.assertEqual(routing.route_of("phev", 12), "abs")
        with self.assertRaises(ValueError):
            routing.route_of("erev", 12)  # 四类口径不再单列增程
        self.assertEqual(routing.window_of("ice", 12, False), routing.SHORT_WINDOW)
        self.assertEqual(routing.window_of("bev", 12, False), routing.HISTORY_MONTHS)


if __name__ == "__main__":
    unittest.main()
