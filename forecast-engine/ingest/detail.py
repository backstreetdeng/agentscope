# -*- coding: utf-8 -*-
"""车型级上险/零售明细：19 列原始结构入库 + 派生聚合 + 分段字段标记。

规则（2026-11-30 用户拍板）：
- 2022-01~2026-05 全量进明细表，保留全部属性列；
- 派生 by_energy 与 8 款总量表时只处理 2025-01 起，2022-2024 不回填；
- 2026-06 起核心字段（年/月/车型/数量）齐即可入库；缺能源只更总量表，缺属性只标记；
- 车型或数量缺失直接判无效、停写。
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from . import datacard
from .pipeline import ENERGY_ALIASES, _int_quantity, _norm, _ym, new_batch, table_sheets

DETAIL_CARD_ID = "sales_model_detail"
DETAIL_TABLE = "public.new_car_monthly_sales_detail"
AGG_MIN_MONTH = "2025-01"
DETAIL_MIN_MONTH = "2022-01"

FIELDS = [
    ("enterprise", "企业简称"),
    ("year", "年"),
    ("month", "月"),
    ("model", "车型"),
    ("energy_type", "新能源类型"),
    ("displacement", "排量L"),
    ("displacement_band", "排量段"),
    ("brand", "品牌"),
    ("series", "车型系别"),
    ("body_type", "车型类别"),
    ("model_level", "车型级别"),
    ("price_band", "价格段"),
    ("is_luxury", "是否豪华"),
    ("origin", "进口国产"),
    ("series_new", "新车型系别（使用-月报）"),
    ("ev_range", "电动汽车续驶里程"),
    ("price_range", "价格区间"),
    ("sales_volume", "数量"),
]
TEXT_FIELDS = [key for key, _ in FIELDS if key not in ("year", "month", "sales_volume")]
DIM_FIELDS = [key for key, _ in FIELDS if key != "sales_volume"]
ATTR_FIELDS = [key for key in TEXT_FIELDS if key not in ("energy_type",)]

SQL_COLUMNS = ", ".join(["row_hash"] + DIM_FIELDS + [
    "sales_volume", "import_batch", "source_file", "source_sha256",
    "data_tier", "missing_fields",
])


def parse_detail(path: Path) -> dict[str, Any]:
    with table_sheets(path) as sheets:
        header, rows = None, None
        for candidate_header, candidate_rows in sheets:
            names = set(candidate_header)
            if {"年", "月", "车型", "数量"} <= names:
                header, rows = candidate_header, candidate_rows
                break
        if header is None:
            raise ValueError("没有找到含 年/月/车型/数量 的工作表")
        field_index: dict[str, int] = {}
        missing_cols: list[str] = []
        for key, name in FIELDS:
            norm_name = _norm(name)
            if norm_name in header:
                field_index[key] = header.index(norm_name)
            else:
                missing_cols.append(name)
        records: list[dict[str, Any]] = []
        tier_counts: Counter[str] = Counter()
        raw = 0
        skipped_old = 0
        for row_number, row in enumerate(rows, start=2):
            if not any(v is not None and _norm(v) for v in row):
                continue
            raw += 1
            try:
                year = int(row[field_index["year"]])
                month = int(row[field_index["month"]])
                month_text = _ym(year, month)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"第 {row_number} 行年月无效：{exc}") from exc
            model = _norm(row[field_index["model"]]) if "model" in field_index else ""
            if not model:
                raise ValueError(f"第 {row_number} 行车型为空，停写")
            if "sales_volume" not in field_index:
                raise ValueError(f"第 {row_number} 行缺少数量列，停写")
            sales = _int_quantity(row[field_index["sales_volume"]], row_number)
            if month_text < DETAIL_MIN_MONTH:
                skipped_old += 1
                continue
            record: dict[str, Any] = {"year": year, "month": month, "model": model,
                                      "sales_volume": sales}
            for key, _ in FIELDS:
                if key in record:
                    continue
                value = row[field_index[key]] if key in field_index else None
                if key == "energy_type":
                    raw_energy = _norm(value)
                    record[key] = ENERGY_ALIASES.get(raw_energy, raw_energy) if raw_energy else None
                else:
                    record[key] = _norm(value) or None
            missing = [name for key, name in FIELDS
                       if key not in ("year", "month", "model", "sales_volume")
                       and not record.get(key)]
            if not record.get("energy_type"):
                tier = "core_total"
            elif any(not record.get(key) for key in ATTR_FIELDS if key != "ev_range"):
                tier = "core"
            else:
                tier = "full"
            record["missing_fields"] = missing
            record["data_tier"] = tier
            record["row_hash"] = _row_hash(record)
            record["_month"] = f"{year:04d}-{month:02d}"
            records.append(record)
            tier_counts[tier] += 1
    if not records:
        raise ValueError("没有解析出有效数据")
    months = sorted({r["_month"] for r in records})
    return {
        "records": records,
        "raw_rows": raw,
        "skipped_before_2022": skipped_old,
        "months": months,
        "first_month": months[0],
        "last_month": months[-1],
        "model_count": len({r["model"] for r in records}),
        "total": sum(r["sales_volume"] for r in records),
        "tier_counts": dict(tier_counts),
        "missing_columns": missing_cols,
    }


def _row_hash(record: dict[str, Any]) -> str:
    payload = [str(record.get(key) or "") for key in DIM_FIELDS]
    return hashlib.sha256("|".join(payload).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 聚合比对
# ---------------------------------------------------------------------------

def aggregate_records(records: list[dict[str, Any]], min_month: str = AGG_MIN_MONTH) -> dict[str, Any]:
    by_energy: dict[tuple[str, str, str], int] = defaultdict(int)
    by_model: dict[tuple[str, str], int] = defaultdict(int)
    months = set()
    no_energy_months = set()
    for rec in records:
        month = rec["_month"]
        if month < min_month:
            continue
        months.add(month)
        by_model[(rec["model"], month)] += rec["sales_volume"]
        if rec.get("energy_type"):
            by_energy[(rec["model"], rec["energy_type"], month)] += rec["sales_volume"]
        else:
            no_energy_months.add(month)
    # 某月只要有行缺能源，整月不能进能源表，避免少算
    for month in no_energy_months:
        for key in [k for k in by_energy if k[2] == month]:
            del by_energy[key]
    return {"by_energy": dict(by_energy), "by_model": dict(by_model),
            "months": sorted(months), "no_energy_months": sorted(no_energy_months)}


def _compare_cells(file_cells: dict, db_cells: dict, model_start: dict[str, str] | None = None):
    """返回 (matched, conflicts, missing, new_keys)。

    只比对文件与库内**共同覆盖**的区间：
    - 文件晚于库内最新月 → new_keys（可增量写）；
    - 库内晚于文件最新月 → 忽略（库更靠前，不是缺口）；
    - 库内早于文件起始月 → 忽略（增量文件只补新月份，不要求重带历史）；
    - 共同区间内缺格或数值不同 → missing / conflicts。
    """
    db_months = sorted({k[-1] for k in db_cells})
    if not db_months:
        return 0, [], [], list(file_cells)
    file_months = sorted({k[-1] for k in file_cells})
    db_min, db_max = db_months[0], db_months[-1]
    file_min = file_months[0] if file_months else db_min
    overlap_min = max(db_min, file_min)
    overlap_max = min(db_max, file_months[-1]) if file_months else db_max
    conflicts, missing, new_keys = [], [], []
    matched = 0
    for key, value in file_cells.items():
        month = key[-1]
        if month > db_max:
            new_keys.append(key)
            continue
        if month < db_min:
            continue
        if key in db_cells:
            if db_cells[key] != value:
                conflicts.append({"key": key, "db": db_cells[key], "file": value})
            else:
                matched += 1
            continue
        model = key[0]
        start = (model_start or {}).get(model)
        if start and month < start:
            continue
        missing.append({"key": key, "file": value})
    for key in db_cells:
        if key not in file_cells and overlap_min <= key[-1] <= overlap_max:
            missing.append({"key": key, "db_only": db_cells[key]})
    return matched, conflicts, missing, new_keys


def compare_detail(conn, records: list[dict[str, Any]]) -> dict[str, Any]:
    agg = aggregate_records(records)
    with conn.cursor() as cur:
        cur.execute("""SELECT model, energy_type, to_char(sales_month,'YYYY-MM'), sales_volume
                       FROM public.new_car_monthly_sales_by_energy""")
        db_energy = {(m, e, ym): int(v) for m, e, ym, v in cur.fetchall()}
        cur.execute("""SELECT model, to_char(sales_month,'YYYY-MM'), sales_volume, month_index
                       FROM public.new_car_monthly_sales""")
        legacy_rows = cur.fetchall()
    db_model = {(m, ym): int(v) for m, ym, v, _ in legacy_rows}
    model_start: dict[str, str] = {}
    for m, ym, _, _ in legacy_rows:
        model_start[m] = min(model_start.get(m, ym), ym)
    tracked = set(model_start)
    file_model = {k: v for k, v in agg["by_model"].items() if k[0] in tracked}
    em, ec, emi, en = _compare_cells(agg["by_energy"], db_energy)
    lm, lc, lmi, ln = _compare_cells(file_model, db_model, model_start)
    return {
        "energy": {"matched": em, "conflicts": ec, "missing": emi, "new_keys": en},
        "legacy": {"matched": lm, "conflicts": lc, "missing": lmi, "new_keys": ln},
        "no_energy_months": agg["no_energy_months"],
        "months": agg["months"],
    }


# ---------------------------------------------------------------------------
# 入库
# ---------------------------------------------------------------------------

def _insert_detail(conn, parsed: dict[str, Any], batch: str, path: Path, sha: str) -> tuple[int, int]:
    from psycopg2.extras import execute_values

    # 维度完全相同的行先合并，避免同一 INSERT 内重复命中主键
    merged: dict[str, dict[str, Any]] = {}
    for rec in parsed["records"]:
        existing = merged.get(rec["row_hash"])
        if existing is None:
            merged[rec["row_hash"]] = dict(rec)
        else:
            existing["sales_volume"] += rec["sales_volume"]
    rows = []
    for rec in merged.values():
        rows.append((
            rec["row_hash"],
            *[rec.get(key) for key in DIM_FIELDS],
            rec["sales_volume"], batch, path.name, sha,
            rec["data_tier"],
            json.dumps(rec["missing_fields"], ensure_ascii=False),
        ))
    columns = ["row_hash"] + DIM_FIELDS + [
        "sales_volume", "import_batch", "source_file", "source_sha256", "data_tier", "missing_fields",
    ]
    updates = ", ".join(f"{col}=EXCLUDED.{col}" for col in columns if col != "row_hash")
    with conn.cursor() as cur:
        result = execute_values(
            cur,
            f"""INSERT INTO {DETAIL_TABLE} ({', '.join(columns)})
                VALUES %s
                ON CONFLICT (row_hash) DO UPDATE SET {updates}, imported_at=CURRENT_TIMESTAMP
                RETURNING (xmax = 0)""",
            rows, page_size=1000, fetch=True,
        )
    inserted = sum(1 for row in result if row[0])
    return inserted, len(rows) - inserted


def ingest_detail(conn, card: dict[str, Any], path: Path, *, apply: bool = False) -> dict[str, Any]:
    from .pipeline import _sha

    report: dict[str, Any] = {"card_id": DETAIL_CARD_ID, "file_name": path.name,
                              "target_table": DETAIL_TABLE}
    try:
        parsed = parse_detail(path)
    except Exception as exc:  # noqa: BLE001
        report.update({"result": "invalid", "error": f"{type(exc).__name__}: {exc}"})
        if apply:
            datacard.write_ledger(conn, {
                "card_id": DETAIL_CARD_ID, "file_name": path.name, "file_sha256": _sha(path),
                "file_size": path.stat().st_size,
                "file_mtime": datetime.fromtimestamp(path.stat().st_mtime),
                "result": "invalid", "detail": {"error": report["error"]},
            })
        return report
    report.update({
        "raw_rows": parsed["raw_rows"], "records": len(parsed["records"]),
        "models": parsed["model_count"], "month_range": [parsed["first_month"], parsed["last_month"]],
        "total_sales": parsed["total"], "tier_counts": parsed["tier_counts"],
        "skipped_before_2022": parsed["skipped_before_2022"],
        "missing_columns": parsed["missing_columns"],
    })
    diff = compare_detail(conn, parsed["records"])
    report["compare"] = {
        "energy_matched": diff["energy"]["matched"],
        "energy_conflicts": len(diff["energy"]["conflicts"]),
        "energy_missing": len(diff["energy"]["missing"]),
        "energy_new_months": sorted({k[2] for k in diff["energy"]["new_keys"]}),
        "legacy_matched": diff["legacy"]["matched"],
        "legacy_conflicts": len(diff["legacy"]["conflicts"]),
        "legacy_missing": len(diff["legacy"]["missing"]),
        "legacy_new_months": sorted({k[1] for k in diff["legacy"]["new_keys"]}),
        "no_energy_months": diff["no_energy_months"],
    }
    if diff["energy"]["conflicts"] or diff["energy"]["missing"] \
            or diff["legacy"]["conflicts"] or diff["legacy"]["missing"]:
        report["result"] = "conflict"
        report["conflict_samples"] = (diff["energy"]["conflicts"][:5] + diff["energy"]["missing"][:5]
                                     + diff["legacy"]["conflicts"][:5] + diff["legacy"]["missing"][:5])
        report["hint"] = "重叠月与库内不一致，已停止：明细与聚合均未写入。"
        if apply:
            datacard.write_ledger(conn, {
                "card_id": DETAIL_CARD_ID, "file_name": path.name, "file_sha256": _sha(path),
                "file_size": path.stat().st_size,
                "file_mtime": datetime.fromtimestamp(path.stat().st_mtime),
                "rows_total": parsed["raw_rows"], "result": "conflict",
                "detail": report["compare"],
            })
        return report
    if not apply:
        report["result"] = "ready"
        report["dry_run"] = True
        report["message"] = "重叠月一致；加 --apply 会写入明细并派生聚合。"
        return report

    sha = _sha(path)
    batch = new_batch(sha)
    try:
        inserted, updated = _insert_detail(conn, parsed, batch, path, sha)
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        report.update({"result": "error", "error": f"{type(exc).__name__}: {exc}"})
        datacard.write_ledger(conn, {
            "card_id": DETAIL_CARD_ID, "file_name": path.name, "file_sha256": sha,
            "file_size": path.stat().st_size,
            "file_mtime": datetime.fromtimestamp(path.stat().st_mtime),
            "rows_total": parsed["raw_rows"], "result": "error", "detail": {"error": report["error"]},
        })
        return report
    datacard.update_card_after_ingest(conn, DETAIL_CARD_ID, batch, parsed["last_month"],
                                      parsed["last_month"])
    datacard.write_ledger(conn, {
        "card_id": DETAIL_CARD_ID, "file_name": path.name, "file_sha256": sha,
        "file_size": path.stat().st_size,
        "file_mtime": datetime.fromtimestamp(path.stat().st_mtime),
        "rows_total": parsed["raw_rows"], "rows_added": inserted, "rows_replaced": updated,
        "batch": batch, "result": "ingested",
        "detail": {"months": [parsed["first_month"], parsed["last_month"]],
                   "tier_counts": parsed["tier_counts"],
                   "skipped_before_2022": parsed["skipped_before_2022"],
                   "missing_columns": parsed["missing_columns"]},
    })
    report.update({"result": "ingested", "batch": batch, "rows_added": inserted,
                   "rows_replaced": updated})
    return report


# ---------------------------------------------------------------------------
# 由明细派生聚合表
# ---------------------------------------------------------------------------

def sync_aggregates_from_detail(conn, *, apply: bool = False, min_month: str = AGG_MIN_MONTH) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT model, energy_type, year, month, SUM(sales_volume)
               FROM public.new_car_monthly_sales_detail
               WHERE (year * 100 + month) >= %s
               GROUP BY 1,2,3,4""",
            (int(min_month.replace("-", "")),),
        )
        energy_rows = cur.fetchall()
        cur.execute(
            """SELECT DISTINCT year, month
               FROM public.new_car_monthly_sales_detail
               WHERE (year * 100 + month) >= %s
                 AND (energy_type IS NULL OR btrim(energy_type) = '')""",
            (int(min_month.replace("-", "")),),
        )
        no_energy_months = {f"{y:04d}-{mo:02d}" for y, mo in cur.fetchall()}
        cur.execute(
            """SELECT model, year, month, SUM(sales_volume)
               FROM public.new_car_monthly_sales_detail
               WHERE (year * 100 + month) >= %s
               GROUP BY 1,2,3""",
            (int(min_month.replace("-", "")),),
        )
        model_rows = cur.fetchall()
        cur.execute("SELECT DISTINCT model FROM public.new_car_monthly_sales")
        tracked = {row[0] for row in cur.fetchall()}
        cur.execute("""SELECT model, energy_type, to_char(sales_month,'YYYY-MM'), sales_volume
                       FROM public.new_car_monthly_sales_by_energy""")
        db_energy = {(m, e, ym): int(v) for m, e, ym, v in cur.fetchall()}
        cur.execute("""SELECT model, to_char(sales_month,'YYYY-MM'), sales_volume, month_index
                       FROM public.new_car_monthly_sales""")
        legacy_rows = cur.fetchall()
    db_model = {(m, ym): int(v) for m, ym, v, _ in legacy_rows}
    legacy_index = {(m, ym): int(idx) for m, ym, _, idx in legacy_rows}
    model_start: dict[str, str] = {}
    for m, ym, _, _ in legacy_rows:
        model_start[m] = min(model_start.get(m, ym), ym)
    next_index: dict[str, int] = {}
    for (m, _), idx in legacy_index.items():
        next_index[m] = max(next_index.get(m, 0), idx)

    by_energy = {(m, e, f"{y:04d}-{mo:02d}"): int(v) for m, e, y, mo, v in energy_rows
                 if e and f"{y:04d}-{mo:02d}" not in no_energy_months}
    by_model = {(m, f"{y:04d}-{mo:02d}"): int(v) for m, y, mo, v in model_rows if m in tracked}
    em, ec, emi, en = _compare_cells(by_energy, db_energy)
    lm, lc, lmi, ln = _compare_cells(by_model, db_model, model_start)
    report: dict[str, Any] = {
        "card_id": "sales_model_detail_aggregate",
        "energy": {"matched": em, "conflicts": ec[:20], "missing": emi[:20],
                   "new_months": sorted({k[2] for k in en})},
        "legacy": {"matched": lm, "conflicts": lc[:20], "missing": lmi[:20],
                   "new_months": sorted({k[1] for k in ln})},
        "no_energy_months": sorted(no_energy_months),
    }
    if ec or emi or lc or lmi:
        report["result"] = "conflict"
        if apply:
            datacard.write_ledger(conn, {
                "card_id": "sales_model_detail_aggregate",
                "file_name": "derived:new_car_monthly_sales_detail",
                "result": "conflict", "detail": {"energy": report["energy"], "legacy": report["legacy"]},
            })
        return report
    if not en and not ln:
        report["result"] = "unchanged"
        if apply:
            datacard.write_ledger(conn, {
                "card_id": "sales_model_detail_aggregate",
                "file_name": "derived:new_car_monthly_sales_detail",
                "result": "unchanged", "detail": {"energy_matched": em, "legacy_matched": lm},
            })
        return report
    report.update({"result": "ready", "energy_new_rows": len(en), "legacy_new_rows": len(ln)})
    if not apply:
        return report
    batch = new_batch(hashlib.sha256(json.dumps(
        {"e": sorted(en), "l": sorted(ln)}, ensure_ascii=False).encode()).hexdigest())
    try:
        from psycopg2.extras import execute_values

        en_set, ln_set = set(en), set(ln)
        with conn.cursor() as cur:
            if en:
                execute_values(cur,
                    """INSERT INTO public.new_car_monthly_sales_by_energy
                       (model_key, model, energy_type, sales_month, sales_volume, source_rows,
                        import_batch, source_name, source_sha256) VALUES %s
                       ON CONFLICT (model_key, energy_type, sales_month) DO UPDATE SET
                         sales_volume=EXCLUDED.sales_volume, import_batch=EXCLUDED.import_batch,
                         source_rows=EXCLUDED.source_rows, source_name=EXCLUDED.source_name,
                         imported_at=CURRENT_TIMESTAMP""",
                    [(model_key(m), m, e, ym + "-01", v,
                      json.dumps({"source": "detail"}), batch, "new_car_monthly_sales_detail", batch)
                     for (m, e, ym), v in by_energy.items() if (m, e, ym) in en_set],
                    page_size=1000)
            if ln:
                new_legacy = []
                for (m, ym), v in sorted(by_model.items(), key=lambda x: (x[0][0], x[0][1])):
                    if (m, ym) not in ln_set:
                        continue
                    next_index[m] = next_index.get(m, 0) + 1
                    new_legacy.append((m, ym + "-01", next_index[m], v, batch))
                execute_values(cur,
                    """INSERT INTO public.new_car_monthly_sales
                       (model, sales_month, month_index, sales_volume, import_batch) VALUES %s
                       ON CONFLICT (model, sales_month) DO UPDATE SET
                         month_index=EXCLUDED.month_index, sales_volume=EXCLUDED.sales_volume,
                         import_batch=EXCLUDED.import_batch""",
                    new_legacy, page_size=1000)
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        report.update({"result": "error", "error": f"{type(exc).__name__}: {exc}"})
        return report
    report.update({"result": "ingested", "batch": batch})
    datacard.write_ledger(conn, {
        "card_id": "sales_model_detail_aggregate",
        "file_name": "derived:new_car_monthly_sales_detail",
        "rows_added": len(en) + len(ln), "batch": batch, "result": "ingested",
        "detail": {"energy_rows": len(en), "legacy_rows": len(ln),
                   "energy_months": report["energy"]["new_months"],
                   "legacy_months": report["legacy"]["new_months"]},
    })
    return report


