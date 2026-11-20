# -*- coding: utf-8 -*-
"""CHRONOS-009：附件解析（补核 pending 幅度参数）。

对每条已核验 measure 的原文页：
  1) 抽附件链接（pdf/doc/docx/xls/xlsx），下载到 data/attachments/<measure_id>/；
  2) 按格式抽文本：docx 逐段+逐单元格；pdf 用 PyMuPDF 取文本层；doc 用 olefile 取 WordDocument 流做启发式解码；
  3) 写 data/attachments/manifest.csv（含每份附件的状态、文本长度、抽取方式、失败原因）。

失败不静默：status=failed 且 note 写清卡在什么格式/加密/无文本层。

用法：python collect/extract_attachments.py [--only cn_nev_subsidy_2016_2020]
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_evidence import DATA_DIR, http_get, read_csv, write_csv  # noqa: E402

ATT_DIR = DATA_DIR / "attachments"
MANIFEST = ["measure_id", "file", "url", "bytes", "status", "method", "text_len", "note"]
EXTS = (".pdf", ".doc", ".docx", ".xls", ".xlsx")


def find_attachments(html: str, page_url: str):
    links = re.findall(r'href=["\']([^"\']+\.(?:pdf|docx?|xlsx?))["\']', html, re.I)
    out = []
    for l in dict.fromkeys(links):
        out.append(urllib.parse.urljoin(page_url, l))
    return out


def extract_docx(path: Path) -> str:
    import docx
    doc = docx.Document(str(path))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for t in doc.tables:
        for row in t.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            parts.append(" | ".join(cells))
    return "\n".join(parts)


def extract_pdf(path: Path) -> str:
    import pymupdf
    doc = pymupdf.open(str(path))
    parts = []
    for page in doc:
        parts.append(page.get_text("text"))
    doc.close()
    return "\n".join(parts)


def extract_doc(path: Path) -> str:
    """Word97 二进制：取 WordDocument 流，按 utf-16le / gb18030 双路解码后取可读片段。"""
    import olefile
    if not olefile.isOleFile(str(path)):
        raise ValueError("不是 OLE 复合文档，可能是 RTF 或伪 .doc")
    ole = olefile.OleFileIO(str(path))
    if not ole.exists("WordDocument"):
        ole.close()
        raise ValueError("缺少 WordDocument 流")
    raw = ole.openstream("WordDocument").read()
    ole.close()
    best = ""
    for enc in ("utf-16le", "utf-16be", "gb18030"):
        try:
            t = raw.decode(enc, errors="ignore")
        except Exception:  # noqa: BLE001
            continue
        # 表格单元格常只有 1-3 个字符（如 2.5），纯数字段单独保留
        runs = re.findall(r"[\u4e00-\u9fa5A-Za-z0-9，。、；：（）%./\-— ]{2,}", t)
        keep = [r.strip() for r in runs
                if re.search(r"[\u4e00-\u9fa5]", r) or re.fullmatch(r"\d+(?:\.\d+)?", r.strip())]
        cand = "\n".join(k for k in keep if k)
        if len(cand) > len(best):
            best = cand
    if len(best) < 100:
        raise ValueError("二进制解码未取到足够正文（可能为压缩/加密的 Word 文档）")
    return best


def extract(path: Path) -> tuple[str, str]:
    suf = path.suffix.lower()
    if suf == ".docx":
        return extract_docx(path), "python-docx"
    if suf == ".pdf":
        return extract_pdf(path), "pymupdf"
    if suf == ".doc":
        return extract_doc(path), "olefile-word97"
    if suf in (".xlsx", ".xls"):
        import pandas as pd
        sheets = pd.read_excel(path, sheet_name=None, header=None)
        parts = []
        for name, df in sheets.items():
            parts.append("[sheet] " + str(name))
            for _, row in df.iterrows():
                parts.append(" | ".join("" if pd.isna(v) else str(v) for v in row.tolist()))
        return "\n".join(parts), "pandas-excel"
    raise ValueError("不支持的格式 " + suf)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=None)
    args = ap.parse_args(argv)

    ev = read_csv(DATA_DIR / "exo_evidence.csv")
    ATT_DIR.mkdir(parents=True, exist_ok=True)
    manifest = []

    for r in ev:
        mid = r["measure_id"]
        if args.only and mid != args.only:
            continue
        page = r["url"]
        try:
            st, raw, enc = http_get(page)
            html = raw.decode(enc, errors="replace")
            if html.count("\ufffd") > len(html) * 0.002:
                html = raw.decode("gb18030", errors="replace")
        except Exception as exc:  # noqa: BLE001
            manifest.append({"measure_id": mid, "file": "", "url": page, "bytes": 0,
                             "status": "page_failed", "method": "", "text_len": 0, "note": str(exc)})
            continue
        links = find_attachments(html, page)
        if not links:
            manifest.append({"measure_id": mid, "file": "", "url": page, "bytes": 0,
                             "status": "no_attachment", "method": "", "text_len": 0,
                             "note": "页面无 pdf/doc/xls 附件链接"})
            continue
        outdir = ATT_DIR / mid
        outdir.mkdir(parents=True, exist_ok=True)
        for i, u in enumerate(links, 1):
            name = Path(urllib.parse.unquote(urllib.parse.urlsplit(u).path)).name or ("att%d" % i)
            if not name.lower().endswith(EXTS):
                name += ".bin"
            fp = outdir / ("%02d_%s" % (i, name))
            try:
                ast, araw, _ = http_get(u)
                if ast != 200 or not araw:
                    raise ValueError("HTTP %s" % ast)
                fp.write_bytes(araw)
                text, method = extract(fp)
                (outdir / (fp.name + ".txt")).write_text(text, encoding="utf-8")
                manifest.append({"measure_id": mid, "file": str(fp), "url": u, "bytes": len(araw),
                                 "status": "ok", "method": method, "text_len": len(text), "note": ""})
                print("  ok  ", mid, fp.name, method, len(text))
            except Exception as exc:  # noqa: BLE001
                manifest.append({"measure_id": mid, "file": str(fp), "url": u, "bytes": 0,
                                 "status": "failed", "method": "", "text_len": 0,
                                 "note": "%s: %s" % (type(exc).__name__, exc)})
                print("  fail", mid, fp.name, type(exc).__name__, exc)

    write_csv(DATA_DIR / "attachments_manifest.csv", manifest, MANIFEST)
    ok = sum(1 for m in manifest if m["status"] == "ok")
    print("attachments: %d handled, %d ok, %d failed/other" % (len(manifest), ok, len(manifest) - ok))


if __name__ == "__main__":
    main(sys.argv[1:] if len(sys.argv) > 1 else None)
