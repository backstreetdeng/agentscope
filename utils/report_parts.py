"""分章报告合并器（deep-research 与 competitor-benchmarking 共用）。

长报告单次写入会被截断，因此按章写入 ``working/report-parts/*.md``
（文件名可排序，如 ``01-摘要.md``、``02-价格与版本.md``），本模块按文件名顺序
合并为单一交付文件。两个 Skill 只是输出路径不同，合并规则完全一致。
"""
from __future__ import annotations

import json
from pathlib import Path


def assemble_parts(
    run_root: Path,
    output_rel: str,
    *,
    parts_rel: str = "working/report-parts",
    min_chars: int = 300,
) -> dict:
    """合并分段文件并返回结构化结果（不抛异常，失败用 passed=False 表达）。"""

    run_root = Path(run_root)
    parts_dir = run_root / parts_rel
    if not parts_dir.is_dir():
        return {"passed": False, "failures": [f"分段目录不存在：{parts_dir}"]}
    parts = sorted(item for item in parts_dir.glob("*.md") if item.is_file())
    if not parts:
        return {"passed": False, "failures": [f"{parts_rel}/ 下没有任何 .md 分段文件。"]}
    merged = "\n\n".join(item.read_text(encoding="utf-8-sig").strip() for item in parts)
    if len(merged.strip()) < min_chars:
        return {"passed": False, "failures": [f"合并后正文过短（{len(merged.strip())} 字符）。"]}
    out = run_root / output_rel
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(merged, encoding="utf-8")
    return {
        "passed": True,
        "merged_parts": [item.name for item in parts],
        "output": output_rel,
        "bytes": out.stat().st_size,
    }


def assemble_parts_cli(run_root: Path, output_rel: str) -> int:
    """Skill 脚本入口：stdout 输出 JSON，退出码 0/1/2 与 deep-research 约定一致。"""

    result = assemble_parts(run_root, output_rel)
    print(json.dumps(result, ensure_ascii=False))
    if result.get("passed"):
        return 0
    return 2 if any("目录不存在" in item or "没有任何" in item for item in result.get("failures", [])) else 1
