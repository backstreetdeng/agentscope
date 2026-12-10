"""深度调研报告验收规则单测（utils/research_report_validation.py）。

覆盖：正常通过 / 虚构引用 / 缺必需章节 / 空来源与坏引用占位。
纯函数测试，不依赖数据库与网络。
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.research_report_validation import quality_profile, validate_research_report  # noqa: E402


def _report(cites: str = "[cite:1]", sources: str = "1. 工信部公告 — https://www.miit.gov.cn/a（P0，2026-10）") -> str:
    return (
        "# 对比分析报告\n\n"
        "## 结论摘要\n\n"
        f"唐L 续航优于理想 L9{cites}。整体判断为机会，置信度中。\n"
        "唐L 在纯电续航与补能效率两个维度占优；理想 L9 在增程无里程焦虑与空间舒适性上占优。\n"
        "综合判断：家用多场景用户更适配理想 L9，充电条件良好的用户更适配唐L。\n\n"
        "## 对比口径\n\n"
        "对比时点 2026-10，价格均为厂商指导价口径；续航均为 CLTC 工况，不与 WLTC 混算。\n\n"
        "## 分维度对比\n\n"
        "| 维度 | 唐L | 理想 L9 | 来源 | 口径备注 |\n"
        "|---|---|---|---|---|\n"
        "| 纯电续航 | 200km | 180km | [cite:1] | CLTC 申报值 |\n"
        "| 电池能量 | 35.2kWh | 42.8kWh | [cite:1] | 申报值 |\n\n"
        "## 缺口声明\n\n"
        "智驾方案实测数据 [数据不足]；双方交付周期未获取到一致口径来源。\n\n"
        "## 参考来源\n\n"
        f"{sources}\n"
    )


class TestResearchReportValidation(unittest.TestCase):
    def test_valid_report_passes(self):
        self.assertEqual(validate_research_report(_report()), [])

    def test_fabricated_citation_fails(self):
        failures = validate_research_report(_report(cites="[cite:9]"))
        self.assertTrue(any("不存在" in item for item in failures))

    def test_missing_required_sections_fail(self):
        text = _report().replace("## 结论摘要", "").replace("## 参考来源", "## 附录")
        failures = validate_research_report(text)
        self.assertTrue(any("结论摘要" in item for item in failures))
        self.assertTrue(any("参考来源" in item for item in failures))

    def test_empty_sources_and_bad_placeholder_fail(self):
        text = _report(cites="[cite:]", sources="")
        failures = validate_research_report(text)
        self.assertTrue(any("空引用占位" in item for item in failures))
        self.assertTrue(any("参考来源" in item for item in failures))

    def test_source_without_url_fails(self):
        text = _report(sources="1. 工信部公告（P0，2026-10）")
        failures = validate_research_report(text)
        self.assertTrue(any("缺少 URL" in item for item in failures))

    def test_too_short_report_fails(self):
        self.assertTrue(validate_research_report("太短"))

    def test_quality_gate_quant_density_fails(self):
        """质量门：量化数据点不足时必须失败（对标纪律：不允许定性套话撑篇幅）。"""
        text = _report().replace(
            "唐L 续航优于理想 L9[cite:1]。",
            "唐L 续航表现更好[cite:1]，整体产品力更强，市场前景值得长期看好。",
        )
        failures = validate_research_report(text, quality=quality_profile("L2"))
        self.assertTrue(any("量化数据点不足" in item for item in failures))

    def test_quality_gate_passes_with_quantified_report(self):
        """量化密度、引用广度、篇幅达标时质量门放行（阈值显式传入验证门逻辑）。"""
        text = _report().replace(
            "唐L 续航优于理想 L9[cite:1]。",
            "唐L CLTC 纯电续航 200km，峰值充电功率 250kW，售价 21.98 万[cite:1]；"
            "理想 L9 增程版综合续航 1100km，售价 40.98 万[cite:1]。",
        )
        quality = {
            "min_body_chars": 400,
            "min_quant_points": 5,
            "min_distinct_cites": 1,
            "required_extra_sections": (),
        }
        self.assertEqual(validate_research_report(text, quality=quality), [])

    def test_quality_gate_required_extra_section(self):
        """L3 档位要求监测表等分析章节，缺失必须失败。"""
        profile = quality_profile("L3")
        self.assertIn("监测表", profile["required_extra_sections"])
        failures = validate_research_report(_report(), quality=profile)
        self.assertTrue(any("缺少必需分析章节" in item for item in failures))


def _fact_report(sources: str, cites: str = "[cite:1][cite:2]") -> str:
    """quick_fact 快问档样例报告：单指标事实 + 简短正文（≥300 字硬下限）。"""
    detail = (
        "口径说明：月销为行业综合销量口径的月度零售推断值，统计月份 2026-10；"
        "不与批发、交付、上险口径混排，差异原因见数据边界声明。同环比参考："
        "2026-10 单月 9,399 台 [cite:1]，环比增长 4.2%，近 12 个月累计 10.1 万台 [cite:1]，"
        "月均约 8,400 台；价格区间维持厂商指导价 9.98 万-12.98 万 [cite:1]，"
        "近 6 个月无官方调价公告，终端成交价未纳入本条口径。数据边界："
        "本条仅回答单一可核验事实，不展开竞争格局与趋势分析；销量为零售推断口径，"
        "与上险量可能存在 ±5% 以内偏差；如需结构化对比请走标准档深度调研，"
        "并按标准档质量门复核来源广度与篇幅。置信度评估基于权威结构化源单表命中，"
        "未发现与其他来源的数值冲突；若后续引入第二来源且差值超过 5%，"
        "应触发口径冲突复核并在取证概览中记录。"
    )
    return (
        "# 事实核查\n\n"
        "## 结论摘要\n\n"
        f"零跑B10 最新月销 9,399 台（2026-10）{cites}，置信度高。\n\n"
        f"{detail}\n\n"
        "## 参考来源\n\n"
        f"{sources}\n"
    )


class TestQuickFactProfile(unittest.TestCase):
    """快问档分档（用户 2026-12-10 定）：intent=quick_fact ≥2 源且权威源 ≥1。"""

    def test_quick_fact_two_sources_with_authoritative_passes(self):
        profile = quality_profile("L1", "quick_fact")
        self.assertEqual(profile["min_distinct_cites"], 2)
        self.assertEqual(profile["min_authoritative_sources"], 1)
        text = _fact_report(
            "1. 零跑B10 月销量序列 — pg://vectordb/external_data.xl16888_model_sales_monthly?model=零跑B10\n"
            "2. 行业销量数据库 — https://example.com/sales（2026-10）"
        )
        self.assertEqual(validate_research_report(text, quality=profile), [])

    def test_quick_fact_single_source_blocked(self):
        profile = quality_profile("L1", "quick_fact")
        text = _fact_report(
            "1. 零跑B10 月销量序列 — pg://vectordb/external_data.xl16888_model_sales_monthly?model=零跑B10",
            cites="[cite:1]",
        )
        failures = validate_research_report(text, quality=profile)
        self.assertTrue(any("引用来源过少" in item for item in failures))

    def test_quick_fact_requires_authoritative_source(self):
        profile = quality_profile("L1", "quick_fact")
        text = _fact_report(
            "1. 自媒体转载销量帖 — https://blog.example.com/b10\n"
            "2. 论坛讨论帖 — https://forum.example.com/thread"
        )
        failures = validate_research_report(text, quality=profile)
        self.assertTrue(any("权威结构化源" in item for item in failures))

    def test_quick_fact_official_domain_counts_as_authoritative(self):
        profile = quality_profile("L1", "quick_fact")
        text = _fact_report(
            "1. 乘联会零售数据 — https://www.cpcaauto.com/b10\n"
            "2. 行业数据库 — https://data.example.com/sales"
        )
        self.assertEqual(validate_research_report(text, quality=profile), [])

    def test_normal_l1_three_sources_still_blocked(self):
        """普通 L1（非快问）仍要求 4 源，3 源必须拦。"""
        profile = quality_profile("L1")
        self.assertEqual(profile["min_distinct_cites"], 4)
        text = _report(
            cites="[cite:1][cite:2][cite:3]",
            sources=(
                "1. 工信部公告 — https://www.miit.gov.cn/a（P0）\n"
                "2. 中汽协数据 — https://www.caam.org.cn/b（P0）\n"
                "3. 行业库 — pg://vectordb/t"
            ),
        )
        failures = validate_research_report(text, quality=profile)
        self.assertTrue(any("引用来源过少" in item for item in failures))

    def test_l3_four_sources_still_blocked(self):
        """L3 仍要求 5 源，4 源必须拦。"""
        profile = quality_profile("L3")
        self.assertEqual(profile["min_distinct_cites"], 5)
        src = "\n".join(f"{i}. 来源{i} — https://src{i}.example.com/a" for i in range(1, 5))
        text = _report(cites="[cite:1][cite:2][cite:3][cite:4]", sources=src)
        failures = validate_research_report(text, quality=profile)
        self.assertTrue(any("引用来源过少" in item for item in failures))


if __name__ == "__main__":
    unittest.main()
