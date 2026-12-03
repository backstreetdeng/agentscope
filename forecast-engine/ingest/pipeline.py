# -*- coding: utf-8 -*-
"""入库管道：识别结构 → 按数据源卡校验 → 与库内重叠月逐格比对 → 一致才增量入库。

安全约束：
- 只有重叠月份逐格一致（容差 0）才继续；任何不一致立即停写并报警。
- 默认只允许新增“晚于库内最新月”的月份；早于库内起始月的历史月需显式 --allow-history。
- 同一张卡同月多份文件由扫描层保留最新版，旧文件记 superseded，不重复累加。
- 只对车型月销量两条链路开放写入；其他数据源仅登记，parser=None。
"""
from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

from . import datacard

ENERGY_ALIASES = {
    "纯电动": "纯电动",
    "插电式混合动力": "插电式混合动力",
    "插电式": "插电式混合动力",
    "增程式": "插电式混合动力",
    "常规混合动力": "常规混合动力",
    "传统燃料": "传统燃料",
    "燃料电池": "燃料电池",
    "氢燃料": "燃料电池",
}

REQUIRED_5FIELD = ("年", "月", "车型", "新能源类型", "数量")


# ---------------------------------------------------------------------------
# 通用解析工具
# ---------------------------------------------------------------------------

def _norm(value: Any) -> str:
    if value is None:
        return ""
    return unicodedata.normalize("NFKC", str(value)).strip()


def model_key(value: Any) -> str:
    return "".join(_norm(value).split()).casefold()


def _ym(year: Any, month: Any) -> str:
    if isinstance(year, bool) or isinstance(month, bool):
        raise ValueError("年月不能是布尔值")
    year, month = int(year), int(month)
    if not 1900 <= year <= 2200 or not 1 <= month <= 12:
        raise ValueError(f"年月越界：{year}-{month}")
    return f"{year:04d}-{month:02d}"


