# -*- coding: utf-8 -*-
"""车主之家（xl.16888.com）车型销量榜采集工具。

用途：按月份区间抓取「车型销量排行榜」，输出可直接入库的 CSV。
来源是第三方整理榜单（自述“数据来自网络、不含进口车型”），不是乘联会官方直发；
销量口径来源未直接标注，入库脚本按校验证据标注为“零售（推断）”。

数据粒度：车型（源站车系）× 自然月；唯一键 (车型ID, 月份)。
CSV 列固定为：月份, 车型ID, 车型, 销量, 厂商, 指导价(万元)，与 ops/import_xl16888_sales.py 对齐。

用法（项目根目录执行）：
  ..\\Scripts\\python.exe scripts\\collect_xl16888_sales.py --start 2026-09 --end 2026-10
  ..\\Scripts\\python.exe scripts\\collect_xl16888_sales.py --start 2022-01 --end 2026-10 \\
      --out data\\xl16888\\xl16888_202201_202610.csv

续采：
  --out 文件已存在的月份默认跳过（resume），已采月份不会重复抓取；
  需要重采已存在月份时加 --no-resume。每次只在整月抓取成功后才追加，网络失败不会落半截月份。

约束：
- 只读公开页面，不调用付费接口，不写数据库；
- 不硬编码月份范围；起止月由 --start/--end 指定；
- 默认输出到项目 data/xl16888/，不依赖 temp 目录；
- 任一月份失败会记录并继续其余月份，最终以退出码 1 提示重跑（resume 自动跳过已完成月）。
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CST = timezone(timedelta(hours=8))
BASE_URL = "https://xl.16888.com/style-{ym}-{ym}-{page}.html"
FIELDS = ["月份", "车型ID", "车型", "销量", "厂商", "指导价(万元)"]
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Referer": "https://xl.16888.com/style.html",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
MONTH_LABEL_RE = re.compile(r"车型销量排行榜\s*\((\d{4})\.(\d{1,2})\)")
MODEL_ID_RE = re.compile(r"/s/(\d+)/")


def parse_month(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d{4})-(\d{2})", value.strip())
    if not match:
        raise argparse.ArgumentTypeError(f"月份格式应为 YYYY-MM：{value}")
    year, month = int(match.group(1)), int(match.group(2))
    if not 1 <= month <= 12:
        raise argparse.ArgumentTypeError(f"月份越界：{value}")
    return year, month


def month_range(start: tuple[int, int], end: tuple[int, int]) -> list[str]:
    if start > end:
        raise ValueError(f"起始月 {start} 晚于结束月 {end}")
    out = []
    year, month = start
    while (year, month) <= end:
        out.append(f"{year:04d}-{month:02d}")
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return out


def fetch(session: requests.Session, url: str, timeout: int, retries: int) -> tuple[int, str]:
    last_error = ""
    for attempt in range(retries):
        try:
            response = session.get(url, timeout=timeout)
            response.encoding = response.apparent_encoding or "utf-8"
            if response.status_code == 200:
                return 200, response.text
            last_error = f"HTTP {response.status_code}"
            if response.status_code in (403, 404):
                return response.status_code, response.text
        except requests.RequestException as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        if attempt + 1 < retries:
            time.sleep(1.2 * (attempt + 1))
    return -1, last_error


def parse_page(html: str, period: str) -> list[dict]:
    """解析单页表格；表头/空页返回空列表。"""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", class_="xl-table-def")
    if not table:
        return []
    rows: list[dict] = []
    for tr in table.find_all("tr"):
        cells = tr.find_all("td")
        if len(cells) < 5:
            continue
        link = cells[1].find("a")
        href = link.get("href", "") if link else ""
        id_match = MODEL_ID_RE.search(href)
        model_id = id_match.group(1) if id_match else ""
        model_name = link.get_text(strip=True) if link else cells[1].get_text(strip=True)
        if not model_id or not model_name:
            continue
        try:
            sales = int(cells[2].get_text(strip=True).replace(",", ""))
        except ValueError:
            continue
        maker = cells[3].get_text(strip=True)
        price = re.sub(r"\s+", " ", cells[4].get_text(strip=True))
        rows.append({
            "月份": period,
            "车型ID": model_id,
            "车型": re.sub(r"\s+", " ", model_name),
            "销量": sales,
            "厂商": maker,
            "指导价(万元)": price,
        })
    return rows


def check_month_label(html: str, period: str) -> None:
    match = MONTH_LABEL_RE.search(html)
    if match:
        label = f"{int(match.group(1)):04d}-{int(match.group(2)):02d}"
        if label != period:
            raise ValueError(f"页面月份 {label} 与请求月份 {period} 不一致")


def collect_month(session: requests.Session, period: str, args) -> list[dict]:
    ym = period.replace("-", "")
    all_rows: list[dict] = []
    page = 1
    while page <= args.max_pages:
        url = BASE_URL.format(ym=ym, page=page)
        status, html = fetch(session, url, args.timeout, args.retries)
        if status != 200:
            raise RuntimeError(f"{period} 第 {page} 页抓取失败：{status} {html[:120]}")
        if page == 1:
            check_month_label(html, period)
        rows = parse_page(html, period)
        if not rows:
            break
        all_rows.extend(rows)
        page += 1
        time.sleep(args.delay)
    if not all_rows:
        raise RuntimeError(f"{period} 未解析到任何车型行，页面结构可能已变化")

    seen: set[tuple[str, str]] = set()
    unique: list[dict] = []
    for row in all_rows:
        key = (row["车型ID"], row["月份"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return unique


def read_done_months(path: Path) -> set[str]:
    if not path.exists() or path.stat().st_size == 0:
        return set()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != FIELDS:
            raise ValueError(f"{path} 表头不符合预期：{reader.fieldnames}")
        return {row["月份"] for row in reader if row.get("月份")}


def append_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8-sig" if is_new else "utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        if is_new:
            writer.writeheader()
        writer.writerows(rows)


def default_output(start: str, end: str) -> Path:
    tag = f"{start.replace('-', '')}_{end.replace('-', '')}"
    return PROJECT_ROOT / "data" / "xl16888" / f"xl16888_{tag}.csv"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="采集车主之家车型销量榜，输出可入库 CSV")
    parser.add_argument("--start", required=True, type=parse_month, help="起始月 YYYY-MM")
    parser.add_argument("--end", required=True, type=parse_month, help="结束月 YYYY-MM")
    parser.add_argument("--out", help="输出 CSV；默认 data/xl16888/xl16888_<start>_<end>.csv")
    parser.add_argument("--no-resume", action="store_true", help="不跳过 CSV 中已有月份")
    parser.add_argument("--delay", type=float, default=0.3, help="翻页间隔秒，默认 0.3")
    parser.add_argument("--timeout", type=int, default=20, help="单页超时秒，默认 20")
    parser.add_argument("--retries", type=int, default=3, help="单页重试次数，默认 3")
    parser.add_argument("--max-pages", type=int, default=80, help="单月最大页数，默认 80")
    args = parser.parse_args(argv)

    months = month_range(args.start, args.end)
    start_label = f"{args.start[0]:04d}-{args.start[1]:02d}"
    end_label = f"{args.end[0]:04d}-{args.end[1]:02d}"
    out_path = Path(args.out) if args.out else default_output(start_label, end_label)
    done = set() if args.no_resume else read_done_months(out_path)
    todo = [m for m in months if m not in done]

    print(f"月份 {start_label}~{end_label} 共 {len(months)} 个；已完成 {len(done)} 个；"
          f"待采 {len(todo)} 个；输出 {out_path}", flush=True)
    if not todo:
        print("无需采集。", flush=True)
        return 0

    session = requests.Session()
    session.headers.update(HEADERS)
    failed: list[str] = []
    total_rows = 0
    started = time.time()
    for index, period in enumerate(todo, 1):
        try:
            rows = collect_month(session, period, args)
        except (RuntimeError, ValueError) as exc:
            failed.append(period)
            print(f"[{index}/{len(todo)}] {period} 失败：{exc}", file=sys.stderr, flush=True)
            continue
        append_rows(out_path, rows)
        total_rows += len(rows)
        units = sum(row["销量"] for row in rows)
        print(f"[{index}/{len(todo)}] {period} 车型 {len(rows)} 合计 {units:,} 辆 "
              f"({time.time() - started:.0f}s)", flush=True)

    print(f"完成：新增 {total_rows:,} 行，失败月份 {len(failed)} 个"
          f"{'：' + '、'.join(failed) if failed else ''}；文件 {out_path}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
