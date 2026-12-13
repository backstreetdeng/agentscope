# -*- coding: utf-8 -*-
"""构建 S3 波2 矩阵：把「口碑」格从 fixtures 快照换成免费三段真源。

用法（项目根执行）：

    ..\\Scripts\\python.exe -B scripts/build_wave2_reputation.py \
        --base <fixtures>/benchmark-matrix.json \
        --out <run>/benchmark-matrix.json \
        --diff <run>/wave2-diff.json

输入：fixtures 基线矩阵（只读取「口碑」格做对照）。
输出：更新后的矩阵（仍走 ``write_matrix`` 唯一写入口）与逐格 diff JSON。
副作用：只读 146 PostgreSQL（bci.comment_item）与本机 7860 口碑接口；不写库、不联网采集、不调模型。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.benchmark_matrix_writer import write_matrix  # noqa: E402
from utils.benchmark_reputation_live import (  # noqa: E402
    DIMENSION, apply_wave2, build_wave2_diff, probe_all,
)

DEFAULT_BASE = ("outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/"
                "run-20261212-01/fixtures/benchmark-matrix.json")


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=str(ROOT / DEFAULT_BASE))
    parser.add_argument("--out", required=True)
    parser.add_argument("--diff", required=True)
    args = parser.parse_args(argv)

    baseline = _load(Path(args.base))
    models = [str(item.get("name")) for item in baseline.get("models") or [] if item.get("name")]
    probes, plugin = probe_all(models)
    result = apply_wave2(baseline, probes)
    summary = write_matrix(args.out, baseline, canonicalize=False)
    diff = build_wave2_diff(_load(Path(args.base)), result, probes, plugin)
    diff["baseline_matrix"] = str(args.base)
    diff["matrix_write"] = {"manual_backfill": summary.get("manual_backfill")}
    Path(args.diff).write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "dimension": DIMENSION,
        "models": models,
        "replaced": result["replaced"],
        "added": result["added"],
        "plugin": plugin,
        "tiers": {
            "kb": {k: diff["tiers"]["kb"][k] for k in
                   ("queries", "cars_queried", "cars_with_strong_hits", "strong_hits")},
            "bci": {k: diff["tiers"]["bci"][k] for k in
                    ("queries", "cars_matched", "comments", "platforms")},
            "rep": {k: diff["tiers"]["rep"][k] for k in
                    ("queries", "cars_matched", "comments", "sources")},
        },
        "changes": diff["summary"],
        "missing_reasons": diff["missing_reasons"],
        "matrix": str(args.out),
        "diff": str(args.diff),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