def _ym_from_cell(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        text = str(int(value))
        if re.fullmatch(r"\d{6}", text):
            return _ym(text[:4], text[4:])
    match = re.fullmatch(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*月?", _norm(value))
    if not match:
        raise ValueError(f"无法识别的月份：{value!r}")
    return _ym(match.group(1), match.group(2))


def month_shift(ym: str, delta: int) -> str:
    year, month = map(int, ym.split("-"))
    index = year * 12 + (month - 1) + delta
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def months_between(older: str, newer: str) -> int:
    """newer 落后 older 的月数（older > newer 时为正）。"""
    oy, om = map(int, older.split("-"))
    ny, nm = map(int, newer.split("-"))
    return (oy * 12 + om) - (ny * 12 + nm)


def _int_quantity(value: Any, row_number: int) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"第 {row_number} 行数量不是数字")
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            raise ValueError(f"第 {row_number} 行数量为空")
        value = float(text)
    number = float(value)
    if number < 0 or number != int(number):
        raise ValueError(f"第 {row_number} 行数量不是非负整数：{value!r}")
    return int(number)


def _csv_rows(path: Path):
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"{path.name} 无法解码")
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    return [[_norm(v) for v in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


@contextmanager
def table_sheets(path: Path):
    """统一 CSV/XLSX 的读取入口，yield [(header, rows_iterator), ...]。"""
    suffix = path.suffix.lower()
    if suffix in (".csv", ".tsv"):
        rows = _csv_rows(path)
        header = rows[0] if rows else []
        yield [(header, iter(rows[1:]))]
        return
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheets = []
        for sheet in workbook.worksheets:
            iterator = sheet.iter_rows(values_only=True)
            header = [_norm(v) for v in next(iterator, [])]
            sheets.append((header, iterator))
        yield sheets
    finally:
        workbook.close()


def _pick_sheet(sheets, required: Iterable[str]):
    required = set(required)
    for header, rows in sheets:
        if required <= set(header):
            return header, rows
    raise ValueError(f"表头缺少必需字段：{sorted(required)}")


# ---------------------------------------------------------------------------
# 解析器
# ---------------------------------------------------------------------------

def parse_model_energy(path: Path) -> dict[str, Any]:
    with table_sheets(path) as sheets:
        header, rows = _pick_sheet(sheets, REQUIRED_5FIELD)
        index = {name: header.index(name) for name in REQUIRED_5FIELD}
        grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
        raw = duplicates = 0
        for row_number, row in enumerate(rows, start=2):
            if not any(v is not None and _norm(v) for v in row):
                continue
            raw += 1
            energy = ENERGY_ALIASES.get(_norm(row[index["新能源类型"]]))
            if not energy:
                raise ValueError(f"第 {row_number} 行新能源类型不在约定取值内：{row[index['新能源类型']]!r}")
            model = _norm(row[index["车型"]])
            if not model:
                raise ValueError(f"第 {row_number} 行车型为空")
            month = _ym(row[index["年"]], row[index["月"]])
            quantity = _int_quantity(row[index["数量"]], row_number)
            key = (model_key(model), energy, month)
            item = grouped.get(key)
            if item is None:
                grouped[key] = {"model_key": key[0], "model": model, "energy_type": energy,
                                "month": month, "sales": quantity, "source_rows": [row_number]}
            else:
                item["sales"] += quantity
                item["source_rows"].append(row_number)
                duplicates += 1
    records = sorted(grouped.values(), key=lambda r: (r["month"], r["model_key"], r["energy_type"]))
    return _summary("model_energy_5field", records, raw, duplicates)


def parse_wide_month_model(path: Path) -> dict[str, Any]:
    with table_sheets(path) as sheets:
        picked = None
        for header, rows in sheets:
            if header and re.search(r"月|日期|月份|年月", header[0]) and len(
                    [name for name in header[1:] if name]) >= 1:
                picked = (header, rows)
                break
        if picked is None:
            raise ValueError("没有找到“首列为月份、其余列为车型”的工作表")
        header, rows = picked
        models = [(idx, name) for idx, name in enumerate(header) if idx > 0 and name]
        if not models:
            raise ValueError("除月份列外没有车型列")
        counters = {name: 0 for _, name in models}
        records: list[dict[str, Any]] = []
        raw = 0
        for row_number, row in enumerate(rows, start=2):
            if not any(v is not None and _norm(v) for v in row):
                continue
            month = _ym_from_cell(row[0])
            for idx, name in models:
                if idx >= len(row):
                    continue
                value = row[idx]
                if value is None or _norm(value) == "":
                    continue
                quantity = _int_quantity(value, row_number)
                counters[name] += 1
                records.append({"model": name, "model_key": model_key(name), "month": month,
                                "sales": quantity, "month_index": counters[name]})
                raw += 1
    records.sort(key=lambda r: (r["month"], r["model"]))
    return _summary("wide_month_model", records, raw, 0)


def parse_insurance_detail(path: Path) -> dict[str, Any]:
    with table_sheets(path) as sheets:
        header, rows = _pick_sheet(sheets, REQUIRED_5FIELD)
        index = {name: header.index(name) for name in REQUIRED_5FIELD}
        grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
        raw = duplicates = 0
        for row_number, row in enumerate(rows, start=2):
            if not any(v is not None and _norm(v) for v in row):
                continue
            raw += 1
            energy = ENERGY_ALIASES.get(_norm(row[index["新能源类型"]]))
            model = _norm(row[index["车型"]])
            if not energy or not model:
                raise ValueError(f"第 {row_number} 行车型或新能源类型为空/不合法")
            month = _ym(row[index["年"]], row[index["月"]])
            quantity = _int_quantity(row[index["数量"]], row_number)
            key = (model_key(model), energy, month)
            item = grouped.get(key)
            if item is None:
                grouped[key] = {"model_key": key[0], "model": model, "energy_type": energy,
                                "month": month, "sales": quantity, "n_rows": 1}
            else:
                item["sales"] += quantity
                item["n_rows"] += 1
                duplicates += 1
    records = sorted(grouped.values(), key=lambda r: (r["month"], r["model_key"], r["energy_type"]))
    return _summary("insurance_detail", records, raw, duplicates)


PARSERS = {
    "model_energy_5field": parse_model_energy,
    "wide_month_model": parse_wide_month_model,
    "insurance_detail": parse_insurance_detail,
}


def _summary(parser: str, records: list[dict[str, Any]], raw: int, duplicates: int) -> dict[str, Any]:
    if not records:
        raise ValueError("没有解析出任何有效数据")
    months = sorted({r["month"] for r in records})
    return {
        "parser": parser,
        "records": records,
        "raw_rows": raw,
        "duplicate_keys": duplicates,
        "months": months,
        "first_month": months[0],
        "last_month": months[-1],
        "model_count": len({r["model_key"] for r in records}),
        "total": sum(r["sales"] for r in records),
    }


# ---------------------------------------------------------------------------
# 与库内比对
# ---------------------------------------------------------------------------

_ENERGY_SQL = """
SELECT model_key, energy_type, to_char(sales_month, 'YYYY-MM'), sales_volume
FROM public.new_car_monthly_sales_by_energy
WHERE sales_month >= to_date(%s, 'YYYY-MM') AND sales_month <= to_date(%s, 'YYYY-MM')
"""

_LEGACY_SQL = """
SELECT model, to_char(sales_month, 'YYYY-MM'), sales_volume
FROM public.new_car_monthly_sales
WHERE sales_month >= to_date(%s, 'YYYY-MM') AND sales_month <= to_date(%s, 'YYYY-MM')
"""


def load_existing(conn, card: dict[str, Any], first: str, last: str) -> dict[str, Any]:
    with conn.cursor() as cur:
        if card["parser"] == "wide_month_model":
            cur.execute(_LEGACY_SQL, (first, last))
            rows = cur.fetchall()
            values = {(model, month): int(value) for model, month, value in rows}
            months = {month for _, month, _ in rows}
            return {"kind": "legacy", "values": values, "months": months}
        cur.execute(_ENERGY_SQL, (first, last))
        rows = cur.fetchall()
        values = {(key, energy, month): int(value) for key, energy, month, value in rows}
        months = {month for _, _, month, _ in rows}
        return {"kind": "energy", "values": values, "months": months}


def compare(parsed: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    file_months = parsed["months"]
    db_months = sorted(existing["months"])
    if not db_months:
        return {"db_first": None, "db_last": None, "overlap_months": [],
                "new_months": file_months, "history_months": [], "conflicts": [],
                "missing": [], "new_keys": 0, "matched_keys": 0}
    db_first, db_last = db_months[0], db_months[-1]
    overlap = [m for m in file_months if db_first <= m <= db_last]
    new_months = [m for m in file_months if m > db_last]
    history_months = [m for m in file_months if m < db_first]
    conflicts: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    matched = 0
    for record in parsed["records"]:
        month = record["month"]
        if month not in overlap:
            continue
        key = (record["model"], month) if existing["kind"] == "legacy" \
            else (record["model_key"], record["energy_type"], month)
        if key in existing["values"]:
            db_value = existing["values"][key]
            if db_value != record["sales"]:
                conflicts.append({"key": key, "db": db_value, "file": record["sales"]})
            else:
                matched += 1
        elif month in existing["months"]:
            missing.append({"key": key, "file": record["sales"]})
    return {
        "db_first": db_first,
        "db_last": db_last,
        "overlap_months": overlap,
        "new_months": new_months,
        "history_months": history_months,
        "conflicts": conflicts,
        "missing": missing,
        "matched_keys": matched,
        "new_keys": len(parsed["records"]) - matched,
    }


# ---------------------------------------------------------------------------
# 入库
# ---------------------------------------------------------------------------

def new_batch(sha256: str, today: date | None = None) -> str:
    today = today or date.today()
    return f"{today:%Y%m%d}-{sha256[:12]}"


def _insert_energy(conn, parsed: dict[str, Any], months: set[str], card: dict[str, Any],
                   file_name: str, batch: str, sha256: str) -> int:
    rows = []
    for record in parsed["records"]:
        if record["month"] not in months:
            continue
        rows.append((
            record["model_key"], record["model"], record["energy_type"],
            record["month"] + "-01", record["sales"],
            json.dumps({"file": file_name, "n": len(record.get("source_rows") or []) or record.get("n_rows", 1)},
                       ensure_ascii=False),
            batch, file_name, sha256,
        ))
    if not rows:
        return 0
    with conn.cursor() as cur:
        from psycopg2.extras import execute_values

        execute_values(
            cur,
            """INSERT INTO public.new_car_monthly_sales_by_energy
               (model_key, model, energy_type, sales_month, sales_volume, source_rows,
                import_batch, source_name, source_sha256) VALUES %s
               ON CONFLICT (model_key, energy_type, sales_month) DO UPDATE SET
                 model=EXCLUDED.model, sales_volume=EXCLUDED.sales_volume,
                 source_rows=EXCLUDED.source_rows, import_batch=EXCLUDED.import_batch,
                 source_name=EXCLUDED.source_name, source_sha256=EXCLUDED.source_sha256,
                 imported_at=CURRENT_TIMESTAMP""",
            rows, page_size=1000,
        )
        cur.execute(
            "SELECT COUNT(*), COALESCE(SUM(sales_volume),0) FROM public.new_car_monthly_sales_by_energy WHERE import_batch=%s",
            (batch,),
        )
        count, total = cur.fetchone()
    expected = sum(r["sales"] for r in parsed["records"] if r["month"] in months)
    if int(count) != len(rows) or int(total) != expected:
        raise ValueError(f"入库对账失败：库内 {count} 行/{total} 辆，期望 {len(rows)} 行/{expected} 辆")
    return len(rows)


def _insert_legacy(conn, parsed: dict[str, Any], months: set[str], card: dict[str, Any],
                   file_name: str, batch: str, sha256: str) -> int:
    rows = [
        (record["model"], record["month"] + "-01", record["month_index"], record["sales"], batch)
        for record in parsed["records"] if record["month"] in months
    ]
    if not rows:
        return 0
    with conn.cursor() as cur:
        from psycopg2.extras import execute_values

        execute_values(
            cur,
            """INSERT INTO public.new_car_monthly_sales
               (model, sales_month, month_index, sales_volume, import_batch) VALUES %s
               ON CONFLICT (model, sales_month) DO UPDATE SET
                 month_index=EXCLUDED.month_index, sales_volume=EXCLUDED.sales_volume,
                 import_batch=EXCLUDED.import_batch""",
            rows, page_size=1000,
        )
        cur.execute(
            "SELECT COUNT(*), COALESCE(SUM(sales_volume),0) FROM public.new_car_monthly_sales WHERE import_batch=%s",
            (batch,),
        )
        count, total = cur.fetchone()
    expected = sum(r["sales"] for r in parsed["records"] if r["month"] in months)
    if int(count) != len(rows) or int(total) != expected:
        raise ValueError(f"入库对账失败：库内 {count} 行/{total} 辆，期望 {len(rows)} 行/{expected} 辆")
    return len(rows)


def run_card(conn, card: dict[str, Any], path: Path, *, apply: bool = False,
             allow_history: bool = False) -> dict[str, Any]:
    """对单个文件执行一次“校验 → 比对 → 入库”。apply=False 时只读。"""
    if card.get("parser") == "insurance_detail_full":
        from . import detail

        return detail.ingest_detail(conn, card, path, apply=apply)
    if not card.get("parser") or card["parser"] not in PARSERS:
        return {"card_id": card["card_id"], "result": "skipped",
                "reason": f"数据源卡未启用自动入库（parser={card.get('parser')}）"}
    report: dict[str, Any] = {
        "card_id": card["card_id"],
        "name": card["name"],
        "file": str(path),
        "file_name": path.name,
        "target_table": card["target_table"],
    }
    try:
        parsed = PARSERS[card["parser"]](path)
    except Exception as exc:  # noqa: BLE001 - 校验失败要如实报出
        report.update({"result": "invalid", "error": f"{type(exc).__name__}: {exc}"})
        if apply:
            datacard.write_ledger(conn, {
                "card_id": card["card_id"], "file_name": path.name,
                "file_sha256": _sha(path), "file_size": path.stat().st_size,
                "file_mtime": datetime.fromtimestamp(path.stat().st_mtime),
                "result": "invalid", "detail": {"error": report["error"]},
            })
        return report

    report.update({
        "raw_rows": parsed["raw_rows"],
        "records": len(parsed["records"]),
        "models": parsed["model_count"],
        "month_range": [parsed["first_month"], parsed["last_month"]],
        "total_sales": parsed["total"],
        "duplicate_keys": parsed["duplicate_keys"],
    })

    existing = load_existing(conn, card, parsed["first_month"], parsed["last_month"])
    diff = compare(parsed, existing)
    report["compare"] = {
        "db_range": [diff["db_first"], diff["db_last"]],
        "overlap_months": len(diff["overlap_months"]),
        "matched_keys": diff["matched_keys"],
        "conflicts": len(diff["conflicts"]),
        "missing_in_db": len(diff["missing"]),
        "new_months": diff["new_months"],
        "history_months": diff["history_months"],
    }
    if diff["conflicts"] or diff["missing"]:
        report["result"] = "conflict"
        report["conflict_samples"] = (diff["conflicts"][:10] + diff["missing"][:10])
        report["hint"] = "重叠月数据不一致，已停止写入；请确认口径或修正文件后重跑。"
        if apply:
            datacard.write_ledger(conn, {
                "card_id": card["card_id"], "file_name": path.name,
                "file_sha256": _sha(path), "file_size": path.stat().st_size,
                "file_mtime": datetime.fromtimestamp(path.stat().st_mtime),
                "rows_total": parsed["raw_rows"], "result": "conflict",
                "detail": {"conflicts": diff["conflicts"][:50], "missing": diff["missing"][:50]},
            })
        return report

    months_to_write = set(diff["new_months"])
    if allow_history:
        months_to_write |= set(diff["history_months"])
    elif diff["history_months"]:
        report["ignored_history_months"] = diff["history_months"]

    if not months_to_write:
        report["result"] = "unchanged"
        report["message"] = "重叠月逐格一致，且没有晚于库内最新月的新月份，无需入库。"
        if apply:
            datacard.write_ledger(conn, {
                "card_id": card["card_id"], "file_name": path.name,
                "file_sha256": _sha(path), "file_size": path.stat().st_size,
                "file_mtime": datetime.fromtimestamp(path.stat().st_mtime),
                "rows_total": parsed["raw_rows"], "result": "unchanged",
                "detail": {"overlap_months": diff["overlap_months"], "matched": diff["matched_keys"]},
            })
        return report

    batch = new_batch(_sha(path))
    report["batch"] = batch
    report["pending_months"] = sorted(months_to_write)
    if not apply:
        report["result"] = "ready"
        report["dry_run"] = True
        report["message"] = "校验与比对通过；加 --apply 才会写入。"
        return report

    try:
        if card["parser"] == "wide_month_model":
            added = _insert_legacy(conn, parsed, months_to_write, card, path.name, batch, _sha(path))
        else:
            added = _insert_energy(conn, parsed, months_to_write, card, path.name, batch, _sha(path))
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        report.update({"result": "error", "error": f"{type(exc).__name__}: {exc}"})
        datacard.write_ledger(conn, {
            "card_id": card["card_id"], "file_name": path.name,
            "file_sha256": _sha(path), "file_size": path.stat().st_size,
            "file_mtime": datetime.fromtimestamp(path.stat().st_mtime),
            "rows_total": parsed["raw_rows"], "result": "error",
            "detail": {"error": report["error"]},
        })
        return report

    latest = max(months_to_write)
    datacard.update_card_after_ingest(conn, card["card_id"], batch, latest, latest)
    datacard.write_ledger(conn, {
        "card_id": card["card_id"], "file_name": path.name,
        "file_sha256": _sha(path), "file_size": path.stat().st_size,
        "file_mtime": datetime.fromtimestamp(path.stat().st_mtime),
        "rows_total": parsed["raw_rows"], "rows_added": added,
        "rows_replaced": 0, "batch": batch,
        "result": "ingested",
        "detail": {"months": sorted(months_to_write), "matched_keys": diff["matched_keys"]},
    })
    report.update({"result": "ingested", "rows_added": added})
    return report


# ---------------------------------------------------------------------------
# 车型级派生同步：零售明细表 → 8 款重点车型总量表
# ---------------------------------------------------------------------------

SYNC_CARD_ID = "sales_model_retail_sync"


def derive_legacy_rows(retail: dict[tuple[str, str], int],
                       legacy: dict[tuple[str, str], tuple[int, int]]) -> dict[str, Any]:
    """把 (车型, 月) 零售量派生为总量表行；重叠月必须逐格一致。

    legacy 的 value 为 (销量, month_index)。只新增晚于库内最新月的月份，
    早于库内起始月的视为历史月不写；区间内缺口视为不一致。
    """
    if not retail:
        return {"db_min": None, "db_max": None, "matched": 0, "conflicts": [],
                "missing": [], "history": [], "new_rows": []}
    legacy_months = [month for _, month in legacy]
    db_min = min(legacy_months) if legacy_months else None
    db_max = max(legacy_months) if legacy_months else None
    model_start: dict[str, str] = {}
    for model, month in legacy:
        if model not in model_start or month < model_start[model]:
            model_start[model] = month
    conflicts: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    history: list[tuple[str, str]] = []
    pre_tracking: list[tuple[str, str]] = []
    new_values: dict[str, list[tuple[str, int]]] = {}
    matched = 0
    for key, value in retail.items():
        if key in legacy:
            if legacy[key][0] != value:
                conflicts.append({"key": key, "db": legacy[key][0], "retail": value})
            else:
                matched += 1
            continue
        month = key[1]
        if db_max is None or month > db_max:
            new_values.setdefault(key[0], []).append((month, value))
        elif db_min is not None and month < db_min:
            history.append(key)
        elif key[0] in model_start and month < model_start[key[0]]:
            # 该车型在总量表中尚未开始跟踪（上市前月份），不算缺口
            pre_tracking.append(key)
        else:
            missing.append({"key": key, "retail": value})
    new_rows: list[dict[str, Any]] = []
    for model, items in new_values.items():
        indexes = [idx for (name, _), (_, idx) in legacy.items() if name == model]
        next_index = max(indexes) if indexes else 0
        for month, value in sorted(items):
            next_index += 1
            new_rows.append({"model": model, "month": month, "sales": value,
                             "month_index": next_index})
    return {"db_min": db_min, "db_max": db_max, "matched": matched,
            "conflicts": conflicts, "missing": missing, "history": sorted(history),
            "pre_tracking": sorted(pre_tracking),
            "new_rows": sorted(new_rows, key=lambda r: (r["model"], r["month"]))}


def sync_legacy_from_energy(conn, *, apply: bool = False) -> dict[str, Any]:
    """用已核实的零售明细表增量刷新重点车型总量表，避免双份手工维护。"""
    with conn.cursor() as cur:
        cur.execute("SELECT DISTINCT model FROM public.new_car_monthly_sales ORDER BY 1")
        models = [row[0] for row in cur.fetchall()]
        if not models:
            return {"card_id": SYNC_CARD_ID, "result": "skipped", "reason": "总量表没有目标车型"}
        cur.execute(
            """SELECT model, to_char(sales_month,'YYYY-MM'), SUM(sales_volume)
               FROM public.new_car_monthly_sales_by_energy
               WHERE model = ANY(%s) GROUP BY 1,2""",
            (models,),
        )
        retail = {(model, month): int(total) for model, month, total in cur.fetchall()}
        cur.execute(
            """SELECT model, to_char(sales_month,'YYYY-MM'), sales_volume, month_index
               FROM public.new_car_monthly_sales"""
        )
        legacy = {(model, month): (int(sales), int(index))
                  for model, month, sales, index in cur.fetchall()}
    diff = derive_legacy_rows(retail, legacy)
    report: dict[str, Any] = {
        "card_id": SYNC_CARD_ID,
        "models": models,
        "retail_cells": len(retail),
        "db_range": [diff["db_min"], diff["db_max"]],
        "matched": diff["matched"],
        "conflicts": diff["conflicts"][:20],
        "missing_in_db": diff["missing"][:20],
        "history_ignored": len(diff["history"]),
        "pre_tracking_ignored": len(diff["pre_tracking"]),
        "new_months": sorted({row["month"] for row in diff["new_rows"]}),
        "rows_to_add": len(diff["new_rows"]),
    }
    if diff["conflicts"] or diff["missing"]:
        report["result"] = "conflict"
        if apply:
            datacard.write_ledger(conn, {
                "card_id": SYNC_CARD_ID, "file_name": "derived:new_car_monthly_sales_by_energy",
                "rows_total": len(retail), "result": "conflict",
                "detail": {"conflicts": diff["conflicts"][:50], "missing": diff["missing"][:50]},
            })
        return report
    if not diff["new_rows"]:
        report["result"] = "unchanged"
        if apply:
            datacard.write_ledger(conn, {
                "card_id": SYNC_CARD_ID, "file_name": "derived:new_car_monthly_sales_by_energy",
                "rows_total": len(retail), "result": "unchanged",
                "detail": {"matched": diff["matched"]},
            })
        return report
    if not apply:
        report["result"] = "ready"
        report["dry_run"] = True
        return report
    batch = new_batch(_sha_text(json.dumps(diff["new_rows"], sort_keys=True, ensure_ascii=False)))
    try:
        with conn.cursor() as cur:
            from psycopg2.extras import execute_values

            execute_values(
                cur,
                """INSERT INTO public.new_car_monthly_sales
                   (model, sales_month, month_index, sales_volume, import_batch) VALUES %s
                   ON CONFLICT (model, sales_month) DO UPDATE SET
                     month_index=EXCLUDED.month_index, sales_volume=EXCLUDED.sales_volume,
                     import_batch=EXCLUDED.import_batch""",
                [(row["model"], row["month"] + "-01", row["month_index"], row["sales"], batch)
                 for row in diff["new_rows"]],
                page_size=1000,
            )
            cur.execute(
                "SELECT COUNT(*), COALESCE(SUM(sales_volume),0) FROM public.new_car_monthly_sales WHERE import_batch=%s",
                (batch,),
            )
            count, total = cur.fetchone()
        expected = sum(row["sales"] for row in diff["new_rows"])
        if int(count) != len(diff["new_rows"]) or int(total) != expected:
            raise ValueError(f"派生入库对账失败：库内 {count} 行/{total} 辆，期望 {len(diff['new_rows'])} 行/{expected} 辆")
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        report.update({"result": "error", "error": f"{type(exc).__name__}: {exc}"})
        datacard.write_ledger(conn, {
            "card_id": SYNC_CARD_ID, "file_name": "derived:new_car_monthly_sales_by_energy",
            "rows_total": len(retail), "result": "error", "detail": {"error": report["error"]},
        })
        return report
    latest = max(row["month"] for row in diff["new_rows"])
    datacard.update_card_latest(conn, SYNC_CARD_ID, latest, batch)
    datacard.write_ledger(conn, {
        "card_id": SYNC_CARD_ID, "file_name": "derived:new_car_monthly_sales_by_energy",
        "rows_total": len(retail), "rows_added": len(diff["new_rows"]), "batch": batch,
        "result": "ingested",
        "detail": {"months": report["new_months"], "matched": diff["matched"]},
    })
    report.update({"result": "ingested", "batch": batch, "rows_added": len(diff["new_rows"])})
    return report


def _sha_text(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def log_superseded(conn, items: list[dict[str, Any]]) -> None:
    for item in items:
        datacard.write_ledger(conn, {
            "card_id": item.get("card_id"), "file_name": item.get("file_name"),
            "file_sha256": item.get("sha256"), "file_size": item.get("size"),
            "file_mtime": item.get("mtime"), "result": "superseded",
            "detail": {"reason": item.get("guess")},
        })


def _sha(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
