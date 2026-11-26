# -*- coding: utf-8 -*-
"""CHRONOS-012 · 分排量月度抓取（中汽协统计信息网旧版月报）

来源：https://www.autoinfo.org.cn/qctjxx_ykb/{Y}/{M}/cychz.htm
覆盖：2005-02 ~ 2022-02（205 个月；2005-01 与 2022-03 起 404）
口径：批发（企业上报的生产/销售），全国合计，不分省

产出：
  data/displacement_monthly.csv        长表：ym, dim_type, dim_label, prod/sales × (mtd, ytd, ytd_prev)
  outputs/displacement_missing_ledger.csv  缺失台账
  outputs/displacement_share_monthly.csv   份额宽表（供 A5b 使用）

原则：抓不到的月份如实记 404，不插值、不猜测。
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASK = HERE.parent
DATA = TASK / "data"
OUT = TASK / "outputs"
CACHE = Path(os.environ.get("TEMP", ".")) / "chronos012_disp"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# 需要的行（标签归一化后匹配）
WANT_LABELS = [
    "乘用车总计",
    "排量≤1升",
    "1升＜排量≤1.6升",
    "1.6升＜排量≤2.0升",
    "2.0升＜排量≤2.5升",
    "2.5升＜排量≤3.0升",
    "3.0升＜排量≤4.0升",
    "4.0升＜排量",
    "4.0升以上",
]

NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def url_of(y: int, m: int) -> str:
    # 2005–2020 月份不补零；2021–2022 补零（已逐月验证）
    ms = f"{m}" if y <= 2020 else f"{m:02d}"
    return f"https://www.autoinfo.org.cn/qctjxx_ykb/{y}/{ms}/cychz.htm"


def fetch(y: int, m: int, retries: int = 3) -> str | None:
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / f"{y}-{m:02d}.htm"
    if f.exists() and f.stat().st_size > 2000:
        return f.read_text(encoding="utf-8", errors="replace")
    url = url_of(y, m)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=25) as r:
                raw = r.read()
            txt = raw.decode("utf-8", errors="replace")
            f.write_text(txt, encoding="utf-8")
            return txt
        except Exception as e:  # 404 / 超时 / 连接重置
            last = e
            time.sleep(1.0 + i)
    print(f"  [skip] {y}-{m:02d}: {last}", flush=True)
    return None


def norm_label(s: str) -> str:
    s = s.replace("&nbsp;", "").replace("\xa0", "")
    s = s.replace("＜", "＜").strip()
    s = re.sub(r"\s+", "", s)
    return s


def split_rows(txt: str) -> list[list[str]]:
    """把 HTML 切成 行 → 单元格 文本。兼容未闭合的 <td> 与单元格间的换行。"""
    t = re.sub(r"(?is)<(script|style).*?</\1>", "", txt)
    t = re.sub(r"(?is)</tr>", "\x01", t)
    t = re.sub(r"(?is)<t[dh][^>]*>", "\x02", t)
    t = re.sub(r"(?is)<[^>]+>", "", t)
    t = t.replace("&nbsp;", " ").replace("\xa0", " ")
    t = re.sub(r"\s+", " ", t)
    rows = []
    for chunk in t.split("\x01"):
        cells = [norm_label(c) for c in chunk.split("\x02")]
        rows.append([c for c in cells if c != ""])
    return rows


def determine_offset(nums: list[float]) -> tuple[int | None, bool]:
    """定位销售组起点。

    列结构随年份变化：早期 4 列/组（本月/累计/环比/同比），
    中期 5 列/组（多一列同期累计），后期 6 列/组（再多一列同比累计）；
    末尾恒为 2 列产销量比率。故 a = (n-2)//2，再用产销率恒等式校验。
    """
    n = len(nums)
    if n < 8:
        return None, False
    if n == 8:  # 2005 年初：4 列/组，且无产销率列
        return 4, True
    cands = []
    a = (n - 2) // 2
    if a >= 3:
        cands.append(a)
    cands.append(n // 2)
    for a in cands:
        if a + 1 >= n or nums[0] <= 0 or nums[1] <= 0:
            continue
        r1, r2 = nums[-2], nums[-1]
        s1 = nums[a] / nums[0] * 100.0
        s2 = nums[a + 1] / nums[1] * 100.0
        ok = (abs(s1 - r1) <= 0.6 or abs(s1 - r1 * 100) <= 0.6) and \
             (abs(s2 - r2) <= 0.6 or abs(s2 - r2 * 100) <= 0.6)
        if ok:
            return a, True
    return (cands[0] if cands else None), False


def parse_page(txt: str) -> dict:
    """返回 {label: {'prod': (mtd,ytd,ytd_prev), 'sales': (mtd,ytd,ytd_prev), ...}}

    销售组的本月/累计/同期累计由此前定位；未提供同期累计的年份记 None。
    """
    out: dict = {}
    for texts in split_rows(txt):
        if not texts:
            continue
        label = None
        for t in texts:
            if NUM_RE.match(t):
                continue
            if t.startswith("1：") or t.startswith("2：") or t.startswith("3：") or t.startswith("4："):
                continue
            label = t
            break
        if label not in WANT_LABELS:
            continue
        if label in out:  # 只取第一处（后出现的是 CKD 等分区重复）
            continue
        nums = [float(t) for t in texts if NUM_RE.match(t)]
        a, ok = determine_offset(nums)
        if a is None or a + 1 >= len(nums):
            continue
        has_prev = a >= 5 and a + 2 <= len(nums) - 3
        prod = (nums[0], nums[1], nums[2] if has_prev else None)
        sales = (nums[a], nums[a + 1], nums[a + 2] if has_prev else None)
        out[label] = {"prod": prod, "sales": sales, "validated": ok,
                      "n_nums": len(nums), "offset": a}
    return out


def main():
    DATA.mkdir(exist_ok=True)
    OUT.mkdir(exist_ok=True)
    months = []
    for y in range(2005, 2023):
        for m in range(1, 13):
            if y == 2005 and m == 1:
                continue
            months.append((y, m))

    rows, ledger, share_rows = [], [], []
    ok_months = 0
    for (y, m) in months:
        ym = f"{y}-{m:02d}"
        txt = fetch(y, m)
        if txt is None:
            ledger.append({"ym": ym, "status": "404", "note": "页面不存在"})
            continue
        parsed = parse_page(txt)
        if "乘用车总计" not in parsed:
            ledger.append({"ym": ym, "status": "parse_fail", "note": "未找到乘用车总计行"})
            continue
        ok_months += 1
        bad = [k for k, v in parsed.items() if not v["validated"]]
        for label, v in parsed.items():
            dim_type = "total" if label == "乘用车总计" else "displacement"
            rows.append({
                "ym": ym, "dim_type": dim_type, "dim_label": label,
                "prod_mtd": v["prod"][0], "prod_ytd": v["prod"][1], "prod_ytd_prev": v["prod"][2],
                "sales_mtd": v["sales"][0], "sales_ytd": v["sales"][1], "sales_ytd_prev": v["sales"][2],
            })
        # 份额宽表
        # 分母用「分排量各档之和」而非乘用车总计：
        #   纯电动没有排量、进口/CKD 不进分排量表，用总计作分母会被稀释，
        #   且稀释程度随年份变化（新能源占比上升），会把水平位移和结构位移混在一起。
        t = parsed["乘用车总计"]["sales"][0]
        tp = parsed["乘用车总计"]["prod"][0]
        bins_s = [parsed[b]["sales"][0] for b in WANT_LABELS[1:] if b in parsed]
        bins_p = [parsed[b]["prod"][0] for b in WANT_LABELS[1:] if b in parsed]
        le1 = parsed.get("排量≤1升", {}).get("sales", (None,))[0]
        le16 = parsed.get("1升＜排量≤1.6升", {}).get("sales", (None,))[0]
        denom = sum(bins_s) if bins_s else None
        if denom and le1 is not None and le16 is not None:
            s_le16 = le1 + le16
            share_rows.append({
                "ym": ym,
                "disp_total": denom, "disp_le16": s_le16,
                "share_le16": round(100.0 * s_le16 / denom, 4),
                "cars_total": t, "disp_coverage": round(100.0 * denom / t, 4) if t else None,
                "prod_disp_total": sum(bins_p) if bins_p else None,
                "prod_disp_le16": (parsed.get("排量≤1升", {}).get("prod", (None,))[0] or 0)
                                   + (parsed.get("1升＜排量≤1.6升", {}).get("prod", (None,))[0] or 0),
            })
        ledger.append({"ym": ym, "status": "ok" if not bad else "ok_unvalidated",
                       "note": "" if not bad else "列序校验未过: " + "|".join(bad)})

    with (DATA / "displacement_monthly.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["ym", "dim_type", "dim_label", "prod_mtd", "prod_ytd",
                                          "prod_ytd_prev", "sales_mtd", "sales_ytd", "sales_ytd_prev"])
        w.writeheader(); w.writerows(rows)
    with (OUT / "displacement_missing_ledger.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["ym", "status", "note"])
        w.writeheader(); w.writerows(ledger)
    with (OUT / "displacement_share_monthly.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["ym", "disp_total", "disp_le16", "share_le16",
                                          "cars_total", "disp_coverage",
                                          "prod_disp_total", "prod_disp_le16"])
        w.writeheader(); w.writerows(share_rows)

    print(json.dumps({
        "months_enumerated": len(months),
        "months_ok": ok_months,
        "rows": len(rows),
        "share_rows": len(share_rows),
        "ledger_404": sum(1 for x in ledger if x["status"] == "404"),
        "ledger_unvalidated": sum(1 for x in ledger if x["status"] == "ok_unvalidated"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
