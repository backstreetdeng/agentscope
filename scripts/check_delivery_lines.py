#!/usr/bin/env python
"""交付线门禁：三条硬线（J/S/F）任一不足，或款型回填降级，即退出 1。

用法：
    python -B scripts/check_delivery_lines.py --counts <baseline-lines.json> \
        --thresholds <thresholds.json> --matrix <benchmark-matrix.json>

降级判定的档位选择：**直接判失败**，不是提示。
理由：`backfill_degraded` 非空意味着矩阵里本应 confirmed 的款型字段仍是 `na`，
而报告是从同一份矩阵生成的——J/S/F 三条线照样能过。此时给“提示”在自动化里
等于没有提示，历史上“年份规则静默丢数字”就是这么漏过去的。因此一律 fail closed：
- 非空 → FAIL，打印原因/时间/跳过字段/受影响车型；
- 字段缺失 → 同样 FAIL（矩阵没经过唯一写入口，无法证明回填跑过）。

只读；不修改报告、不写库、不联网。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def _backfill_failures(matrix_path: str) -> list[str]:
    payload = json.loads(Path(matrix_path).read_text(encoding="utf-8-sig"))
    if "backfill_degraded" not in payload:
        return ["矩阵未记录 backfill_degraded：未经 utils.benchmark_matrix_writer.write_matrix 落盘，"
                "无法证明款型回填执行过；请用 scripts/backfill_matrix_fields.py --write 重写后再跑门禁"]
    failures: list[str] = []
    for item in payload.get("backfill_degraded") or []:
        failures.append(
            "款型回填降级（{}）：{}；跳过字段：{}；受影响车型：{}；待补格数：{}".format(
                item.get("occurred_at", ""),
                item.get("reason", ""),
                "、".join(item.get("fields") or []) or "—",
                "、".join(item.get("models") or []) or "—",
                item.get("cells_pending", 0),
            )
        )
    return failures


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--counts", required=True)
    ap.add_argument("--thresholds", required=True)
    ap.add_argument("--matrix", required=True, help="用于回填降级判定，必须给出")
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
    for k, (got, need) in failed.items():
        print(f"FAIL {k}: {got} < {need}")

    backfill_failures = _backfill_failures(args.matrix)
    if backfill_failures:
        for message in backfill_failures:
            print(f"FAIL backfill_degraded: {message}")
    else:
        print("backfill_degraded: 0 条")

    if failed or backfill_failures:
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
