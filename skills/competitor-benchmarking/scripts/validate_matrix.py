"""竞品对标矩阵独立验收器（MKT-001 / S5 实现）。

输入：
  argv[1]           矩阵 JSON 文件路径（契约：assets/matrix-schema.json）
  --miit-dsn DSN    可选，PostgreSQL 连接串（3.146 vectordb），用于 P0 锚定对账
  --report PATH     可选，报告 Markdown 路径；提供后额外核验 pending 段渲染
输出：
  stdout  结构化结果 JSON：{"passed": bool, "failures": [...], "assembly_defects": [...], "checks": [...]}
          checks 为官方验收器真实产出的专项检查（价格双口径、屏幕维度、pending 渲染、
          电机回执绑定、源数据噪声），供 run-state / run.json 直接写入。
          assembly_defects 是装配缺陷（blocking=false），例如 So What 引用矩阵外编号；
          它不改变 passed，只提示可修原因，避免把整份报告挡在门外。
  退出码  0=通过；1=验收失败；2=用法错误
副作用：无（只读校验）

规则实现见 utils/benchmark_validation.py；验收门槛见 references/benchmark-matrix.md。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# skill 包目录带连字符，作为独立脚本执行时需手动定位项目根以导入 utils。
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from utils.benchmark_validation import (
    collect_evidence_index_defects,
    collect_so_what_defects,
    validate_matrix,
)


def _receipts(cell: dict) -> list[str]:
    value = cell.get("receipt_id") if cell else None
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)] if value else []


# 价格未分列的单一维度名：出现即判不通过（与 utils.benchmark_validation 同口径）。
_AMBIGUOUS_PRICE_DIMS = {"价格", "售价", "终端价", "成交价", "起售价", "终端/媒体参考价", "媒体参考价"}
# “屏幕/电机”等卖点维度用子串匹配，避免写死某一轮的维度名。
_SCREEN_HINTS = ("中控屏", "屏幕")
_MOTOR_HINTS = ("电机", "驱动")


def _dimension_names(matrix: dict) -> list[str]:
    return [str(d.get("name") or "") for d in matrix.get("dimensions", [])]


def official_checks(matrix: dict, report_text: str | None) -> list[dict]:
    """官方验收器专项检查：全部按当前矩阵动态判定，不写死车型/回执号。

    旧实现把上一轮的车型、价格、维度名与回执编号当常量，换题面必然误报，
    还会让模型反复重试白耗时间。这里改成读矩阵自身的维度与单元格：
    维度不存在视为“本轮不适用”（通过），存在则校验落格完整性。
    """

    checks: list[dict] = []
    dims = _dimension_names(matrix)
    cells = matrix.get("cells", [])

    # 1) 价格必须分列阶梯：出现单一“价格/终端价”类维度即判不通过。
    ambiguous = sorted({d for d in dims if d in _AMBIGUOUS_PRICE_DIMS})
    checks.append(
        {
            "id": "price_tiers_split",
            "passed": not ambiguous,
            "detail": (
                "价格维度已分列" if not ambiguous
                else f"出现未分列的单一价格维度：{'、'.join(ambiguous)}"
            ),
        }
    )

    # 2) 屏幕维度：若本轮包含该维度，则非 na 格必须有值与回执；不存在则视为不适用。
    screen_dims = [d for d in dims if any(hint in d for hint in _SCREEN_HINTS)]
    if not screen_dims:
        checks.append({"id": "screen_dimension_cells", "passed": True, "detail": "本轮无屏幕维度，不适用"})
    else:
        bad = [
            f"{c.get('model')}/{c.get('dimension')}"
            for c in cells
            if c.get("dimension") in screen_dims
            and c.get("status") != "na"
            and (c.get("value") in (None, "") or not _receipts(c))
        ]
        checks.append(
            {
                "id": "screen_dimension_cells",
                "passed": not bad,
                "detail": "屏幕维度非 na 格均带值与回执" if not bad else f"屏幕维度缺值或缺回执：{bad[:5]}",
            }
        )

    # 3) 电机/驱动维度：若存在，则非 na 格必须挂回执；不存在则视为不适用。
    motor_dims = [d for d in dims if any(hint in d for hint in _MOTOR_HINTS)]
    if not motor_dims:
        checks.append({"id": "motor_evidence_binding", "passed": True, "detail": "本轮无电机/驱动维度，不适用"})
    else:
        unbound = [
            f"{c.get('model')}/{c.get('dimension')}"
            for c in cells
            if c.get("dimension") in motor_dims
            and c.get("status") != "na"
            and not _receipts(c)
        ]
        checks.append(
            {
                "id": "motor_evidence_binding",
                "passed": not unbound,
                "detail": "电机/驱动非 na 格均挂回执" if not unbound else f"缺回执：{unbound[:5]}",
            }
        )

    # 4) 源数据噪声：与题面无关的固定字段，保留通用检查。
    noise = []
    for cell in cells:
        blob = f"{cell.get('value', '')} {cell.get('note', '')}"
        if "计算器" in blob:
            noise.append(f"cell:{cell.get('model')}/{cell.get('dimension')}")
    for item in matrix.get("evidence", []):
        blob = f"{item.get('summary', '')} {item.get('quote', '')}"
        if "计算器" in blob:
            noise.append(f"evidence:{item.get('id')}")
    checks.append(
        {
            "id": "source_noise_cleaned",
            "passed": not noise,
            "detail": "矩阵单元格与证据索引不含“计算器”等源数据噪声" if not noise else f"残留噪声：{noise[:5]}",
        }
    )

    # 5) 待核卖点必须渲染进报告：按当前矩阵的 pending_verification 逐条核对，不写死文案。
    pending = [
        str(item.get("claim") or "").strip()
        for item in matrix.get("pending_verification") or []
        if isinstance(item, dict) and str(item.get("claim") or "").strip()
    ]
    if not pending:
        checks.append({"id": "pending_rendered", "passed": True, "detail": "本轮无待核卖点，不适用"})
    elif report_text is None:
        checks.append({"id": "pending_rendered", "passed": False, "detail": "未提供 --report，无法核验待核卖点是否渲染"})
    else:
        missing = [claim for claim in pending if claim not in report_text]
        checks.append(
            {
                "id": "pending_rendered",
                "passed": not missing,
                "detail": "待核卖点均已渲染进报告" if not missing else f"报告缺少待核卖点：{missing[:5]}",
            }
        )
    return checks


def _provenance_context(matrix_path: Path) -> dict:
    """矩阵同级目录下读取 DAG 已验收证据与回执目录，供回执存在性/状态校验。"""
    context: dict = {}
    dag_path = matrix_path.parent / "benchmark-dag.json"
    if dag_path.is_file():
        try:
            state = json.loads(dag_path.read_text(encoding="utf-8-sig"))
            context["dag_evidence"] = list(state.get("evidence") or [])
        except (OSError, ValueError):
            context["dag_evidence"] = []
    receipts_dir = matrix_path.parent / "benchmark-receipts"
    if receipts_dir.is_dir():
        context["receipts_dir"] = receipts_dir
    return context


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: validate_matrix.py <matrix.json> [--miit-dsn DSN] [--report report.md]", file=sys.stderr)
        return 2
    matrix_path = Path(sys.argv[1])
    # skill runtime 以隔离工作区为 cwd 执行，相对参数按 SKILL_RUN_ROOT 解析。
    if not matrix_path.is_absolute():
        run_root = os.environ.get("SKILL_RUN_ROOT")
        if run_root:
            matrix_path = Path(run_root) / matrix_path
    if not matrix_path.is_file():
        print(json.dumps({"passed": False, "failures": [f"矩阵文件不存在：{matrix_path}"], "assembly_defects": [], "checks": []}, ensure_ascii=False))
        return 2
    matrix = json.loads(matrix_path.read_text(encoding="utf-8-sig"))
    miit_dsn = None
    if "--miit-dsn" in sys.argv:
        miit_dsn = sys.argv[sys.argv.index("--miit-dsn") + 1]
    report_text = None
    if "--report" in sys.argv:
        report_path = Path(sys.argv[sys.argv.index("--report") + 1])
        if not report_path.is_absolute():
            run_root = os.environ.get("SKILL_RUN_ROOT")
            if run_root:
                report_path = Path(run_root) / report_path
        if report_path.is_file():
            report_text = report_path.read_text(encoding="utf-8")
    failures = validate_matrix(matrix, miit_dsn, **_provenance_context(matrix_path))
    defects = collect_so_what_defects(matrix) + collect_evidence_index_defects(matrix)
    checks = official_checks(matrix, report_text)
    checks_failed = [item["id"] for item in checks if not item.get("passed")]
    print(
        json.dumps(
            {
                "passed": not failures and not checks_failed,
                "failures": failures,
                "assembly_defects": defects,
                "checks": checks,
            },
            ensure_ascii=False,
        )
    )
    return 0 if not failures and not checks_failed else 1


if __name__ == "__main__":
    sys.exit(main())
