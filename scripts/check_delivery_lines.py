#!/usr/bin/env python
"""交付线门禁：读取 thresholds.json 与计数器 JSON，三条硬线任一不足即退出 1。

用法：
    python -B scripts/check_delivery_lines.py --counts <baseline-lines.json> --thresholds <thresholds.json>

只读；不修改报告、不写库、不联网。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--counts", required=True)
    ap.add_argument("--thresholds", required=True)
    args = ap.parse_args()

    counts = json.loads(Path(args.counts).read_text(encoding="utf-8"))
    limits = json.loads(Path(args.thresholds).read_text(encoding="utf-8"))["targets"]

    actual = {
        "J": counts["judgments"]["qualified"],
        "S": counts["sources"]["qualified"],
        "F": max(counts["figures"]["html_figures"], counts["figures"]["md_images"]),
    }
    targets = {"J": limits["judgments"], "S": limits["sources"], "F": limits["figures"]}
    failed = {k: (actual[k], targets[k]) for k in actual if actual[k] < targets[k]}

    print(f"actual={actual} targets={targets}")
    if failed:
        for k, (got, need) in failed.items():
            print(f"FAIL {k}: {got} < {need}")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
