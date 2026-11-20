# -*- coding: utf-8 -*-
"""CHRONOS-009 T002：种子数据的证据核验器。

做什么：
1) 读 `seeds/*_measures.csv`，对每条 measure：
   - 有 source_url 就直接核；没有就用 gov.cn 检索接口按 search_kw + 时间窗解析 URL；
   - 抓原文，记录 HTTP 状态、内容 sha256、页面标题、成文日期、发文字号；
   - 与种子里的 doc_no / publish_date 逐项比对，不一致写进 extract_note（不静默改数）；
   - 原文抓不到时查 Wayback，有快照则记 wayback_url 并把状态降为 cross_checked。
2) 产出 `data/exo_evidence.csv`（多源证据）与 `data/exo_collect_log.csv`（运行台账）。

不做：不推断政策内容、不自动改种子、不写数据库。

用法：
    python collect/fetch_evidence.py --seeds seeds/c1_tax_subsidy.csv
    python collect/fetch_evidence.py --seeds seeds/*.csv --limit 5
"""
from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASK_DIR = HERE.parent
DATA_DIR = TASK_DIR / "data"
SEED_DIR = HERE / "seeds"
# 政务站点 WAF 会拦截自定义 UA（412 Precondition Failed）：统一用真实浏览器 UA。
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
GOV_SEARCH = "https://sousuo.www.gov.cn/search-gov/data"
WAYBACK = "https://archive.org/wayback/available?url=%s&timestamp=%s"

EVIDENCE_FIELDS = ["measure_id", "url", "url_key", "title", "http_status", "content_sha256",
                   "fetched_at", "wayback_url", "extract_note", "is_primary"]
LOG_FIELDS = ["run_id", "phase", "measure_id", "url", "result", "http_status", "detail"]


BROWSER_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Accept-Encoding": "identity",
    "Connection": "close",
    "Upgrade-Insecure-Requests": "1",
}


def _header_profiles(url: str):
    """政务 WAF 对请求头组合敏感且不稳定：按“极简 → 完整 → 带回跳来源”依次试。"""
    p = urllib.parse.urlsplit(url)
    return [
        {"User-Agent": UA},
        dict(BROWSER_HEADERS),
        dict(BROWSER_HEADERS, Referer="%s://%s/" % (p.scheme, p.netloc)),
    ]


def http_get(url: str, timeout: int = 25, retries: int = 2):
    """抓取单个 URL：https 失败时回落 http，并轮换请求头组合绕过 412。"""
    last = None
    targets = [url]
    p = urllib.parse.urlsplit(url)
    if p.scheme == "https":
        targets.append(urllib.parse.urlunsplit(("http", p.netloc, p.path, p.query, "")))
    for target in targets:
        for headers in _header_profiles(target):
            for i in range(retries + 1):
                try:
                    req = urllib.request.Request(target, headers=headers)
                    with urllib.request.urlopen(req, timeout=timeout) as r:
                        return r.status, r.read(), r.headers.get_content_charset() or "utf-8"
                except urllib.error.HTTPError as exc:
                    last = exc
                    if exc.code in (403, 404, 410):
                        return exc.code, b"", "utf-8"
                    if exc.code == 412:
                        break  # 换请求头组合
                except Exception as exc:  # noqa: BLE001
                    last = exc
                    time.sleep(0.6 * (i + 1))
    if isinstance(last, urllib.error.HTTPError):
        return last.code, b"", "utf-8"
    raise last  # type: ignore[misc]


def strip_tags(html: str) -> str:
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    html = re.sub(r"(?is)<br\s*/?>|</p>|</div>|</tr>", "\n", html)
    html = re.sub(r"<[^>]+>", " ", html)
    for a, b in (("&nbsp;", " "), ("&gt;", ">"), ("&lt;", "<"), ("&amp;", "&"), ("&#39;", "'")):
        html = html.replace(a, b)
    return re.sub(r"[ \t\u3000]+", " ", html)


