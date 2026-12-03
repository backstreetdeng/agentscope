# -*- coding: utf-8 -*-
"""scripts/pre_delivery_check.py 的正反例单测（不连业务库）。"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "pre_delivery_check", ROOT / "scripts" / "pre_delivery_check.py"
)
pdc = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
sys.modules["pre_delivery_check"] = pdc
_SPEC.loader.exec_module(pdc)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class _TempProject(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class ConsumerCheckTests(_TempProject):
    def test_table_referenced_passes(self):
        _write(self.root / "app.py", "cur.execute('SELECT * FROM public.demo_table')\n")
        result = pdc.check_consumers(["public.demo_table"], root=self.root)
        self.assertEqual(result.status, pdc.PASS)
        self.assertIn("app.py:1", "".join(result.details))

    def test_table_not_referenced_fails(self):
        _write(self.root / "app.py", "print('hello')\n")
        result = pdc.check_consumers(["public.demo_table"], root=self.root)
        self.assertEqual(result.status, pdc.FAIL)
        self.assertIn("0 处引用", "".join(result.details))

    def test_variable_named_like_table_is_not_a_consumer(self):
        _write(self.root / "tools" / "local.py", "chunks = []\n")
        result = pdc.check_consumers(["public.chunks"], root=self.root)
        self.assertEqual(result.status, pdc.FAIL)

    def test_file_reference_passes(self):
        _write(self.root / "outputs" / "demo.csv", "a,b\n1,2\n")
        _write(self.root / "tools" / "reader.py", "open('outputs/demo.csv').read()\n")
        result = pdc.check_consumers(["outputs/demo.csv"], root=self.root)
        self.assertEqual(result.status, pdc.PASS)
        self.assertIn("tools/reader.py:1", "".join(result.details))

    def test_missing_args_skip(self):
        result = pdc.check_consumers([], root=self.root)
        self.assertEqual(result.status, pdc.SKIP)


class DistinctCheckTests(_TempProject):
    def test_identical_files_fail(self):
        _write(self.root / "a.csv", "x\n1\n")
        _write(self.root / "b.csv", "x\n1\n")
        _write(self.root / "c.csv", "x\n1\n")
        result = pdc.check_distinct(["a.csv", "b.csv", "c.csv"], root=self.root)
        self.assertEqual(result.status, pdc.FAIL)
        self.assertIn("SHA256 相同", "".join(result.details))

    def test_different_files_pass(self):
        _write(self.root / "base.csv", "x\n1\n")
        _write(self.root / "bear.csv", "x\n2\n")
        result = pdc.check_distinct(["base.csv", "bear.csv"], root=self.root)
        self.assertEqual(result.status, pdc.PASS)
        self.assertIn("不同哈希", "".join(result.details))

    def test_missing_file_fails(self):
        _write(self.root / "base.csv", "x\n1\n")
        result = pdc.check_distinct(["base.csv", "nope.csv"], root=self.root)
        self.assertEqual(result.status, pdc.FAIL)

    def test_single_path_skips(self):
        _write(self.root / "base.csv", "x\n1\n")
        result = pdc.check_distinct(["base.csv"], root=self.root)
        self.assertEqual(result.status, pdc.SKIP)


class DepsCheckTests(_TempProject):
    def test_path_inside_project_passes(self):
        target = self.root / "tools" / "x.py"
        _write(target, "print(1)\n")
        script = _write(self.root / "scripts" / "run.py", f"DATA = r'{target}'\n")
        result = pdc.check_deps(str(script), root=self.root)
        self.assertEqual(result.status, pdc.PASS)

    def test_path_outside_project_fails_with_location(self):
        script = _write(
            self.root / "scripts" / "run.py",
            "DATA = r'C:\\Users\\someone\\Desktop\\raw.xlsx'\n",
        )
        result = pdc.check_deps(str(script), root=self.root)
        self.assertEqual(result.status, pdc.FAIL)
        joined = "".join(result.details)
        self.assertIn("C:\\Users\\someone\\Desktop\\raw.xlsx", joined)
        self.assertIn("第1行", joined)

    def test_whitelist_allows_outside_path(self):
        script = _write(
            self.root / "scripts" / "run.py",
            "PY = r'C:\\Python\\python.exe'\n",
        )
        result = pdc.check_deps(str(script), root=self.root, allow=["C:\\Python\\"])
        self.assertEqual(result.status, pdc.PASS)

    def test_no_absolute_path_passes(self):
        script = _write(self.root / "scripts" / "run.py", "DATA = 'data/x.csv'\n")
        result = pdc.check_deps(str(script), root=self.root)
        self.assertEqual(result.status, pdc.PASS)

    def test_relative_parent_interpreter_is_not_unc(self):
        script = _write(
            self.root / "scripts" / "run.py",
            "PYTHON = r'..\\\\Scripts\\\\python.exe'\n",
        )
        result = pdc.check_deps(str(script), root=self.root)
        self.assertEqual(result.status, pdc.PASS)


class LabelCheckTests(unittest.TestCase):
    @staticmethod
    def _probe(cards, actual_month="2026-05", actual_rows=100, month_column="sales_month"):
        def call(table, month_column_arg):
            return {
                "connected": True,
                "error": None,
                "cards": cards,
                "table_exists": True,
                "actual_month": actual_month,
                "actual_rows": actual_rows,
                "month_column": month_column_arg or month_column,
            }
        return call

    def test_consistent_passes(self):
        cards = [{"card_id": "c1", "status": "active", "caliber": "上险口径", "latest_data_month": "2026-05"}]
        result = pdc.check_labels("public.t", expect_caliber="上险", expect_month="2026-05",
                                  probe=self._probe(cards))
        self.assertEqual(result.status, pdc.PASS)

    def test_caliber_mismatch_fails_with_reason(self):
        cards = [{"card_id": "c1", "status": "active", "caliber": "乘用车零售口径", "latest_data_month": "2026-05"}]
        result = pdc.check_labels("public.t", expect_caliber="上险",
                                  probe=self._probe(cards))
        self.assertEqual(result.status, pdc.FAIL)
        self.assertIn("登记口径不含期望值", "".join(result.details))

    def test_month_mismatch_fails(self):
        cards = [{"card_id": "c1", "status": "active", "caliber": "上险口径", "latest_data_month": "2026-05"}]
        result = pdc.check_labels("public.t", expect_month="2026-06",
                                  probe=self._probe(cards, actual_month="2026-05"))
        self.assertEqual(result.status, pdc.FAIL)
        self.assertIn("实际最新月", "".join(result.details))

    def test_card_latest_month_differs_from_table_fails(self):
        cards = [{"card_id": "c1", "status": "active", "caliber": "上险口径", "latest_data_month": "2026-04"}]
        result = pdc.check_labels("public.t", probe=self._probe(cards, actual_month="2026-05"))
        self.assertEqual(result.status, pdc.FAIL)
        self.assertIn("卡片登记最新月", "".join(result.details))

    def test_no_card_fails(self):
        result = pdc.check_labels("public.t", probe=self._probe([]))
        self.assertEqual(result.status, pdc.FAIL)
        self.assertIn("没有这张表的登记", "".join(result.details))

    def test_db_unavailable_skips(self):
        def probe(table, month_column):
            return {"connected": False, "error": "数据库不可用：OperationalError"}
        result = pdc.check_labels("public.t", probe=probe)
        self.assertEqual(result.status, pdc.SKIP)

    def test_non_postgres_table_skips(self):
        result = pdc.check_labels("forecast-engine/db/market.db#indicators")
        self.assertEqual(result.status, pdc.SKIP)

    def test_missing_args_skip(self):
        result = pdc.check_labels("")
        self.assertEqual(result.status, pdc.SKIP)


class AttributionCheckTests(_TempProject):
    def test_attribution_without_citation_fails(self):
        _write(self.root / "docs" / "note.md", "处置（按用户指示：以 419 为对外口径）\n")
        result = pdc.check_attribution(["docs/*.md"], root=self.root)
        self.assertEqual(result.status, pdc.FAIL)
        joined = "".join(result.details)
        self.assertIn("docs/note.md:1", joined)

    def test_attribution_with_timestamp_passes(self):
        _write(self.root / "docs" / "note.md", "用户要求（2026-11-30 对话）：保留原表。\n")
        result = pdc.check_attribution(["docs/*.md"], root=self.root)
        self.assertEqual(result.status, pdc.PASS)

    def test_attribution_with_link_passes(self):
        _write(self.root / "docs" / "note.md", "用户指定见 https://example.com/msg/1\n")
        result = pdc.check_attribution(["docs/*.md"], root=self.root)
        self.assertEqual(result.status, pdc.PASS)

    def test_no_attribution_phrase_passes(self):
        _write(self.root / "docs" / "note.md", "执行方设定：窗口取 12 个月，理由是样本量。\n")
        result = pdc.check_attribution(["docs/*.md"], root=self.root)
        self.assertEqual(result.status, pdc.PASS)

    def test_missing_glob_skips(self):
        result = pdc.check_attribution(["docs/*.md"], root=self.root)
        self.assertEqual(result.status, pdc.SKIP)


class CliTests(unittest.TestCase):
    def _run(self, argv):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = pdc.main(argv)
        return code, buffer.getvalue()

    def test_no_args_prints_usage_and_exits_zero(self):
        code, output = self._run([])
        self.assertEqual(code, 0)
        self.assertIn("用法", output)

    def test_missing_subcommand_args_skip_without_error(self):
        code, output = self._run(["distinct"])
        self.assertEqual(code, 0)
        self.assertIn("[SKIP]", output)

    def test_all_without_config_skips(self):
        code, output = self._run(["all"])
        self.assertEqual(code, 0)
        self.assertIn("SKIP", output)

    def test_all_with_empty_config_returns_five_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "cfg.json"
            config.write_text("{}", encoding="utf-8")
            results = pdc.run_all(str(config), root=Path(tmp))
        self.assertEqual(len(results), 5)
        self.assertTrue(all(item.status == pdc.SKIP for item in results))

    def test_all_flag_via_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "cfg.json"
            config.write_text("{}", encoding="utf-8")
            code, output = self._run(["--all", "--config", str(config)])
        self.assertEqual(code, 0)
        self.assertIn("交付前自查结论", output)


if __name__ == "__main__":
    unittest.main()