def field_availability(conn) -> list[dict[str, Any]]:
    """按月统计明细表各字段非空行数与 data_tier 分布，供可用性矩阵使用。"""
    value_fields = [key for key, _ in FIELDS if key not in ("year", "month")]
    count_sql = ", ".join(f"COUNT({key})" for key in value_fields)
    with conn.cursor() as cur:
        cur.execute(f"""
            SELECT year, month, COUNT(*), {count_sql},
                   COUNT(*) FILTER (WHERE data_tier='full'),
                   COUNT(*) FILTER (WHERE data_tier='core'),
                   COUNT(*) FILTER (WHERE data_tier='core_total')
            FROM public.new_car_monthly_sales_detail
            GROUP BY year, month ORDER BY year, month
        """)
        rows = cur.fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        year, month, total = int(row[0]), int(row[1]), int(row[2])
        counts = {key: int(v) for key, v in zip(value_fields, row[3:3 + len(value_fields)])}
        offset = 3 + len(value_fields)
        out.append({
            "month": f"{year:04d}-{month:02d}",
            "rows": total,
            "tiers": {"full": int(row[offset]), "core": int(row[offset + 1]),
                      "core_total": int(row[offset + 2])},
            "available": counts,
        })
    return out


def model_key(name: str) -> str:
    return "".join(str(name).split()).casefold()
