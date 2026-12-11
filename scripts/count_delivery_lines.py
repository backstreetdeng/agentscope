#!/usr/bin/env python
"""交付线计数器（只读）：按 S0 合格线定义统计判断/来源/图表数量。

判据见 outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261212-01/ACCEPTANCE.md。

用法：
    python -B scripts/count_delivery_lines.py --report <报告.md> [--html <报告.html>] [--json <输出.json>]

不读取数据库、不联网、不修改报告；退出码恒为 0（判定交给调用方断言）。
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

VERDICT = re.compile(r"领先|落后|持平|待核")
MAGNITUDE = re.compile(r"\d")
BASELINE = re.compile(r"基准|对比|较|vs|同价位|池内|常规水平|竞品")
RECEIPT = re.compile(r"\b[A-Z][A-Z0-9]{1,}(?:[-_][A-Za-z0-9\*]+){1,}")
BASIS = re.compile(r"零售|批发|上险|自报|指导价|编辑行情|政策|公告|申报")
TIME = re.compile(r"(20\d{2}-\d{2}(-\d{2})?)|时点|采集于")
SOURCE_ID = re.compile(r"https?://|\w+\.\w+\.\w+|\b[A-Z]{2,}[-_][A-Za-z0-9\*]+")


def _rows(text: str) -> list[tuple[str, str]]:
    """返回 (所属二级章节, 行内容)，只取表格数据行与编号结论行；表格首行（表头）跳过。"""
    out: list[tuple[str, str]] = []
    section = ""
    prev_table = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            section = line[3:].strip()
            prev_table = False
            continue
        if not line:
            prev_table = False
            continue
        if re.fullmatch(r"\|[\s:\-|]+\|", line):
            prev_table = True
            continue
        is_table = line.startswith("|")
        if is_table:
            if not prev_table:      # 表格第一行是表头，不计入
                prev_table = True
                continue
            out.append((section, line))
            continue
        prev_table = False
        if re.match(r"^(\d+\.|[-*])\s+\S", line):
            out.append((section, line))
    return out


def count_judgments(text: str) -> dict[str, int]:
    total = near = 0
    misses: dict[str, int] = {"无基准": 0, "无幅度": 0, "无回执": 0}
    for _section, line in _rows(text):
        if not VERDICT.search(line):
            continue
        total += 1
        has_base = BASELINE.search(line) is not None
        has_mag = MAGNITUDE.search(line) is not None
        has_rec = RECEIPT.search(line) is not None
        if not has_base:
            misses["无基准"] += 1
        if not has_mag:
            misses["无幅度"] += 1
        if not has_rec:
            misses["无回执"] += 1
        if has_base and has_mag and has_rec:
            near += 1
    return {"verdict_rows": total, "qualified": near, "misses": misses}


def count_sources(text: str) -> dict[str, int]:
    rows = 0
    qualified = 0
    miss = {"无标识": 0, "无时点": 0, "无口径": 0}
    for section, line in _rows(text):
        if not re.search(r"证据索引|参考来源|来源", section):
            continue
        if not line.startswith("|"):
            continue
        rows += 1
        has_id = SOURCE_ID.search(line) is not None
        has_time = TIME.search(line) is not None
        has_basis = BASIS.search(line) is not None
        if not has_id:
            miss["无标识"] += 1
        if not has_time:
            miss["无时点"] += 1
        if not has_basis:
            miss["无口径"] += 1
        if has_id and has_time and has_basis:
            qualified += 1
    return {"index_rows": rows, "qualified": qualified, "misses": miss}


def count_figures(html_path: Path | None, text: str) -> dict[str, int]:
    md_imgs = len(re.findall(r"!\[", text))
    html_imgs = 0
    figures = 0
    if html_path and html_path.exists():
        html = html_path.read_text(encoding="utf-8", errors="ignore")
        html_imgs = len(re.findall(r"<img\b", html))
        figures = len(re.findall(r"<figure\b", html))
    return {"md_images": md_imgs, "html_images": html_imgs, "html_figures": figures}


def count_chars(text: str) -> dict[str, int]:
    cjk = len(re.findall(r"[\u4e00-\u9fa5]", text))
    nonspace = len(re.sub(r"\s", "", text))
    return {"cjk": cjk, "nonspace": nonspace}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", required=True)
    ap.add_argument("--html", default="")
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    report = Path(args.report)
    text = report.read_text(encoding="utf-8")
    html = Path(args.html) if args.html else report.with_suffix(".html")

    result = {
        "report": str(report),
        "judgments": count_judgments(text),
        "sources": count_sources(text),
        "figures": count_figures(html, text),
        "chars": count_chars(text),
    }
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
