# -*- coding: utf-8 -*-
"""CHRONOS-009：幅度参数的值级核验（正文 + 附件 + 数值变体）。

对每条 (measure_id, param)：
- 语料 = 原文页全文 + 该 measure 全部附件的抽取文本（data/attachments/<mid>/*.txt）；
- 先找 verify_token；找不到再找数值变体（35000 → "3.5"、"3.5万元"），带数字边界避免 13.5 误命中；
- 输出 data/exo_value_check.csv：found / matched_by / corpus（page|attachment）/ note。

找不到不等于数据错：只进清单，不自动改数。

用法：python collect/check_values.py seeds/c1_values.csv
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from fetch_evidence import DATA_DIR, http_get, read_csv, strip_tags, write_csv

FIELDS = ["measure_id", "param_key", "qualifier", "param_value", "unit", "verify_token",
          "found", "matched_by", "corpus", "url", "note"]


def num_variants(v: str, unit: str):
    v = (v or "").strip()
    out = []
    try:
        f = float(v)
    except ValueError:
        return out
    if unit in ("yuan", "yuan_per_kwh") and f >= 1000:
        wan = f / 10000
        s = ("%.4f" % wan).rstrip("0").rstrip(".")
        out += [s + "万元", s]
    if unit in ("万元", "wan") and f >= 0.1:
        yuan = "%g" % round(f * 10000, 2)
        out += [yuan + "元", yuan]
    out.append(("%g" % f))
    return list(dict.fromkeys(out))


def pdf_text(raw: bytes) -> str:
    """源 URL 本身是 PDF 时直接抽文本；扫描件（无文本层）返回空串。"""
    try:
        try:
            import pymupdf as mupdf
        except ImportError:
            import fitz as mupdf
        doc = mupdf.open(stream=raw, filetype="pdf")
        return "\n".join(pg.get_text() for pg in doc)
    except Exception:  # noqa: BLE001
        return ""


def find_num(text: str, s: str):
    pat = r"(?<![\d.])" + re.escape(s) + r"(?![\d])"
    return re.search(pat, text) is not None


def main(values_file: str):
    p = Path(values_file)
    values = read_csv(p if p.exists() else Path(__file__).parent / values_file)
    ev = {r["measure_id"]: r for r in read_csv(DATA_DIR / "exo_evidence.csv")}
    cache, out = {}, []

    for v in values:
        mid = v["measure_id"]
        url = (ev.get(mid) or {}).get("url", "")
        if mid not in cache:
            page_text = ""
            if url:
                try:
                    st, raw, enc = http_get(url)
                    if st == 200 and raw[:4] == b"%PDF":
                        page_text = pdf_text(raw)
                    else:
                        html = raw.decode(enc, errors="replace")
                        if html.count("\ufffd") > len(html) * 0.002:
                            html = raw.decode("gb18030", errors="replace")
                        page_text = strip_tags(html) if st == 200 else ""
                except Exception:  # noqa: BLE001
                    page_text = ""
            att_text, att_files = "", []
            adir = DATA_DIR / "attachments" / mid
            if adir.exists():
                for f in sorted(adir.glob("*.txt")):
                    att_text += "\n" + f.read_text(encoding="utf-8", errors="ignore")
                    att_files.append(f.name)
            cache[mid] = (page_text, att_text, att_files)

        page_text, att_text, att_files = cache[mid]
        # 网页常把“0.5 万元”“1.5 万 元”拆开排版：去空白后再做一次字面匹配。
        page_flat = re.sub(r"\s+", "", page_text)
        att_flat = re.sub(r"\s+", "", att_text)
        token = v.get("verify_token") or ""
        found, matched_by, corpus = False, "", ""

        if token and token in page_text:
            found, matched_by, corpus = True, "token", "page"
        elif token and token in att_text:
            found, matched_by, corpus = True, "token", "attachment"
        elif token and token in page_flat:
            found, matched_by, corpus = True, "token-flat", "page"
        elif token and token in att_flat:
            found, matched_by, corpus = True, "token-flat", "attachment"
        else:
            for cand in num_variants(v.get("param_value"), v.get("unit")):
                if find_num(page_text, cand) or find_num(page_flat, cand):
                    found, matched_by, corpus = True, "num:" + cand, "page"
                    break
                if find_num(att_text, cand) or find_num(att_flat, cand):
                    found, matched_by, corpus = True, "num:" + cand, "attachment"
                    break

        note = "" if found else "正文与附件均未命中该数值，需人工确认（附件缺失/表格为图片/口径不同）"
        out.append({**v, "found": "true" if found else "false", "matched_by": matched_by,
                    "corpus": corpus, "url": url, "note": note})

    write_csv(DATA_DIR / "exo_value_check.csv", out, FIELDS)
    bad = [o for o in out if o["found"] != "true"]
    print("values %d, found %d, not_found %d" % (len(out), len(out) - len(bad), len(bad)))
    for o in bad:
        print("  MISS", o["measure_id"], o["param_key"], o["qualifier"], "|", o["verify_token"])


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "seeds/c1_values.csv")
