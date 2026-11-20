# -*- coding: utf-8 -*-
"""CHRONOS-009 T006：发改委成品油调价序列（连续变量）。

口径：
- 一行 = 一次调价窗口 × 一个油品（gasoline / diesel）；
- obs_date 为「生效日」：公告写「自 D 日 24 时起」，即 D+1 00:00，与东方财富 DIM_DATE 口径一致；
- change_yuan_per_ton 为该次每吨调整额（元/吨，负数为下调，0 为搁浅不作调整）；
- 调价窗口自 2013-03-27 起（2013-03-26 完善成品油价格形成机制，10 个工作日一调）；
- 2026 年出现「临时调控」：应调≠实调，序列取实调值，note 记应调值。

数据源：
1) 国家发改委「新闻发布」栏目（一手）：逐条公告，含调价幅度与生效日；
2) 东方财富数据中心 RPTA_WEB_YJ_BD（二手聚合）：332 行，给出每次调整后的汽/柴油最高零售价（元/吨）。
   两者按生效日对齐；一手金额与二手金额一致才置 verified_official，只有二手来源置 cross_checked。

输出：
- data/exo_series_point.csv         装载用（series_point）
- data/exo_series_evidence.csv      证据（series_id 维度）
- data/oil_ndrc_index.csv           公告台账（含应调/实调、是否与二手一致）

用法：
    python collect/build_oil_series.py            # 全量（有页面缓存，可重跑）
    python collect/build_oil_series.py --no-net   # 只用缓存
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASK_DIR = HERE.parent
DATA = TASK_DIR / "data"
CACHE = DATA / "oil_pages"
SERIES_ID = "ndrc_oil_retail_adjust"
LIST_BASE = "https://www.ndrc.gov.cn/xwdt/xwfb/"
EM_API = ("https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_WEB_YJ_BD"
          "&columns=ALL&pageNumber=%d&pageSize=50&sortColumns=DIM_DATE&sortTypes=-1&source=WEB&client=WEB")
MECHANISM_START = date(2013, 3, 27)

sys.path.insert(0, str(HERE))
from fetch_evidence import http_get, strip_tags  # noqa: E402


def cache_path(name: str) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE / name


def fetch_cached(url: str, name: str, no_net: bool):
    p = cache_path(name)
    if p.exists():
        return 200, p.read_bytes(), "utf-8"
    if no_net:
        return 0, b"", "utf-8"
    st, raw, enc = http_get(url)
    if st == 200 and raw:
        p.write_bytes(raw)
    return st, raw, enc


# ------------------------------------------------------------------ 1. 列表页
LIST_RE = re.compile(r'href="(\./(\d{6})/t(\d{8})_\d+\.html)"[^>]*>([^<]{0,120})')


def crawl_index(no_net: bool, max_pages: int = 90):
    items, stop = [], False
    for i in range(max_pages):
        name = "list_%02d.html" % i
        url = LIST_BASE + ("index.html" if i == 0 else "index_%d.html" % i)
        st, raw, enc = fetch_cached(url, name, no_net)
        if st != 200 or not raw:
            print("  列表页 %d 不可用 (%s)" % (i, st))
            break
        html = raw.decode(enc, errors="replace")
        rows = LIST_RE.findall(html)
        if not rows:
            break
        dates = sorted(r[2] for r in rows)
        for href, ym, ymd, title in rows:
            title = re.sub(r"\s+", " ", strip_tags(title)).strip()
            if "成品油" in title:
                items.append({"announce_date": date(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8])),
                              "title": title,
                              "url": LIST_BASE + href[2:]})
        print("  列表页 %d: %d 条，%s ~ %s，成品油 %d" %
              (i, len(rows), dates[0], dates[-1], sum(1 for r in rows if "成品油" in r[3])))
        if dates[0] < "20130101":
            stop = True
            break
        if no_net:
            break
        time.sleep(0.2)
    return items, stop


# ------------------------------------------------------------------ 2. 公告正文
STALL = "不作调整"
DOWN_WORDS = ("降低", "下调", "下跌", "减少")
UP_WORDS = ("提高", "上调", "上涨", "增加")
# 「分别提高 170 元和 165 元」「分别下调645元、625元」
AMT_RE = re.compile(r"分别\s*(提高|上调|上涨|增加|降低|下调|下跌|减少|涨|降)\s*(\d+)\s*元\s*[、，和]\s*(\d+)\s*元")
# 「每吨均提高70元」——汽柴油同幅时的写法
SAME_RE = re.compile(r"每吨均\s*(提高|上调|上涨|增加|降低|下调|下跌|减少)\s*(\d+)\s*元")
SHOULD_RE = re.compile(r"分别应(上调|下调|提高|降低)\s*(\d+)\s*元\s*[、，和]\s*(\d+)\s*元")
ACTUAL_RE = re.compile(r"调控后实际(上调|下调|提高|降低)\s*(\d+)\s*元\s*[、，和]\s*(\d+)\s*元")
EFF_RE = re.compile(r"自\s*(?:20\d{2}\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*24\s*时起")


def _sign(word: str) -> int:
    return -1 if word in DOWN_WORDS or word == "降" else 1


def url_key(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    return hashlib.md5((p.scheme + "://" + p.netloc + p.path).encode()).hexdigest()


def parse_notice(item, no_net: bool):
    name = "art_%s.html" % item["url"].rsplit("/", 1)[-1].replace(".html", "")
    st, raw, enc = fetch_cached(item["url"], name, no_net)
    out = dict(item, http_status=st, sha256="", text="", kind="", gas=None, diesel=None,
               gas_should=None, diesel_should=None, eff=None, extract_note="")
    if st != 200 or not raw:
        out["kind"] = "stall" if STALL in item["title"] else "adjust"
        out["extract_note"] = "原文不可达（HTTP %s），退回二手序列" % st
        return out
    html = raw.decode(enc, errors="replace")
    text = re.sub(r"\s+", " ", strip_tags(html))
    out["sha256"] = hashlib.sha256(raw).hexdigest()
    out["text"] = text

    if STALL in item["title"] or "不作调整" in text[:400]:
        out["kind"] = "stall"
        out["gas"] = out["diesel"] = 0
    elif "调控" in item["title"] or "调控措施" in text:
        out["kind"] = "control"
    else:
        out["kind"] = "adjust"

    m = SHOULD_RE.search(text)
    if m:
        sg = _sign(m.group(1))
        out["gas_should"], out["diesel_should"] = sg * int(m.group(2)), sg * int(m.group(3))
    m = ACTUAL_RE.search(text)
    if m:
        sg = _sign(m.group(1))
        out["gas"], out["diesel"] = sg * int(m.group(2)), sg * int(m.group(3))
        out["gas_should"] = out["gas_should"] if out["gas_should"] else None
        out["extract_note"] = "临时调控：应调 %s/%s，实调 %s/%s" % (
            out["gas_should"], out["diesel_should"], out["gas"], out["diesel"])
    elif out["kind"] != "stall":
        m = AMT_RE.search(text)
        if m:
            sg, sd = _sign(m.group(1)), _sign(m.group(1))
            out["gas"], out["diesel"] = sg * int(m.group(2)), sd * int(m.group(3))
        else:
            m = SAME_RE.search(text)
            if m:
                v = _sign(m.group(1)) * int(m.group(2))
                out["gas"] = out["diesel"] = v
                out["extract_note"] = "汽柴油同幅：每吨均%s%d元" % (m.group(1), int(m.group(2)))
            else:
                out["extract_note"] = "正文未解析出金额：%s" % text[:200]

    m = EFF_RE.search(text)
    if m:
        d0 = item["announce_date"]
        try:
            cand = date(d0.year, int(m.group(1)), int(m.group(2)))
        except ValueError:
            cand = d0
        if (cand - d0).days > 2 or (d0 - cand).days > 3:  # 跨年等异常
            cand = d0
        out["eff"] = cand + timedelta(days=1)
    else:
        out["eff"] = item["announce_date"] + timedelta(days=1)
    return out


# ------------------------------------------------------------------ 3. 东财二手价
def fetch_eastmoney(no_net: bool):
    p = cache_path("eastmoney_oil.json")
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    if no_net:
        return []
    rows = []
    for page in range(1, 12):
        req = urllib.request.Request(EM_API % page, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Referer": "https://data.eastmoney.com/"})
        with urllib.request.urlopen(req, timeout=25) as r:
            j = json.loads(r.read().decode("utf-8"))
        data = ((j.get("result") or {}).get("data") or [])
        rows += data
        if len(data) < 50:
            break
        time.sleep(0.2)
    p.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return rows


# ------------------------------------------------------------------ 4. 组装
def build(no_net: bool):
    print("[1/4] 抓列表页")
    items, reached = crawl_index(no_net)
    print("  成品油公告 %d 条，回溯到 2013 之前=%s" % (len(items), reached))

    # 同一生效日可能有「调整」与「临时调控」两篇：保留信息量大的
    # 答记者问/解读不是调价公告本身，只作证据不参与取值
    print("[2/4] 解析公告正文")
    notices_src = []
    for it in items:
        if "答记者问" in it["title"] or "解读" in it["title"]:
            continue
        notices_src.append(it)
    parsed = [parse_notice(it, no_net) for it in notices_src]
    by_eff = {}
    for p in parsed:
        k = p["eff"]
        old = by_eff.get(k)
        score = (p["gas_should"] is not None, p["gas"] is not None and p["kind"] != "stall")
        if old is None or (score > (old["gas_should"] is not None,
                                    old["gas"] is not None and old["kind"] != "stall")):
            by_eff[k] = p
        elif p["gas_should"] and not old["gas_should"]:
            by_eff[k] = p
    notices = [by_eff[k] for k in sorted(by_eff) if k >= MECHANISM_START]
    print("  生效日去重后 %d 个窗口（>= %s）" % (len(notices), MECHANISM_START))

    print("[3/4] 拉东方财富二手价格")
    em = fetch_eastmoney(no_net)
    em_by_date = {}
    for r in em:
        d0 = date.fromisoformat(r["DIM_DATE"][:10])
        em_by_date[d0] = r
    print("  二手 %d 行，%s ~ %s" % (len(em), em[0]["DIM_DATE"][:10] if em else "-",
                                     em[-1]["DIM_DATE"][:10] if em else "-"))

    print("[4/4] 组装序列")
    points, ledger, evidence = [], [], []
    gas_price = diesel_price = None
    prev_date = None
    mismatch, em_only, both_ok = 0, 0, 0

    # 先把 2013-03-27 之前最近一次东财价格作为起点
    for d0 in sorted(em_by_date):
        if d0 < MECHANISM_START:
            gas_price = float(em_by_date[d0]["VALUE"])
            diesel_price = float(em_by_date[d0]["CY_JG"])

    def emit(d0, gas_chg, diesel_chg, src_url, status, note):
        nonlocal gas_price, diesel_price, prev_date
        points.append({"series_id": SERIES_ID, "obs_date": d0.isoformat(), "item": "gasoline",
                       "change_yuan_per_ton": gas_chg, "price_yuan_per_ton": gas_price,
                       "prev_obs_date": prev_date.isoformat() if prev_date else "",
                       "source_url": src_url, "status": status, "note": note})
        points.append({"series_id": SERIES_ID, "obs_date": d0.isoformat(), "item": "diesel",
                       "change_yuan_per_ton": diesel_chg, "price_yuan_per_ton": diesel_price,
                       "prev_obs_date": prev_date.isoformat() if prev_date else "",
                       "source_url": src_url, "status": status, "note": note})
        prev_date = d0

    seen = set()
    for n in notices:
        d0 = n["eff"]
        if d0 in seen:
            continue
        seen.add(d0)
        emr = em_by_date.get(d0)
        em_gas = int(float(emr["QY_FD"])) if emr and emr.get("QY_FD") is not None else None
        em_die = int(float(emr["CY_FD"])) if emr and emr.get("CY_FD") is not None else None
        note_bits = []
        if n["kind"] == "control":
            note_bits.append("临时调控：应调 汽油%s/柴油%s，实调 汽油%s/柴油%s" % (
                n["gas_should"], n["diesel_should"], n["gas"], n["diesel"]))
        if n["kind"] == "stall":
            note_bits.append("搁浅：本次不作调整（幅度记 0）")
        if n["kind"] == "stall" and emr is not None:
            note_bits.append("注意：二手表在该日有行，口径需复核")
        if n["gas"] is None:
            status = "cross_checked" if emr is not None else "uncertain"
            if emr is None:
                note_bits.append("一手与二手均缺金额")
                continue
            gas_chg, diesel_chg = em_gas, em_die
            note_bits.append("一手金额不可得，取二手涨跌")
            em_only += 1
        else:
            gas_chg, diesel_chg = n["gas"], n["diesel"]
            if emr is None:
                status = "cross_checked"  # 一手金额已解析，二手缺行：按一手为准
                note_bits.append("二手表无对应行（新增窗口或口径差异），以一手公告为准")
            elif em_gas is not None and (abs(em_gas - gas_chg) > 1 or abs(em_die - diesel_chg) > 1):
                status = "uncertain"
                note_bits.append("一手 %s/%s 与二手 %s/%s 不一致" % (gas_chg, diesel_chg, em_gas, em_die))
                mismatch += 1
            else:
                status = "verified_official"
                both_ok += 1

        if emr is not None:
            gas_price = float(emr["VALUE"])
            diesel_price = float(emr["CY_JG"])
        elif gas_price is not None and gas_chg is not None:
            gas_price = gas_price + gas_chg
            diesel_price = diesel_price + diesel_chg
            note_bits.append("价格按上次价格+本次调价推算")

        emit(d0, gas_chg, diesel_chg, n["url"], status, "；".join(note_bits))
        ledger.append({"announce_date": n["announce_date"].isoformat(), "effective_date": d0.isoformat(),
                       "kind": n["kind"], "title": n["title"], "url": n["url"],
                       "gas_change": gas_chg, "diesel_change": diesel_chg,
                       "gas_should": n["gas_should"] or "", "diesel_should": n["diesel_should"] or "",
                       "em_gas_change": em_gas if em_gas is not None else "",
                       "em_diesel_change": em_die if em_die is not None else "",
                       "matched": "yes" if status == "verified_official" else "no",
                       "status": status, "note": n["extract_note"]})
        evidence.append({"series_id": SERIES_ID, "url": n["url"], "url_key": url_key(n["url"]),
                         "title": n["title"], "http_status": n["http_status"],
                         "content_sha256": n["sha256"],
                         "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                         "extract_note": "%s | %s" % (n["kind"], n["extract_note"]),
                         "is_primary": "true"})

    # 二手有、一手没抓到的窗口（老公告页面缺失）：补进来，标 cross_checked
    for d0 in sorted(em_by_date):
        if d0 < MECHANISM_START or d0 in seen:
            continue
        emr = em_by_date[d0]
        gas_chg = int(float(emr["QY_FD"])) if emr.get("QY_FD") is not None else None
        die_chg = int(float(emr["CY_FD"])) if emr.get("CY_FD") is not None else None
        if gas_chg is None or die_chg is None:
            continue
        gas_price = float(emr["VALUE"])
        diesel_price = float(emr["CY_JG"])
        emit(d0, gas_chg, die_chg, EM_API % 1, "cross_checked",
             "一手公告未抓到，取东方财富二手数据（价格与涨跌同源）")
        em_only += 1

    points.sort(key=lambda r: (r["obs_date"], r["item"]))
    # 重算 prev_obs_date（按 item 维度）
    last = {}
    for r in points:
        r["prev_obs_date"] = last.get(r["item"], "")
        last[r["item"]] = r["obs_date"]

    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "exo_series_point.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["series_id", "obs_date", "item", "change_yuan_per_ton",
                                          "price_yuan_per_ton", "prev_obs_date", "source_url",
                                          "status", "note"])
        w.writeheader()
        w.writerows(points)
    with (DATA / "oil_ndrc_index.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(ledger[0].keys()) if ledger else ["announce_date"])
        w.writeheader()
        w.writerows(ledger)
    with (DATA / "exo_series_evidence.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["series_id", "url", "url_key", "title", "http_status",
                                          "content_sha256", "fetched_at", "extract_note", "is_primary"])
        w.writeheader()
        w.writerows(evidence)

    n_pts = len(points)
    dates = sorted({r["obs_date"] for r in points})
    print("\n完成：%d 个数据点（%d 个窗口 × 2 油品）" % (n_pts, len(dates)))
    print("  时间：%s ~ %s" % (dates[0], dates[-1]))
    print("  一手+二手一致 %d，金额不一致 %d，仅二手 %d" % (both_ok, mismatch, em_only))
    kinds = {}
    for r in ledger:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    print("  窗口类型：", kinds)
    print("  文件：data/exo_series_point.csv / oil_ndrc_index.csv / exo_series_evidence.csv")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-net", action="store_true")
    a = ap.parse_args()
    sys.exit(build(a.no_net))
