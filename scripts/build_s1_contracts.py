#!/usr/bin/env python
"""S1 证据契约产物生成器：dimension-map.json + fixtures/known-good.json。

用法：
    ..\\Scripts\\python.exe -B scripts/build_s1_contracts.py \
        --matrix <RUN>\\fixtures\\benchmark-matrix.json --out <RUN>

输入：矩阵快照（只读）、维度去重契约 ``utils/benchmark_dimension_map.py``。
输出：
- ``<out>/dimension-map.json``   32 个维度名 → 唯一 id、合并组与同格去重报告
- ``<out>/fixtures/known-good.json`` P0 锚点快照（S3 换真源后用它检测值漂移）

副作用：只写上述两个文件；0 DB / 0 联网。断言不过时退出码 1，不静默放行。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.benchmark_dimension_map import (  # noqa: E402
    CONTRACT_VERSION,
    build_payload,
    canonical_dimension,
    merge_cells,
    validate,
)

# P0 锚点维度：尺寸 / 电池 / 整备质量 / 雷达 / 仪表屏 / 语音 / 悬架 / 续航 / 电耗 / 座舱芯片。
# S3 Wave 1 换真源后，这里的值必须零变化；有变化要逐条说明原因。
ANCHOR_DIMENSIONS = (
    "车长",
    "车宽",
    "车高",
    "轴距",
    "电池能量",
    "整备质量",
    "激光雷达",
    "毫米波雷达",
    "摄像头数量",
    "仪表屏",
    "语音",
    "悬架形式",
    "CLTC纯电续航",
    "百公里电耗",
    "座舱芯片",
)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _anchors(matrix: dict) -> list[dict]:
    """P0 锚点：只取 confirmed 格，值/单位/回执/时点原样抄，不做换算。"""

    merged, _ = merge_cells(matrix.get("cells") or [])
    anchors: list[dict] = []
    for dimension in ANCHOR_DIMENSIONS:
        canonical = canonical_dimension(dimension)
        for (dim, model), cell in sorted(merged.items()):
            if dim != canonical:
                continue
            if str(cell.get("status") or "") != "confirmed":
                continue
            anchors.append({
                "dimension": dimension,
                "canonical": canonical,
                "model": model,
                "value": str(cell.get("value") or ""),
                "unit": str(cell.get("unit") or ""),
                "status": cell.get("status"),
                "source_tier": cell.get("source_tier"),
                "receipt_id": cell.get("receipt_id"),
                "as_of": cell.get("as_of"),
            })
    return anchors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--matrix", required=True)
    parser.add_argument("--out", required=True, help="运行目录 RUN")
    parser.add_argument("--known-good", default="", help="锚点输出路径；缺省 <out>/fixtures/known-good.json")
    args = parser.parse_args()

    matrix_path = Path(args.matrix)
    out = Path(args.out)
    matrix = _load(matrix_path)

    payload = build_payload(matrix, source=str(matrix_path))
    issues = validate(matrix, payload)
    _write(out / "dimension-map.json", payload)

    known_good_path = Path(args.known_good) if args.known_good else out / "fixtures" / "known-good.json"
    anchors = _anchors(matrix)
    _write(known_good_path, anchors)
    if len(anchors) < 10:
        issues.append(f"P0 锚点仅 {len(anchors)} 条，少于 10 条")

    print(f"dimension-map: {payload['dimension_count']} 维 → {payload['canonical_count']} 个唯一 id，"
          f"合并组 {len(payload['groups'])}，同格去重丢弃 {payload['cells']['dropped']} 格")
    print(f"known-good: {len(anchors)} 条锚点 -> {known_good_path}")
    if issues:
        print("S1 契约断言未通过：")
        for issue in issues:
            print("  - " + issue)
        return 1
    print(f"S1 契约断言通过（contract_version={CONTRACT_VERSION}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
