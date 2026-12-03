"""深度调研报告分段合并器（deep-research Skill）。

用途：模型单轮输出长度有限，长报告按段写入 working/report-parts/（文件名需可排序，
如 01-summary.md、02-body.md、03-sources.md），本脚本按文件名顺序合并为单一交付文件
outputs/research-report.md，绕开单次写入截断。

输入：无参数（固定目录约定）
输出：合并后的 outputs/research-report.md；stdout 结构化 JSON
副作用：覆盖写入 outputs/research-report.md（仅限本次隔离运行工作区内）

合并规则与竞品对标共用 utils/report_parts.py，避免两条线各写一套。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# skill 包目录带连字符，作为独立脚本执行时需手动定位项目根以导入 utils。
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from utils.report_parts import assemble_parts_cli


def main() -> int:
    run_root = Path(os.environ["SKILL_RUN_ROOT"]) if "SKILL_RUN_ROOT" in os.environ else Path.cwd()
    return assemble_parts_cli(run_root, "outputs/research-report.md")


if __name__ == "__main__":
    sys.exit(main())
