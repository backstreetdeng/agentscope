"""竞品对标报告分段合并器（competitor-benchmarking Skill）。

按章写入 working/report-parts/（01-摘要、02-结论先行…07-数据缺口、08-附录），
本脚本按文件名顺序合并为 outputs/benchmark-report.md。

输入：无参数（固定目录约定）
输出：合并后的 outputs/benchmark-report.md；stdout 结构化 JSON
副作用：覆盖写入 outputs/benchmark-report.md（仅限本次隔离运行工作区内）

合并规则与 deep-research 共用 utils/report_parts.py。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from utils.report_parts import assemble_parts_cli


def main() -> int:
    run_root = Path(os.environ["SKILL_RUN_ROOT"]) if "SKILL_RUN_ROOT" in os.environ else Path.cwd()
    return assemble_parts_cli(run_root, "outputs/benchmark-report.md")


if __name__ == "__main__":
    sys.exit(main())
