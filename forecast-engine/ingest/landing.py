# -*- coding: utf-8 -*-
"""落地区扫描：识别可入库的表格文件，其余登记为“待确认”。

落地区固定为 forecast-engine/share-files。该目录同时存放任务索引、报告和
任务子目录，因此规则收敛为：
- 只看落地区根目录下的文件，不进子目录；
- 只认 .xlsx/.xls/.csv/.tsv 这类能解析表结构的文件；
- .md/.docx/.pdf/.pptx/.html 等文档与报告一律忽略；
- 其余认不出的文件不静默跳过，进“待确认”清单。
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Any

TABLE_EXT = {".xlsx", ".xlsm", ".xls", ".csv", ".tsv"}
IGNORED_EXT = {
    ".md", ".doc", ".docx", ".pdf", ".ppt", ".pptx", ".html", ".htm",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".log", ".pyc",
    ".py", ".ps1", ".cmd", ".bat", ".json", ".ipynb",
}

_ENERGY_HINTS = {"新能源类型", "能源类型", "动力类型"}
_MODEL_HINTS = {"车型", "车型名称", "车系", "通用名称", "产品型号"}
_PROVINCE_HINTS = {"使用省份", "省份", "省"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _norm(value: Any) -> str:
    if value is None:
        return ""
    return unicodedata.normalize("NFKC", str(value)).strip()


def _csv_rows(path: Path):
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"{path.name} 无法按 UTF-8/GB18030 解码")
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    return csv.reader(io.StringIO(text), delimiter=delimiter)


def _xlsx_sheet_rows(path: Path):
    """返回每个工作表的 (sheet_title, rows_iterator)。调用方负责 close。"""
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    return workbook


def read_header(path: Path) -> dict[str, Any]:
    """只读表头，用于扫描阶段快速识别；不会整表加载。"""
    suffix = path.suffix.lower()
    if suffix in (".csv", ".tsv"):
        rows = _csv_rows(path)
        header = [_norm(v) for v in next(rows, [])]
        return {"header": [h for h in header if h], "sheet": None}
    workbook = _xlsx_sheet_rows(path)
    try:
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows(values_only=True, max_row=1):
                header = [_norm(v) for v in row]
                header = [h for h in header if h]
                if header:
                    return {"header": header, "sheet": sheet.title}
        return {"header": [], "sheet": None}
    finally:
        workbook.close()


# ---------------------------------------------------------------------------
# 结构签名 → 数据源卡
# ---------------------------------------------------------------------------

def classify(header: list[str], cards: list[dict[str, Any]]) -> str | None:
    """按表头结构与数据源卡 parser 匹配，返回 card_id。"""
    names = set(header)
    for card in cards:
        if card.get("parser") == "insurance_detail_full" and {
            "年", "月", "车型", "新能源类型", "数量", "企业简称",
        } <= names:
            return card["card_id"]
    for card in cards:
        parser = card.get("parser")
        if parser == "insurance_detail" and {
            "企业简称", "年", "月", "车型", "新能源类型", "数量",
        } <= names:
            return card["card_id"]
    for card in cards:
        parser = card.get("parser")
        if parser == "model_energy_5field" and {"年", "月", "车型", "数量"} <= names \
                and names & _ENERGY_HINTS:
            return card["card_id"]
        if parser == "province_retail" and names & _PROVINCE_HINTS and "数量" in names:
            return card["card_id"]
        if parser == "wide_month_model":
            first = header[0] if header else ""
            if re.search(r"月|日期|月份|年月", first) and len(header) >= 3 \
                    and not (names & _PROVINCE_HINTS) and "数量" not in names:
                return card["card_id"]
    return None


def guess_kind(header: list[str]) -> str:
    names = set(header)
    if names & _PROVINCE_HINTS and ("数量" in names or "销量" in names):
        return "疑似分省零售/上险明细（省份×月份×动力/系别）"
    if names & _MODEL_HINTS and ({"年", "月"} <= names) and ("数量" in names or "销量" in names):
        return "疑似车型月度销量明细"
    if names & {"口碑", "评分", "评论", "好评", "差评"}:
        return "疑似口碑明细"
    if names & {"政策", "补贴", "公告", "优惠"}:
        return "疑似政策/权益记录"
    if "数量" in names or "销量" in names:
        return "疑似销量类表格，但结构未登记"
    return "未识别表格，表头与已登记数据源卡都不匹配"


# ---------------------------------------------------------------------------
# 扫描
# ---------------------------------------------------------------------------

def scan(landing_dir: Path, cards: list[dict[str, Any]]) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    ignored: list[str] = []
    for path in sorted(landing_dir.iterdir()):
        if path.is_dir():
            continue
        suffix = path.suffix.lower()
        stat = path.stat()
        if suffix in IGNORED_EXT or suffix == "":
            ignored.append(path.name)
            continue
        item = {
            "file_name": path.name,
            "path": str(path),
            "size": stat.st_size,
            "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
            "sha256": sha256_file(path),
        }
        if suffix not in TABLE_EXT:
            item["guess"] = f"未知扩展名 {suffix}"
            pending.append(item)
            continue
        try:
            info = read_header(path)
        except Exception as exc:  # noqa: BLE001 - 扫描不因单文件失败中断
            item["guess"] = f"表头解析失败：{type(exc).__name__}: {str(exc)[:80]}"
            pending.append(item)
            continue
        header = info["header"]
        item["header"] = header[:20]
        item["sheet"] = info["sheet"]
        card_id = classify(header, cards)
        if card_id:
            card = next(c for c in cards if c["card_id"] == card_id)
            item["card_id"] = card_id
            item["card_status"] = card.get("status")
            if card.get("status") == "active":
                candidates.append(item)
            else:
                item["guess"] = (f"疑似{card['name']}（结构命中卡 {card_id}，"
                                 f"状态 {card.get('status')}，未启用自动入库）")
                pending.append(item)
        else:
            item["guess"] = guess_kind(header)
            pending.append(item)

    # 同一张卡、同一表头结构有多份文件时，保留修改时间最新的一份；
    # 结构不同的文件不算“同月同类”，不能互相替换。
    by_signature: dict[tuple[str, tuple[str, ...]], list[dict[str, Any]]] = {}
    for item in candidates:
        key = (item["card_id"], tuple(item.get("header") or []))
        by_signature.setdefault(key, []).append(item)
    superseded: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    for items in by_signature.values():
        items.sort(key=lambda x: (x["mtime"], x["size"]), reverse=True)
        kept.append(items[0])
        for extra in items[1:]:
            extra["guess"] = f"与 {items[0]['file_name']} 结构相同，按最新版覆盖，本文件不参与入库"
            superseded.append(extra)

    kept.sort(key=lambda x: x["file_name"])
    return {
        "landing_dir": str(landing_dir),
        "candidates": kept,
        "superseded": superseded,
        "pending": sorted(pending, key=lambda x: x["file_name"]),
        "ignored_count": len(ignored),
        "ignored_files": sorted(ignored),
    }
