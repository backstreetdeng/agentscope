#!/usr/bin/env python
"""S3 波1：用 146 库真源替换 fixtures 矩阵里的参数与销量格，并落对照 diff。

只读 146 库（``set_session(readonly=True)``），不建表、不改表、不改权限，
不调用大模型、不联网采集。默认不参与任何链路；只有显式执行本脚本才会连库。

用法::

    ..\\Scripts\\python.exe -B scripts/build_live_matrix.py \\
        --base outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261212-01/fixtures/benchmark-matrix.json \\
        --out  outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261213-wave1/benchmark-matrix.json \\
        --diff outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/wave1-diff.json

产物：
- ``--out``   真源矩阵（经 ``utils.benchmark_matrix_writer.write_matrix`` 唯一写入口落盘）
- ``--diff``  fixtures 基线 vs 真源的逐格对照（含变化格数、由有转缺清单、缺失原因分类、命中率）
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.benchmark_live_source import (  # noqa: E402
    apply_wave1,
    build_wave1_diff,
    fetch_wave1,
    rewrite_source_index,
)
from utils.benchmark_matrix_writer import contract_errors, write_matrix  # noqa: E402
from utils.benchmark_validation import validate_matrix  # noqa: E402
from utils.pool_spec import load_pool, pool_argument  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True, help="fixtures 快照矩阵（diff 基线 + 非波1格骨架）")
    parser.add_argument("--out", required=True, help="真源矩阵落盘路径")
    parser.add_argument("--diff", required=True, help="wave1-diff.json 落盘路径")
    parser.add_argument("--period", default="2026-10", help="销量月份（YYYY-MM）")
    pool_argument(parser)
    args = parser.parse_args()

    base_path = Path(args.base)
    baseline = json.loads(base_path.read_text(encoding="utf-8-sig"))
    pool = load_pool(args.pool or None)
    matrix = json.loads(json.dumps(baseline, ensure_ascii=False))

    payload = fetch_wave1(pool, period=args.period)
    summary = apply_wave1(matrix, payload)
    diff = build_wave1_diff(baseline, payload)
    diff["baseline"] = str(base_path)
    diff["live_matrix"] = str(Path(args.out))
    diff["generated_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    write_matrix(out, matrix, canonicalize=False)

    # 来源索引同步换源：索引与矩阵格必须说同一张表，否则报告自相矛盾。
    source_index_path = base_path.parent / "source-index.json"
    source_index_written = ""
    if source_index_path.is_file():
        source_index = json.loads(source_index_path.read_text(encoding="utf-8-sig"))
        source_index = rewrite_source_index(source_index, payload)
        source_index_out = out.parent / "source-index.json"
        source_index_out.write_text(
            json.dumps(source_index, ensure_ascii=False, indent=2), encoding="utf-8")
        source_index_written = str(source_index_out)

    diff_path = Path(args.diff)
    diff_path.parent.mkdir(parents=True, exist_ok=True)
    diff_path.write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")

    contract = contract_errors(matrix)
    validation = validate_matrix(matrix)
    result = {
        "matrix": str(out),
        "diff": str(diff_path),
        "source_index": source_index_written,
        "cells_updated": summary["cells_updated"],
        "cells_added": summary["cells_added"],
        "pairs_updated": summary["pairs_updated"],
        "coverage": diff["coverage"],
        "changes": diff["changes"],
        "missing_reasons": diff["missing_reasons"],
        "contract_errors": contract,
        "validate_matrix": validation,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if (contract or validation) else 0


if __name__ == "__main__":
    raise SystemExit(main())