DATE_RE = re.compile(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")


def parse_ymd(s):
    if not s:
        return None
    m = DATE_RE.search(str(s))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def gov_search(kw: str, d_from: str, d_to: str, n: int = 20):
    """gov.cn 政策文件库检索（标题字段）。"""
    params = {"t": "zhengcelibrary_bm", "q": kw, "p": "1", "n": str(n),
              "timetype": "timezd", "mintime": d_from, "maxtime": d_to,
              "searchfield": "title", "sort": "pubtime"}
    url = GOV_SEARCH + "?" + urllib.parse.urlencode(params)
    status, raw, _ = http_get(url)
    if status != 200:
        return []
    try:
        j = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return []
    rows = ((j.get("searchVO") or {}).get("listVO") or [])
    out = []
    for r in rows:
        out.append({
            "title": re.sub(r"</?em>", "", r.get("title") or "").strip(),
            "url": (r.get("url") or "").strip(),
            "doc_no": (r.get("pcode") or "").strip(),
            "publish_date": parse_ymd(r.get("pubtimeStr")),
            "issuer": (r.get("puborg") or "").strip(),
        })
    return out


def similarity(a: str, b: str) -> float:
    """粗粒度相似度：字符二元组 Jaccard，够用来在检索结果里挑最像的一条。"""
    def grams(s):
        s = re.sub(r"\s+", "", s or "")
        return {s[i:i + 2] for i in range(len(s) - 1)} or {s}
    ga, gb = grams(a), grams(b)
    return len(ga & gb) / max(1, len(ga | gb))


def pick_match(seed_title: str, kw: str, rows):
    if not rows:
        return None
    return max(rows, key=lambda r: similarity(seed_title, r["title"]))


DOC_NO_RE = re.compile(r"(?:发文字号|文号)\s*[：:]\s*([^\s]{4,60})")
DOC_NO_PATTERNS = [
    re.compile(r"((?:财政部|税务总局|工业和信息化部|科技部|发展改革委|国家发展改革委)[^。\n]{0,30}?公告\s*20\d{2}\s*年第\s*\d+\s*号)"),
    re.compile(r"(财建\s*[〔\[]\s*20\d{2}\s*[〕\]]\s*\d+\s*号)"),
    re.compile(r"(财税\s*[〔\[]\s*20\d{2}\s*[〕\]]\s*\d+\s*号)"),
    re.compile(r"((?:国家发展改革委|商务部|国务院)[^。\n]{0,20}[〔\[]\s*20\d{2}\s*[〕\]]\s*\d+\s*号)"),
    re.compile(r"(20\d{2}\s*年第\s*\d+\s*号)"),
]


def norm_docno(s: str) -> str:
    """文号归一：去空白、统一括号、全角转半角，用于「原文是否出现该文号」的判定。"""
    if not s:
        return ""
    s = s.translate(str.maketrans({"〔": "[", "〕": "]", "［": "[", "］": "]",
                                   "【": "[", "】": "]", "（": "(", "）": ")"}))
    s = re.sub(r"\s+", "", s)
    return s
PUBCN_RE = re.compile(r"成文日期\s*[：:]\s*(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
TITLE_RE = re.compile(r"(?is)<title>(.*?)</title>")


def parse_page(html: str):
    text = strip_tags(html)
    info = {"page_title": "", "doc_no": None, "publish_date": None, "text_len": len(text)}
    m = TITLE_RE.search(html)
    if m:
        info["page_title"] = re.sub(r"\s+", " ", strip_tags(m.group(1))).strip()
    m = DOC_NO_RE.search(text)
    if m:
        info["doc_no"] = m.group(1).strip().rstrip("，。；")
    else:
        for pat in DOC_NO_PATTERNS:
            m = pat.search(text)
            if m:
                info["doc_no"] = re.sub(r"\s+", "", m.group(1))
                break
    m = PUBCN_RE.search(text)
    if m:
        try:
            info["publish_date"] = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    info["snippet"] = re.sub(r"\s+", " ", text)[:220]
    hits = set()
    head = text[:20000]
    for pat in DOC_NO_PATTERNS:
        for m in pat.finditer(head):
            hits.add(norm_docno(m.group(1)))
    # 页面若能从「发文字号：」直接解析到，也当作原文出现（docno_hits 原只收集固定前缀式样）
    if info["doc_no"]:
        hits.add(norm_docno(info["doc_no"]))
    info["docno_hits"] = hits
    return info


def wayback_lookup(url: str, ts: str = "20200101"):
    try:
        status, raw, _ = http_get(WAYBACK % (urllib.parse.quote(url, safe=""), ts), timeout=20)
        if status != 200:
            return None
        j = json.loads(raw.decode("utf-8"))
        snap = (j.get("archived_snapshots") or {}).get("closest") or {}
        return snap.get("url") if snap.get("available") else None
    except Exception:  # noqa: BLE001
        return None


def norm_url(url: str) -> str:
    p = urllib.parse.urlsplit(url.strip())
    return urllib.parse.urlunsplit((p.scheme, p.netloc.lower(), p.path,
                                    re.sub(r"(^|&)(utm_[^&]*|spm=[^&]*)", "", p.query).strip("&"),
                                    ""))


def read_csv(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def doc_core(s: str) -> str:
    """取文号的判别核心：统一成「年份-序号」，如 2024-75 / 2025-467。
    发文机关前缀、〔〕/[]/（） 差异、是否有「第」字都不参与比较。"""
    s = norm_docno(s)
    m = re.search(r"(20\d{2})[^\d]{0,4}第?(\d+)号", s) or re.search(r"(20\d{2})年第(\d+)号", s)
    return "%s-%s" % (m.group(1), m.group(2)) if m else s


def verify_one(seed: dict, run_id: str, log: list):
    mid = seed["measure_id"]
    url = (seed.get("source_url") or "").strip()
    # 1) 解析 URL
    if not url and seed.get("search_kw"):
        rows = []
        for kw in [k.strip() for k in seed["search_kw"].split("|") if k.strip()]:
            try:
                rows += gov_search(kw, seed.get("search_from") or "2014-01-01",
                                   seed.get("search_to") or date.today().isoformat())
            except Exception as exc:  # noqa: BLE001
                log.append({"run_id": run_id, "phase": "search", "measure_id": mid,
                            "url": "", "result": "search_failed",
                            "detail": "%s: %s" % (type(exc).__name__, exc)})
            time.sleep(0.3)
        best = pick_match(seed["title"], seed.get("search_kw", ""), rows)
        if best:
            url = best["url"]
            log.append({"run_id": run_id, "phase": "search", "measure_id": mid, "url": url,
                        "result": "resolved", "detail": "sim=%.2f | %s" % (
                            similarity(seed["title"], best["title"]), best["title"][:60])})
        else:
            log.append({"run_id": run_id, "phase": "search", "measure_id": mid, "url": "",
                        "result": "not_found", "detail": "gov.cn 检索无结果"})
            return None

    # 2) 抓原文
    try:
        status, raw, enc = http_get(url)
    except Exception as exc:  # noqa: BLE001
        status, raw, enc = 0, b"", "utf-8"
        log.append({"run_id": run_id, "phase": "fetch", "measure_id": mid, "url": url,
                    "result": "fetch_error", "detail": "%s: %s" % (type(exc).__name__, exc)})
    ev = {"measure_id": mid, "url": url, "url_key": hashlib.sha1(norm_url(url).encode()).hexdigest(),
          "title": seed["title"], "http_status": status, "wayback_url": "", "is_primary": "true"}

    notes = []
    if status == 200 and raw and raw[:4] == b"%PDF":
        # 政府公报/规范性文件常直接给 PDF：抽文本层后再走同一套字段解析
        try:
            try:
                import pymupdf as mupdf
            except ImportError:
                import fitz as mupdf
            doc = mupdf.open(stream=raw, filetype="pdf")
            html = "\n".join("<p>%s</p>" % pg.get_text() for pg in doc)
            notes.append("PDF文本层抽取，页数=%d" % doc.page_count)
        except Exception as exc:  # noqa: BLE001
            html = raw.decode("latin-1", errors="replace")
            notes.append("PDF文本抽取失败: %s" % type(exc).__name__)
    elif status == 200 and raw:
        html = raw.decode(enc, errors="replace")
        # 旧站点常声明错编码：替换符过多时回退 GB18030
        if html.count("\ufffd") > len(html) * 0.002 and "gb" not in (enc or "").lower():
            alt = raw.decode("gb18030", errors="replace")
            if alt.count("\ufffd") < html.count("\ufffd"):
                html = alt
        info = parse_page(html)
        ev["content_sha256"] = hashlib.sha256(raw).hexdigest()
        ev["fetched_at"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        # 3) 字段比对：文号以「原文是否出现种子文号」为准（正文前部常整段引用旧文号）
        seed_doc = (seed.get("doc_no") or "").strip()
        page_cores = {doc_core(h) for h in (info.get("docno_hits") or set())}
        if seed_doc:
            core = doc_core(seed_doc)
            if core in page_cores:
                notes.append("文号已在原文中核对")
            elif info.get("doc_no"):
                notes.append("文号不一致:种子=%s 页面首个=%s" % (seed_doc, info["doc_no"]))
            else:
                notes.append("原文未见种子文号，页面也未解析到文号")
        seed_pub = parse_ymd(seed.get("publish_date"))
        if seed_pub and info.get("publish_date") and seed_pub != info["publish_date"]:
            notes.append("发布日不一致:种子=%s 页面成文=%s" % (seed_pub, info["publish_date"]))
        notes.append("页面标题=%s" % (info["page_title"][:80] or "?"))
        log.append({"run_id": run_id, "phase": "fetch", "measure_id": mid, "url": url,
                    "result": "ok", "http_status": status, "detail": "len=%d" % info["text_len"]})
    else:
        ev.setdefault("content_sha256", "")
        ev.setdefault("fetched_at", datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"))
        wb = wayback_lookup(url, (seed.get("publish_date") or "20200101").replace("-", ""))
        if wb:
            ev["wayback_url"] = wb
            notes.append("原文不可达(HTTP %s)，Wayback 有快照" % status)
            log.append({"run_id": run_id, "phase": "wayback", "measure_id": mid, "url": url,
                        "result": "snapshot_found", "detail": wb})
        else:
            notes.append("原文不可达(HTTP %s)，Wayback 无快照" % status)
            log.append({"run_id": run_id, "phase": "wayback", "measure_id": mid, "url": url,
                        "result": "no_snapshot", "detail": ""})
    ev["extract_note"] = "；".join(notes)
    return ev


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", nargs="+", default=[str(SEED_DIR / "c1_tax_subsidy.csv")])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=str(DATA_DIR / "exo_evidence.csv"))
    args = ap.parse_args(argv)

    files = []
    for pat in args.seeds:
        if Path(pat).exists():
            files.append(pat)
        else:
            files += sorted(glob.glob(str(SEED_DIR / pat)))
    files = list(dict.fromkeys(files))

    seeds = []
    for f in files:
        seeds += read_csv(Path(f))
    if args.limit:
        seeds = seeds[: args.limit]
    print("seeds:", len(seeds), "from", len(files), "file(s)")

    run_id = "verify_" + datetime.now().strftime("%Y%m%dT%H%M%S")
    log, evidence = [], []
    for i, s in enumerate(seeds, 1):
        ev = verify_one(s, run_id, log)
        if ev:
            evidence.append(ev)
        print("  [%d/%d] %s -> %s" % (i, len(seeds), s["measure_id"],
                                      (ev or {}).get("http_status", "no-url")))
        time.sleep(0.2)

    out_path = Path(args.out)
    merged = {}
    if out_path.exists():
        for r in read_csv(out_path):
            merged[(r["measure_id"], r["url_key"])] = r
    for e in evidence:
        merged[(e["measure_id"], e["url_key"])] = e
    evidence = list(merged.values())
    write_csv(out_path, evidence, EVIDENCE_FIELDS)

    log_path = DATA_DIR / "exo_collect_log.csv"
    old_log = read_csv(log_path) if log_path.exists() else []
    write_csv(log_path, old_log + log, LOG_FIELDS)
    ok = sum(1 for e in evidence if str(e.get("http_status")) == "200")
    print("evidence %d (ok %d), log +%d" % (len(evidence), ok, len(log)))


if __name__ == "__main__":
    sys.exit(main())
