#!/usr/bin/env python
"""固定回归集一键运行器（Harness P2-T1/T2）。

用法（项目根）：
    ..\\Scripts\\python.exe -B scripts/run_benchmark_regression.py --out runtime/benchmark-regression/<ts>
    ..\\Scripts\\python.exe -B scripts/run_benchmark_regression.py --case run-20261213-wave3 --out <dir>
    ..\\Scripts\\python.exe -B scripts/run_benchmark_regression.py --out <dir> --freeze

0 DB / 0 联网 / 0 花费：逐例调用 ``scripts/run_benchmark_offline.py`` 重放已落盘
fixture，再按 run 目录产物汇总记分板。判据与阈值一概不在本脚本内定义。

退出码：0 全部 case 重放成功（--freeze 时只要求能落盘）；1 有 case 失败或比对不通过。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUT = ROOT / "runtime" / "benchmark-regression"


def main() -> int:
    from utils.benchmark_regression import (
        RESULT_FILENAME,
        freeze_set,
        load_set,
        run_set,
    )

    parser = argparse.ArgumentParser(description="竞品对标固定回归集（离线）")
    parser.add_argument("--set", dest="set_path", default="", help="回归集文件（默认项目冻结件）")
    parser.add_argument("--out", required=True, help="本次回归输出根目录")
    parser.add_argument("--case", default="", help="只跑指定 case id（调试用）")
    parser.add_argument("--freeze", action="store_true", help="用本次结果重写冻结回归集")
    args = parser.parse_args()

    data = load_set(args.set_path or None)
    if args.case:
        selected = [case for case in data["cases"] if str(case["id"]) == args.case]
        if not selected:
            raise SystemExit(f"回归集无此 case：{args.case}")
        data = dict(data, cases=selected)

    result = run_set(data, args.out)
    failed = [item["id"] for item in result["cases"] if item["exit_code"] != 0]
    for item in result["cases"]:
        print(
            f"[{'PASS' if item['exit_code'] == 0 else 'FAIL'}] {item['id']} "
            f"exit={item['exit_code']} {item['elapsed_seconds']}s "
            f"J={item['coverage']['judgments']} S={item['coverage']['sources']} "
            f"F={item['coverage']['figures']} 非空白={item['coverage']['nonspace']} "
            f"阻断={sum(item['blocked'].values())} milestone={item['milestone_passed']}"
        )
    print(f"回归结果：{Path(args.out) / RESULT_FILENAME}")
    if args.freeze:
        path = freeze_set(result)
        print(f"已重冻结回归集：{path}")
    print(f"REGRESSION {'PASS' if not failed else 'FAIL'}  {len(result['cases'])} 例")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
