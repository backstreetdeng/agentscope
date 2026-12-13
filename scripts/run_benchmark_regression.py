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
        ELAPSED_WARN_SECONDS,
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
    parser.add_argument("--assert-baseline", action="store_true",
                        help="与冻结基线逐项比对，有回归项则退出码 1")
    parser.add_argument("--baseline-result", default="",
                        help="只比对已落盘的 regression-result.json，不重跑")
    parser.add_argument("--changed-files", default="",
                        help="逗号分隔的改动路径：按映射只跑必跑用例（空=全量）")
    parser.add_argument("--changed-staged", action="store_true",
                        help="用 git diff --name-only HEAD 取改动路径（合并前门禁）")
    args = parser.parse_args()

    data = load_set(args.set_path or None)
    triggered = args.changed_staged or bool(args.changed_files)
    if triggered:
        from utils.benchmark_regression import git_changed_files, select_cases

        changed = ([item.strip() for item in args.changed_files.split(",") if item.strip()]
                   if args.changed_files else git_changed_files())
        trigger = select_cases(changed, data)
        (Path(args.out)).mkdir(parents=True, exist_ok=True)
        (Path(args.out) / "regression-trigger.json").write_text(
            json.dumps({"changed_files": changed, **trigger}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print(f"改动 {len(changed)} 个路径 → {trigger['reason']}；规则：{trigger['matched_rules']}")
        if not trigger["case_ids"]:
            print("REGRESSION SKIP  本次改动不需回归")
            return 0
        keep = set(trigger["case_ids"])
        data = dict(data, cases=[c for c in data["cases"] if str(c["id"]) in keep])
    if args.case:
        selected = [case for case in data["cases"] if str(case["id"]) == args.case]
        if not selected:
            raise SystemExit(f"回归集无此 case：{args.case}")
        data = dict(data, cases=selected)

    if args.baseline_result:
        path = Path(args.baseline_result)
        if not path.is_file():
            raise SystemExit(f"结果文件不存在：{path}")
        result = json.loads(path.read_text(encoding="utf-8-sig"))
        ran = False
    else:
        result = run_set(data, args.out)
        ran = True
    failed = [item["id"] for item in result["cases"] if item["exit_code"] != 0]
    for item in result["cases"]:
        print(
            f"[{'PASS' if item['exit_code'] == 0 else 'FAIL'}] {item['id']} "
            f"exit={item['exit_code']} {item['elapsed_seconds']}s "
            f"J={item['coverage']['judgments']} S={item['coverage']['sources']} "
            f"F={item['coverage']['figures']} 非空白={item['coverage']['nonspace']} "
            f"阻断={sum(item['blocked'].values())} milestone={item['milestone_passed']}"
        )
    if ran:
        print(f"回归结果：{Path(args.out) / RESULT_FILENAME}")
    else:
        print(f"比对来源：{args.baseline_result}（未重跑）")
    if args.freeze:
        path = freeze_set(result)
        print(f"已重冻结回归集：{path}")
    exit_code = 0 if not failed else 1
    if args.assert_baseline or triggered:
        from utils.benchmark_regression import compare_result_to_baseline

        compare = compare_result_to_baseline(result, data)
        compare_root = Path(args.baseline_result).parent if args.baseline_result else Path(args.out)
        compare_root.mkdir(parents=True, exist_ok=True)
        compare_path = compare_root / "regression-compare.json"
        compare_path.write_text(
            json.dumps(compare, ensure_ascii=False, indent=2), encoding="utf-8")
        for item in compare["regressions"]:
            print(f"[REGRESSION] {item['case']} {item['field']} "
                  f"{item['expected']} → {item['actual']}")
        for item in compare["improvements"]:
            print(f"[IMPROVED] {item['case']} {item['field']} "
                  f"{item['expected']} → {item['actual']}")
        slow = [item["id"] for item in compare["cases"] if item["elapsed_warning"]]
        if slow:
            print(f"[WARN] 单例耗时超过 {ELAPSED_WARN_SECONDS}s：{slow}")
        print(f"基线比对：{compare_path}（{len(compare['regressions'])} 项回归）")
        if not compare["passed"]:
            exit_code = 1
    print(f"REGRESSION {'PASS' if exit_code == 0 else 'FAIL'}  {len(result['cases'])} 例")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
