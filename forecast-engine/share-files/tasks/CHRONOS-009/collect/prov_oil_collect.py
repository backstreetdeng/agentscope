# -*- coding: utf-8 -*-
"""省级成品油价格采集（免费源）：内蒙古 / 辽宁 验证脚本。

来源（全部免费、无接口费）：
  - 本地宝城市油价专题页：按调价日的 92#/95#/0# 元/升历史表
  - 本地宝/省发改委调价文章：89# 元/吨 + 92#/95#/0# 元/升，按价区

用法：
  python prov_oil_collect.py --url <文章URL> --province 内蒙古
  python prov_oil_collect.py --topic https://hu.bendibao.com/news/youjiachaxun/ --province 内蒙古

输出：outputs/p1/oil/prov_<province>_articles.csv
只读抓取，不写库、不改生产。
"""
from __future__ import annotations

import argparse
import csv
import re
import ssl
import sys
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "outputs" / "p1" / "oil"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def fetch(url: str) -> str:
    """优先用 curl（站点对 Python TLS 指纹返回 404/403），失败再回退 urllib。"""
    import subprocess
    try:
        raw = subprocess.run(
            ["curl", "-sSL", "-k", "--max-time", "30", "-A", UA, url],
            capture_output=True, timeout=40,
        ).stdout
        if raw:
            for enc in ("utf-8", "gb18030"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", "replace")
    except Exception:
        pass

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    raw = urllib.request.urlopen(req, timeout=30, context=ctx).read()
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def text_of(html: str) -> str:
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = t.replace("&nbsp;", " ").replace("&amp;", "&")
    return re.sub(r"[ \t\r\f\v]+", " ", t)


def parse_article(html: str) -> dict:
    """从调价公告抽：日期、89# 元/吨、92#/95#/0# 元/升（取首个价区）。"""
    t = text_of(html)
    out = {"date": "", "p89_per_ton": "", "p92": "", "p95": "", "p0": ""}
    m = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", t)
    if m:
        out["date"] = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    else:
        m = re.search(r"(20\d{2})-(\d{2})-(\d{2})", t)
        if m:
            out["date"] = m.group(0)

    def grab(pat: str) -> str:
        mm = re.search(pat, t)
        return mm.group(1) if mm else ""

    out["p89_per_ton"] = grab(r"89\s*号[^0-9]{0,40}?(\d{4,5}(?:\.\d+)?)")
    out["p92"] = grab(r"92\s*号[^0-9]{0,40}?(\d\.\d{1,2})\s*元\s*/\s*升")
    out["p95"] = grab(r"95\s*号[^0-9]{0,40}?(\d\.\d{1,2})\s*元\s*/\s*升")
    out["p0"] = grab(r"0\s*号[^0-9]{0,40}?(\d\.\d{1,2})\s*元\s*/\s*升")
    return out


def parse_topic(html: str) -> list[dict]:
    """本地宝油价专题页：日期 + 各油品元/升。页面按油品分块，块内按日期倒序。"""
    t = text_of(html)
    rows = []
    # 逐行匹配「M月D日 价格元/升 涨跌」
    for m in re.finditer(r"(\d{1,2})月(\d{1,2})日\s+([\d.]+)元/升\s+([+\-]?[\d.]+|0)元/升", t):
        rows.append(dict(date=f"{m.group(1)}-{int(m.group(2)):02d}",
                         price=m.group(3), change=m.group(4)))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url")
    ap.add_argument("--topic")
    ap.add_argument("--province", required=True)
    ap.add_argument("--year", default="2026")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    if args.url:
        html = fetch(args.url)
        row = parse_article(html)
        row["province"] = args.province
        row["source"] = args.url
        path = OUT / f"prov_{args.province}_articles.csv"
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=["province", "date", "p89_per_ton", "p92", "p95", "p0", "source"])
            w.writeheader()
            w.writerow({k: row.get(k, "") for k in w.fieldnames})
        print("解析结果:", row)
        print("输出:", path)

    if args.topic:
        html = fetch(args.topic)
        rows = parse_topic(html)
        path = OUT / f"prov_{args.province}_topic_{args.year}.csv"
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=["date", "price", "change", "year"])
            w.writeheader()
            for r in rows:
                r["year"] = args.year
                w.writerow(r)
        print(f"专题页解析 {len(rows)} 行 ->", path)
        for r in rows[:6]:
            print(r)


if __name__ == "__main__":
    main()
