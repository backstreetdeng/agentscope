# -*- coding: utf-8 -*-
"""深度调研防退化 golden set（MKT-003 / M1，2026-12-11）。

三道代表题（单实体 DB 题、两车对比题、开放研判题）× 六条断言：
  G-1 引用闭环      —— 复用 validate_research_report_full（虚构引用/空引用）
  G-2 实体不替换    —— 复用 validate_research_report_full(required_entities)
  G-3 口径冲突有处理 —— detect_metric_conflicts 非空时，报告必须并列两值
  G-4 数值自洽      —— audit_numeric_claims.inconsistent 为空
  G-5 取证盘点完整  —— 「取证盘点（分层记账）」含 KB/DB/联网三行（锚定 build_inventory_section 口径）
  G-6 结构章节齐全  —— required_sections 全部存在且非空（取证盘点由 G-5 单独负责）

防退化设计：每题一份合格样本 + 六个逐项破坏样本；破坏样本必须只触发对应断言，
其余五条仍通过。任何检查被判据放宽（例如删掉某条拦截、把硬伤降级），对应破坏
样本会失去拦截力，测试即变红。

只依赖 tests/ 与 tests/fixtures/，不改生产代码。
"""
import json
import re
import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from utils.research_report_validation import validate_research_report_full  # noqa: E402
from utils.research_numeric_audit import audit_numeric_claims  # noqa: E402
from utils.deep_research_engine import (  # noqa: E402
    build_inventory_section,
    detect_metric_conflicts,
)

FIX = Path(__file__).resolve().parent / "fixtures" / "deep_research_golden"
MANIFEST = json.loads((FIX / "manifest.json").read_text(encoding="utf-8-sig"))
SCENARIOS = MANIFEST["scenarios"]
for _scn in SCENARIOS:
    _scn["report"] = (FIX / _scn["report_file"]).read_text(encoding="utf-8-sig")

CHECK_IDS = ["G-1", "G-2", "G-3", "G-4", "G-5", "G-6"]
_HEADING_RE = re.compile(r"^#{1,6}\s+(.*)$")


def _section_body(text: str, needle: str) -> str:
    """返回标题含 needle 的小节正文（到下一个标题为止）；不存在返回空串。"""
    collecting = False
    buf: list[str] = []
    for line in (text or "").splitlines():
        match = _HEADING_RE.match(line)
        if match:
            if collecting:
                break
            if needle in match.group(1):
                collecting = True
            continue
        if collecting:
            buf.append(line)
    return "\n".join(buf)


def _drop_section(text: str, needle: str) -> str:
    """删除标题含 needle 的整个小节（含标题行），其余原样保留。"""
    out: list[str] = []
    dropping = False
    for line in (text or "").splitlines():
        match = _HEADING_RE.match(line)
        if match:
            dropping = needle in match.group(1)
            if dropping:
                continue
        if not dropping:
            out.append(line)
    return "\n".join(out)


def _mutate(report: str, spec: dict) -> str:
    op = str(spec.get("op") or "")
    if op == "replace":
        return report.replace(str(spec["old"]), str(spec["new"]))
    if op == "drop_section":
        return _drop_section(report, str(spec["heading"]))
    raise ValueError(f"未知破坏算子：{spec}")


def _check_g1(report: str, scn: dict) -> bool:
    failures, _ = validate_research_report_full(report, None, scn.get("required_entities") or [])
    return not any(("虚构引用" in item) or ("空引用" in item) for item in failures)


def _check_g2(report: str, scn: dict) -> bool:
    failures, _ = validate_research_report_full(report, None, scn.get("required_entities") or [])
    return not any("实体不符" in item for item in failures)


def _check_g3(report: str, scn: dict) -> bool:
    for conflict in detect_metric_conflicts(scn.get("sources") or []):
        values = {f"{float(entry.get('raw_value')):g}" for entry in conflict.get("entries") or []}
        if len(values) < 2:
            continue
        if any(value not in report for value in values):
            return False
    return True


def _check_g4(report: str, scn: dict) -> bool:
    audit = audit_numeric_claims(report, scn.get("notes") or "", scn.get("sources") or [])
    return int(audit.get("count") or 0) == 0


def _check_g5(report: str, scn: dict) -> bool:
    body = _section_body(report, "取证盘点（分层记账）")
    if not body.strip():
        return False
    return all(token in body for token in ("知识库层", "数据库层", "联网层", "检索词", "调用", "命中"))


def _check_g6(report: str, scn: dict) -> bool:
    for required in scn.get("required_sections") or []:
        if not _section_body(report, required).strip():
            return False
    return True


CHECKS = {"G-1": _check_g1, "G-2": _check_g2, "G-3": _check_g3,
          "G-4": _check_g4, "G-5": _check_g5, "G-6": _check_g6}


class GoldenGoodTest(unittest.TestCase):
    """合格样本：六条断言全部通过。"""


class GoldenBreakTest(unittest.TestCase):
    """破坏样本：只触发对应断言，其余五条仍通过（防止判据被放宽）。"""


class ManifestTest(unittest.TestCase):
    def test_three_scenarios_loaded(self):
        self.assertEqual(len(SCENARIOS), 3)
        self.assertEqual({item["id"] for item in SCENARIOS},
                         {"quick_fact_db", "comparison_two_car", "report_open"})

    def test_inventory_production_lines(self):
        md = build_inventory_section(
            db_info={"queries": ["db-q"], "status": "ok"},
            kb_info={"queries": ["kb-q"]},
            layer_stats={"kb": {"calls": 1, "hits": 1},
                         "db": {"calls": 1, "hits": 1},
                         "web": {"calls": 1, "hits": 2}},
        )
        for token in ("知识库层", "数据库层", "联网层", "检索词", "调用", "命中"):
            self.assertIn(token, md)


def _make_good(scn: dict):
    def test(self):
        for cid in CHECK_IDS:
            self.assertTrue(CHECKS[cid](scn["report"], scn),
                            f"{scn['id']} 合格样本 {cid} 应通过")
    return test


def _make_break(scn: dict, cid: str):
    def test(self):
        mutated = _mutate(scn["report"], scn["breaks"][cid])
        results = {key: CHECKS[key](mutated, scn) for key in CHECK_IDS}
        self.assertFalse(results[cid], f"{scn['id']} 破坏 {cid} 必须被拦截")
        collateral = [key for key, ok in results.items() if key != cid and not ok]
        self.assertEqual(collateral, [],
                         f"{scn['id']} 破坏 {cid} 误伤其它断言：{collateral}")
    return test


for _scn in SCENARIOS:
    setattr(GoldenGoodTest, f"test_good_{_scn['id']}", _make_good(_scn))
    for _cid in CHECK_IDS:
        setattr(GoldenBreakTest, f"test_break_{_scn['id']}_{_cid.replace('-', '_')}",
                _make_break(_scn, _cid))


if __name__ == "__main__":
    unittest.main(verbosity=2)
