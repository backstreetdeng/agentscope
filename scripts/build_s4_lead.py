#!/usr/bin/env python
"""S4 结论层 CLI：可比性三档标签、归因五标签、业务建议（0 模型调用、0 联网）。

通常由 ``scripts/run_benchmark_offline.py`` 在生成 ``lead-matrix.json`` 之后自动调用；
本脚本用于单独重算或验收。

用法：
    ..\\Scripts\\python.exe -B scripts/build_s4_lead.py --run <RUN>
    ..\\Scripts\\python.exe -B scripts/build_s4_lead.py --run <RUN> --verify

输入（只读）：``benchmark-matrix.json``、``lead-matrix.json``、``price-receipts.json``、``thresholds.json``。
输出：``comparability.json``、``attribution.json``、``recommendations.json``。
``--verify`` 只做断言，不写文件；任一断言不过退出码 1。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_RUN = (ROOT / "outputs/competitor-capability-upgrade/"
               "20261211-multibrand-rebaseline/run-20261212-01")


def _load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def main() -> int:
    parser = argparse.ArgumentParser(description="S4 结论层：可比性/归因/建议")
    parser.add_argument("--run", default=str(DEFAULT_RUN))
    parser.add_argument("--matrix", default="")
    parser.add_argument("--lead-matrix", default="")
    parser.add_argument("--price-receipts", default="")
    parser.add_argument("--thresholds", default="")
    parser.add_argument("--verify", action="store_true", help="只验收，不写产物")
    args = parser.parse_args()

    from utils.benchmark_s4 import verify_run, write_s4

    run = Path(args.run)
    matrix = _load(Path(args.matrix) if args.matrix else run / "benchmark-matrix.json")
    lead = _load(Path(args.lead_matrix) if args.lead_matrix else run / "lead-matrix.json")
    price = _load(Path(args.price_receipts) if args.price_receipts else run / "price-receipts.json")
    thresholds = _load(Path(args.thresholds) if args.thresholds else run / "thresholds.json")

    if not args.verify:
        summary = write_s4(run, matrix=matrix, thresholds=thresholds, price=price, lead=lead)
        print(json.dumps(summary, ensure_ascii=False, indent=2))

    issues = verify_run(run, lead=lead)
    if issues:
        print("S4 验收未通过：")
        for issue in issues:
            print(" - " + issue)
        return 1
    print(f"S4 验收通过：{run}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
