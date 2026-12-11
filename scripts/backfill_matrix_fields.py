"""款型字段幂等回填的独立入口（重建流程已自动调用，此脚本用于人工核对/单字段查看）。

用法：
    :: 预览矩阵里将被回填的格（不落盘）
    ..\\Scripts\\python.exe -B scripts/backfill_matrix_fields.py --matrix <矩阵路径>

    :: 落盘（内部走 utils.benchmark_matrix_writer.write_matrix，不直写 JSON）
    ..\\Scripts\\python.exe -B scripts/backfill_matrix_fields.py --matrix <矩阵路径> --write

    :: 查看单个 car_id + 字段会生成的格（含值/回执/等级）
    ..\\Scripts\\python.exe -B scripts/backfill_matrix_fields.py --car-id 79283 --field 厂商指导价

幂等：同一 DB 状态下重复执行，值与回执不变、证据不重复追加。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.benchmark_manual_backfill import (  # noqa: E402
    CAR_IDS,
    FIELDS_BY_DIMENSION,
    backfill_file,
    build_cell,
    evidence_for,
    load_miit_fields,
)

DEFAULT_MATRIX = (ROOT / "runtime/skill-runs/skill-20261210-090629-a78db1ae"
                  / "outputs/benchmark-matrix.json")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--matrix", default=str(DEFAULT_MATRIX))
    parser.add_argument("--write", action="store_true", help="经唯一写入口落盘")
    parser.add_argument("--car-id", default="", help="按 car_id 查看单字段回填结果")
    parser.add_argument("--field", default="", help="维度名，如 厂商指导价 / 仪表屏 / 语音")
    args = parser.parse_args()

    if args.car_id or args.field:
        if not (args.car_id and args.field):
            parser.error("--car-id 与 --field 必须同时给出")
        if args.field not in FIELDS_BY_DIMENSION:
            parser.error(f"未知字段 {args.field}；可选：{'、'.join(FIELDS_BY_DIMENSION)}")
        rows = load_miit_fields([args.car_id]).get(args.car_id) or {}
        model = next((name for name, car in CAR_IDS.items() if car == args.car_id), args.car_id)
        cell = build_cell(model, args.car_id, args.field, rows)
        evidence = evidence_for(model, args.car_id, args.field, rows)
        print(json.dumps({"cell": cell, "evidence": evidence}, ensure_ascii=False, indent=2))
        return 0 if cell else 1

    summary = backfill_file(args.matrix, write=args.write)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
