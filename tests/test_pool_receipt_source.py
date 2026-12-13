"""Harness P2-T4：池与价格回执必须同源（红→绿）。

判据（用户 2026-12-14）：报告要用的车型集合必须等于价格回执里的车型集合；
不一致直接报错并写明缺哪台、多哪台、各自来源路径；不许静默回落默认池；
run 目录有 pool.json 但 fixtures 没带时给可执行提示，不继续跑。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from utils import pool_spec as ps


def _pool(tmp: Path, models: list[str]) -> ps.Pool:
    path = tmp / "pool.json"
    payload = {
        "target": {"name": models[0], "car_id": "1"},
        "competitors": [{"name": name, "car_id": str(index + 2)}
                        for index, name in enumerate(models[1:])],
    }
    import json

    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return ps.load_pool(path)


class PoolReceiptMismatchTests(unittest.TestCase):
    def test_pool_a_receipts_b_raises_with_both_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pool = _pool(root, ["Ray7", "银河TT", "长安启源A06", "日产N7"])
            receipts = {"models": {name: {} for name in ("Ray7", "海狮06", "宋Ultra", "小鹏MONA L03")}}
            with self.assertRaises(ps.PoolReceiptMismatch) as ctx:
                ps.assert_pool_matches_receipts(
                    pool, receipts,
                    receipts_path=str(root / "price-receipts.json"),
                    run_dir=str(root),
                )
            message = str(ctx.exception)
            self.assertIn("不同源", message)
            self.assertIn("银河TT", message)          # 回执缺的车型要写明
            self.assertIn("海狮06", message)          # 回执多出的车型要写明
            self.assertIn(str(root / "pool.json"), message)          # 池的来源路径
            self.assertIn(str(root / "price-receipts.json"), message)  # 回执的来源路径

    def test_default_pool_fallback_is_named_not_silent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            receipts = {"models": {name: {} for name in ("Ray7", "海狮06")}}
            with self.assertRaises(ps.PoolReceiptMismatch) as ctx:
                ps.assert_pool_matches_receipts(
                    ps.DEFAULT_POOL, receipts, receipts_path="x/price-receipts.json")
            self.assertIn("内置默认池", str(ctx.exception))

    def test_same_source_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            names = ["Ray7", "海狮06", "宋Ultra", "小鹏MONA L03"]
            pool = _pool(Path(tmp), names)
            receipts = {"models": {name: {} for name in reversed(names)}}
            ps.assert_pool_matches_receipts(pool, receipts, receipts_path="x/price-receipts.json")


class MissingFixturePoolHintTests(unittest.TestCase):
    def test_hint_when_run_dir_has_pool_but_fixtures_lacks_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run-x"
            fixtures = run / "fixtures"
            fixtures.mkdir(parents=True)
            (run / "pool.json").write_text('{"target": {}, "competitors": []}', encoding="utf-8")
            hint = ps.missing_pool_hint(fixtures)
            self.assertIn(str(run / "pool.json"), hint)
            self.assertIn(str(fixtures / "pool.json"), hint)

    def test_no_hint_when_fixtures_carries_pool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run-x"
            fixtures = run / "fixtures"
            fixtures.mkdir(parents=True)
            (run / "pool.json").write_text("{}", encoding="utf-8")
            (fixtures / "pool.json").write_text("{}", encoding="utf-8")
            self.assertEqual(ps.missing_pool_hint(fixtures), "")

    def test_no_hint_when_no_pool_anywhere(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixtures = Path(tmp) / "run-y"
            fixtures.mkdir()
            self.assertEqual(ps.missing_pool_hint(fixtures), "")


if __name__ == "__main__":
    unittest.main()
