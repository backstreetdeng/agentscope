"""回源生成价格三列可追溯回执（只读，不写库）。

用法：
    ..\\Scripts\\python.exe -B scripts/collect_price_receipts.py --out <run目录>

输出：
- price-receipts.json：每车×每源的回执、样本量、分位数、窗口、时点、原始记录指纹
- source-index.json：报告证据索引候选行（每条带来源类型/标识/时点/口径/取值/回执）

边界：不合并跨源样本；Ray7 零样本只写事实，不给中位数。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

import psycopg2
from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.pool_spec import load_pool, pool_argument  # noqa: E402
from utils.price_normalization import parse_price_wan  # noqa: E402
from utils.vehicle_model_mapping import map_name  # noqa: E402
DEFAULT_MATRIX = ROOT / "runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-matrix.json"

DETAIL_FIELDS = [
    ("车长", "长度(mm)", "mm"),
    ("车宽", "宽度(mm)", "mm"),
    ("车高", "高度(mm)", "mm"),
    ("轴距", "轴距(mm)", "mm"),
    ("整备质量", "整备质量(kg)", "kg"),
    ("电池能量", "电池能量(kWh)", "kWh"),
    ("CLTC续航", "CLTC纯电续航里程(km)", "km"),
    ("百公里电耗", "百公里耗电量(kWh/100km)", "kWh/100km"),
    ("仪表屏", "液晶仪表尺寸", "英寸"),
    ("语音区域", "语音分区域唤醒识别", ""),
    ("激光雷达", "激光雷达数量", "个"),
    ("毫米波雷达", "毫米波雷达数量", "个"),
    ("摄像头", "摄像头数量", "个"),
    ("驱动方式", "驱动方式", ""),
    ("厂商指导价", "厂商指导价(元)", "万元"),
]


def _connect():
    load_dotenv(ROOT / ".env.new-car")
    conn = psycopg2.connect(
        host=os.environ["NEW_CAR_PG_HOST"], port=os.environ["NEW_CAR_PG_PORT"],
        dbname=os.environ["NEW_CAR_PG_DATABASE"], user=os.environ["NEW_CAR_PG_USER"],
        password=os.environ["NEW_CAR_PG_PASSWORD"], connect_timeout=8,
    )
    conn.set_session(readonly=True, autocommit=True)
    return conn


def _connect_loader():
    cfg = dotenv_values(ROOT / ".env")
    conn = psycopg2.connect(
        host=os.environ.get("NEW_CAR_PG_HOST", "192.168.3.146"), port=5432,
        dbname="vectordb", user=cfg["USER_INSIGHT_LOADER_USER"],
        password=cfg["USER_INSIGHT_LOADER_PASSWORD"], connect_timeout=8,
    )
    conn.set_session(readonly=True, autocommit=True)
    return conn


def _percentile(sorted_values: list[float], q: float) -> float:
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * q
    lower, upper = int(position), min(int(position) + 1, len(sorted_values) - 1)
    fraction = position - lower
    return sorted_values[lower] * (1 - fraction) + sorted_values[upper] * fraction


def _stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "median": None, "p25": None, "p75": None}
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "median": round(_percentile(ordered, 0.5), 2),
        "p25": round(_percentile(ordered, 0.25), 2),
        "p75": round(_percentile(ordered, 0.75), 2),
    }


def _fingerprint(rows: list[dict[str, Any]], fields: tuple[str, ...]) -> str:
    lines = ["|".join(str(row.get(field, "")) for field in fields) for row in rows]
    lines.sort()
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _date_part(value: Any) -> str:
    text = str(value or "").strip()
    return text[:10] if len(text) >= 10 else text


def _series_rows(cur) -> list[dict[str, Any]]:
    cur.execute("""
        select series_id, series_name, brand_name, min_price, vehicle_class,
               status, updated_at, launch_date
        from miit.autohome_newcar_specs
        where series_id is not null and series_name is not null
    """)
    columns = [item[0] for item in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def _dongchedi(cur, series_id: str, model: str) -> tuple[list[dict[str, Any]], int]:
    cur.execute("""
        select buyprice, bought_date, buyplace, specname, collected_at,
               raw_json->'buy_car_info'
        from public.dongchedi_koubei
        where series_id_input=%s or carname ilike %s
    """, (int(series_id), f"%{model}%"))
    rows, skipped = [], 0
    for buyprice, bought_date, buyplace, specname, collected_at, info in cur.fetchall():
        info = info or {}
        price = parse_price_wan(buyprice)
        if price is None:
            skipped += 1
            continue
        rows.append({
            "price_wan": price,
            "date": _date_part(bought_date or info.get("bought_time")),
            "city": str(buyplace or info.get("location") or ""),
            "config": str(specname or info.get("car_name") or ""),
            "collected_at": _date_part(collected_at),
        })
    return rows, skipped


def _autohome(cur, series_id: str, model: str) -> tuple[list[dict[str, Any]], int]:
    cur.execute("""
        select buyprice, bought_date, coalesce(location, buyplace), specname, collected_at
        from public.autohome_koubei
        where series_id_input=%s or carname ilike %s
    """, (int(series_id), f"%{model}%"))
    rows, skipped = [], 0
    for buyprice, bought_date, city, specname, collected_at in cur.fetchall():
        price = parse_price_wan(buyprice)
        if price is None:
            skipped += 1
            continue
        rows.append({
            "price_wan": price,
            "date": _date_part(bought_date),
            "city": str(city or ""),
            "config": str(specname or ""),
            "collected_at": _date_part(collected_at),
        })
    return rows, skipped


def _editor_16888(cur, model: str) -> tuple[list[dict[str, Any]], int]:
    cur.execute("""
        select month, city, trim, guide_price_wan, discount_wan, deal_price_wan, imported_at
        from public.terminal_price_4d_landing
        where series = %s
          and discount_desc <> '到店面议'
          and qc_flag = 'ok'
          and abs(guide_price_wan - coalesce(discount_wan,0) - deal_price_wan) <= 0.02
    """, (model,))
    rows, skipped = [], 0
    for month, city, trim, guide, discount, deal, imported_at in cur.fetchall():
        price = parse_price_wan(deal)
        if price is None:
            skipped += 1
            continue
        rows.append({
            "price_wan": price,
            "month": str(month or ""),
            "city": str(city or ""),
            "config": str(trim or ""),
            "guide_wan": parse_price_wan(guide),
            "discount_wan": parse_price_wan(discount),
            "collected_at": _date_part(imported_at),
        })
    return rows, skipped


def _policy(cur, model: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for table, source in (
        ("policy_monitor.website_vehicle_discount_events", "policy_monitor.website"),
        ("policy_monitor.wechat_vehicle_discount_events", "policy_monitor.wechat"),
    ):
        cur.execute(f"""
            select offer_price_wan, list_price_wan, discount_amount_wan,
                   activity_start_date, article_publish_date, source_url, last_seen_at
            from {table} where model_name ilike %s
        """, (f"%{model}%",))
        for offer, listed, discount, started, published, url, seen in cur.fetchall():
            rows.append({
                "source": source,
                "table": table,
                "offer_wan": parse_price_wan(offer),
                "list_wan": parse_price_wan(listed),
                "discount_wan": parse_price_wan(discount),
                "date": _date_part(started or published),
                "collected_at": _date_part(seen),
                "url": str(url or ""),
            })
    return rows


def _query_receipt(tag: str, key: str, table: str, filter_text: str, query_date: str) -> str:
    """零样本也要可追溯：回执号由源表+过滤条件+结果条数+查询日期派生。"""
    digest = hashlib.sha256(
        "|".join([table, filter_text, "0", query_date]).encode("utf-8")).hexdigest()[:8]
    return f"R-PRICE-{tag}-{key}-{query_date.replace('-', '')}-0rows-{digest}"


def _sales_from_matrix(matrix: dict[str, Any]) -> dict[str, tuple[int, str]]:
    """取矩阵内真实月销量回执，用于判断零样本是否属于市场信号。"""
    sales: dict[str, tuple[int, str]] = {}
    for item in matrix.get("evidence") or []:
        evidence_id = str(item.get("id") or "")
        if not evidence_id.startswith("R-DBSALES-"):
            continue
        match = re.search(r"月销量\s*(\d+)\s*辆", str(item.get("summary") or ""))
        if not match:
            continue
        for entity in item.get("entities") or []:
            sales[str(entity)] = (int(match.group(1)), evidence_id)
    return sales


def _sales_monthly(cur, model: str, periods: tuple[str, ...]) -> list[dict[str, Any]]:
    """月销时序：只取图中用到的月份窗口，逐月一条，附来源 URL 与采集时点。"""

    cur.execute("""
        select period, sales_volume, sales_caliber, source_url, source_name,
               source_collected_at, source_grade
        from external_data.xl16888_model_sales_monthly
        where model_name ilike %s and period = any(%s)
        order by period
    """, (f"%{model}%", list(periods)))
    rows = []
    for period, volume, caliber, url, source_name, collected, grade in cur.fetchall():
        rows.append({
            "period": str(period or ""),
            "volume": int(volume or 0),
            "caliber": str(caliber or ""),
            "url": str(url or ""),
            "source_name": str(source_name or ""),
            "collected_at": _date_part(collected),
            "grade": str(grade or ""),
        })
    return rows


def _koubei(cur, model: str) -> list[dict[str, Any]]:
    """口碑均分：按平台各取一条聚合（样本量 + 均分），只做披露，不进价格判定。"""

    rows: list[dict[str, Any]] = []
    for table, tag in (("public.dongchedi_koubei", "懂车帝口碑"),
                       ("public.autohome_koubei", "汽车之家口碑")):
        cur.execute(
            f"""
            select count(*), count(average_score),
                   round(avg(average_score)::numeric, 2),
                   max(collected_at)
            from {table} where carname ilike %s
            """,
            (f"%{model}%",),
        )
        total, scored, avg, collected = cur.fetchone()
        rows.append({
            "table": table, "label": tag, "n": int(scored or 0),
            "rows": int(total or 0),
            "average_score": float(avg) if avg is not None else None,
            "collected_at": _date_part(collected),
        })
    return rows


def _detail(cur, car_id: str) -> dict[str, Any]:
    names = [raw for _, raw, _ in DETAIL_FIELDS]
    cur.execute("""
        select pz_name, pz_value, create_time from miit.ods_pz_detail_info
        where car_id=%s and pz_name = ANY(%s)
    """, (car_id, names))
    rows = {name: {"value": value, "create_time": _date_part(created)}
            for name, value, created in cur.fetchall()}
    return rows


def _clean_number(value: Any) -> float | None:
    import re
    match = re.search(r"\d+(?:\.\d+)?", str(value or ""))
    return float(match.group()) if match else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(
        ROOT / "outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261212-01"))
    parser.add_argument("--matrix", default=str(DEFAULT_MATRIX))
    pool_argument(parser)
    args = parser.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    pool = load_pool(args.pool)
    models = pool.models
    car_ids = pool.car_ids()

    conn = _connect()
    cur = conn.cursor()
    loader_conn = _connect_loader()
    loader_cur = loader_conn.cursor()

    series_rows = _series_rows(cur)
    mapped = {}
    for model in models:
        result = map_name(model, series_rows)
        mapped[model] = {
            "matched": bool(result.get("matched")),
            "series_id": str(result.get("series_id") or ""),
            "series_name": result.get("series_name") or "",
            "how": result.get("how") or "",
        }

    receipts: dict[str, Any] = {
        "generated_at": date.today().isoformat(),
        "rule": "分位数只在同列同源内计算；跨源不合并；回执号由源表名+series_id+时点+原始记录指纹前12位构成",
        "models": {},
    }
    source_rows: list[dict[str, Any]] = []
    query_date = date.today().isoformat()
    matrix = json.loads(Path(args.matrix).read_text(encoding="utf-8-sig"))
    sales = _sales_from_matrix(matrix)

    for model in models:
        info = mapped[model]
        block: dict[str, Any] = {"mapping": info, "columns": {}, "facts": []}
        if info["matched"]:
            series_id = info["series_id"]

            rows, skipped = _dongchedi(cur, series_id, model)
            stats = _stats([row["price_wan"] for row in rows])
            as_of = max((row["collected_at"] for row in rows), default="")
            fingerprint = _fingerprint(rows, ("price_wan", "date", "city", "config", "collected_at"))
            filter_text = f"series_id_input={series_id} OR carname ILIKE '%{model}%'；buyprice 可解析"
            receipt = (f"R-PRICE-DCD-{series_id}-{as_of.replace('-', '')}-{fingerprint[:12]}"
                       if rows else _query_receipt(
                           "DCD", series_id, "public.dongchedi_koubei", filter_text, query_date))
            block["columns"]["dongchedi_owner_price"] = {
                "source_table": "public.dongchedi_koubei",
                "filter": filter_text,
                "n": stats["n"], "median_wan": stats["median"],
                "p25_wan": stats["p25"], "p75_wan": stats["p75"],
                "window": (f"{min(r['date'] for r in rows)}~{max(r['date'] for r in rows)}" if rows else ""),
                "as_of": as_of, "skipped_no_price": skipped,
                "receipt_id": receipt, "record_fingerprint_sha256": fingerprint,
            }
            if stats["n"]:
                source_rows.append({
                    "source_type": "库表", "source_id": "public.dongchedi_koubei", "as_of": as_of,
                    "basis": "自报", "value": f"{model} n={stats['n']} 中位 {stats['median']} 万元",
                    "receipt_or_url": receipt,
                })
            else:
                block["columns"]["dongchedi_owner_price"].update(
                    {"query_receipt_id": receipt, "query_date": query_date})
                source_rows.append({
                    "source_type": "查询回执", "source_id": "public.dongchedi_koubei",
                    "as_of": query_date, "basis": "自报",
                    "value": f"{model} n=0（过滤后 0 条可解析记录）",
                    "receipt_or_url": receipt,
                })

            rows, skipped = _autohome(cur, series_id, model)
            stats = _stats([row["price_wan"] for row in rows])
            as_of = max((row["collected_at"] for row in rows), default="")
            fingerprint = _fingerprint(rows, ("price_wan", "date", "city", "config", "collected_at"))
            filter_text = f"series_id_input={series_id} OR carname ILIKE '%{model}%'；buyprice 可解析"
            receipt = (f"R-PRICE-AH-{series_id}-{as_of.replace('-', '')}-{fingerprint[:12]}"
                       if rows else _query_receipt(
                           "AH", series_id, "public.autohome_koubei", filter_text, query_date))
            block["columns"]["user_submitted_price"] = {
                "source_table": "public.autohome_koubei",
                "filter": filter_text,
                "n": stats["n"], "median_wan": stats["median"],
                "p25_wan": stats["p25"], "p75_wan": stats["p75"],
                "window": (f"{min(r['date'] for r in rows)}~{max(r['date'] for r in rows)}" if rows else ""),
                "as_of": as_of, "skipped_no_price": skipped,
                "receipt_id": receipt, "record_fingerprint_sha256": fingerprint,
            }
            if stats["n"]:
                source_rows.append({
                    "source_type": "库表", "source_id": "public.autohome_koubei", "as_of": as_of,
                    "basis": "自报", "value": f"{model} n={stats['n']} 中位 {stats['median']} 万元",
                    "receipt_or_url": receipt,
                })
            else:
                block["columns"]["user_submitted_price"].update(
                    {"query_receipt_id": receipt, "query_date": query_date})
                source_rows.append({
                    "source_type": "查询回执", "source_id": "public.autohome_koubei",
                    "as_of": query_date, "basis": "自报",
                    "value": f"{model} n=0（过滤后 0 条可解析记录）",
                    "receipt_or_url": receipt,
                })

            rows, skipped = _editor_16888(loader_cur, model)
            stats = _stats([row["price_wan"] for row in rows])
            as_of = max((row["collected_at"] for row in rows), default="")
            fingerprint = _fingerprint(
                rows, ("month", "city", "config", "guide_wan", "discount_wan", "price_wan", "collected_at"))
            filter_text = (f"series='{model}' AND discount_desc<>'到店面议' AND qc_flag='ok' "
                           "AND abs(guide-discount-deal)<=0.02")
            receipt = (f"R-PRICE-XL-{model}-{as_of.replace('-', '')}-{fingerprint[:12]}"
                       if rows else _query_receipt(
                           "XL", model, "public.terminal_price_4d_landing", filter_text, query_date))
            block["columns"]["editor_market_price"] = {
                "source_table": "public.terminal_price_4d_landing",
                "filter": filter_text,
                "n": stats["n"], "median_wan": stats["median"],
                "p25_wan": stats["p25"], "p75_wan": stats["p75"],
                "window": (f"{min(r['month'] for r in rows)}~{max(r['month'] for r in rows)}"
                           if rows else ""),
                "as_of": as_of, "skipped_no_price": skipped,
                "receipt_id": receipt, "record_fingerprint_sha256": fingerprint,
            }
            if stats["n"]:
                source_rows.append({
                    "source_type": "库表", "source_id": "public.terminal_price_4d_landing",
                    "as_of": as_of, "basis": "编辑行情",
                    "value": f"{model} n={stats['n']} 中位 {stats['median']} 万元",
                    "receipt_or_url": receipt,
                })
            else:
                block["columns"]["editor_market_price"].update(
                    {"query_receipt_id": receipt, "query_date": query_date})
                source_rows.append({
                    "source_type": "查询回执", "source_id": "public.terminal_price_4d_landing",
                    "as_of": query_date, "basis": "编辑行情",
                    "value": f"{model} n=0（过滤后 0 条可解析记录）",
                    "receipt_or_url": receipt,
                })

            policy_rows = _policy(cur, model)
            as_of = max((row["date"] or row["collected_at"] for row in policy_rows), default="")
            fingerprint = _fingerprint(
                policy_rows, ("source", "offer_wan", "list_wan", "discount_wan", "date", "url"))
            receipt = (f"R-PRICE-POL-{model}-{as_of.replace('-', '')}-{fingerprint[:12]}"
                       if policy_rows else "")
            block["columns"]["editor_market_policy"] = {
                "source_table": "policy_monitor.*_vehicle_discount_events",
                "filter": f"model_name ILIKE '%{model}%'",
                "n": len(policy_rows), "as_of": as_of,
                "receipt_id": receipt, "record_fingerprint_sha256": fingerprint,
                "events": policy_rows,
            }
            seen_urls: set[str] = set()
            for item in policy_rows:
                if all(item[key] is None for key in ("offer_wan", "list_wan", "discount_wan")):
                    continue
                url = str(item["url"] or "")
                if not url or url in seen_urls:
                    continue  # 同一篇文章只算一条来源，不按栏目重复计数
                seen_urls.add(url)
                source_rows.append({
                    "source_type": "库表", "source_id": item["table"],
                    "as_of": item["date"] or item["collected_at"], "basis": "政策",
                    "value": (f"{model} "
                              + (f"报价 {item['offer_wan']} 万元" if item["offer_wan"] is not None else "")
                              + (f"优惠 {item['discount_wan']} 万元" if item["discount_wan"] is not None else "")),
                    "receipt_or_url": url,
                })

        for column, tag in (("dongchedi_owner_price", "懂车帝自报"),
                            ("user_submitted_price", "汽车之家自报"),
                            ("editor_market_price", "编辑行情价")):
            payload = (block["columns"].get(column) or {})
            if payload.get("n"):
                continue
            others = {key: (block["columns"].get(key) or {}).get("n") or 0
                      for key in ("dongchedi_owner_price", "user_submitted_price",
                                  "editor_market_price") if key != column}
            has_other_sample = any(others.values())
            query_receipt = payload.get("query_receipt_id") or payload.get("receipt_id") or ""
            if has_other_sample:
                kind = "coverage_gap"
                fact = (
                    f"{model} 在{tag}列按 {payload.get('source_table')} 过滤条件【{payload.get('filter')}】"
                    f"查询，结果 n=0，查询时点 {query_date}，查询回执 {query_receipt}。"
                    f"同车在其它价格列样本量为 {others}，说明该车有成交记录、只是这一源未覆盖，"
                    "属于数据覆盖缺口（数据状态），不是市场信号。"
                    "影响：该列不进入跨车中位判定，也不改变其它列已有的判定。")
                signal = "覆盖缺口：源表未收录该车系成交记录，需补采而非等待市场放量"
            else:
                sales_value, sales_receipt = sales.get(model, (0, ""))
                kind = "market_signal"
                fact = (
                    f"{model} 在{tag}列按 {payload.get('source_table')} 过滤条件【{payload.get('filter')}】"
                    f"查询，结果 n=0，查询时点 {query_date}，查询回执 {query_receipt}。"
                    + (f"同车 2026-10 月销量 {sales_value} 辆（回执 {sales_receipt}），" if sales_receipt else "")
                    + f"三列价格样本同时为 0。这不是数据缺口，而是市场信号：该车终端可采集成交样本本身接近零，"
                    f"样本量不足以支撑成交价中位。影响：{tag}列不参与跨车判定，"
                    "价格优势不能由成交价成立，只能用指导价与配置密度说明。")
                signal = f"市场信号：终端成交样本近乎为零（2026-10 月销量 {sales_value} 辆），成交价侧无统计意义"
            block["facts"].append({
                "column": column, "column_label": tag, "kind": kind,
                "query_table": payload.get("source_table") or "",
                "filter": payload.get("filter") or "",
                "as_of": query_date,
                "query_receipt_id": query_receipt,
                "signal": signal,
                "fact": fact,
            })
        receipts["models"][model] = block

    # 月销时序：图中用到的月份窗口（2026-10 已由矩阵回执覆盖，这里补 08/09 两月）
    monthly_periods = ("2026-08", "2026-09")
    receipts["sales_monthly"] = {}
    for model in models:
        monthly = _sales_monthly(cur, model, monthly_periods)
        receipts["sales_monthly"][model] = monthly
        for row in monthly:
            if not row["period"] or not row["volume"]:
                continue
            source_rows.append({
                "source_type": "库表",
                "source_id": "external_data.xl16888_model_sales_monthly",
                "as_of": f"{row['period']}-01",
                "basis": "零售",
                "value": f"{model} {row['period']} 月销量 {row['volume']} 辆",
                "receipt_or_url": (
                    f"R-DBSALES-XL-xl16888-{row['collected_at'].replace('-', '')}"
                    f"-{hashlib.sha256(model.encode('utf-8')).hexdigest()[:6]}-{row['period']}"
                ),
            })

    # 口碑均分：按平台聚合，样本量 >0 才出回执；全 0 的车型在报告里显式记为“无口碑样本”
    receipts["koubei"] = {}
    for model in models:
        rows = _koubei(cur, model)
        receipts["koubei"][model] = rows
        for row in rows:
            if not row["n"] or row["average_score"] is None:
                continue
            source_rows.append({
                "source_type": "库表",
                "source_id": row["table"],
                "as_of": row["collected_at"] or "",
                "basis": "自报",
                "value": (f"{model} {row['label']} n={row['n']} 均分 {row['average_score']}"),
                "receipt_or_url": (
                    f"R-KOUBEI-{row['table'].split('.')[-1].replace('_koubei', '').upper()}"
                    f"-{hashlib.sha256(model.encode('utf-8')).hexdigest()[:6]}"
                    f"-n{row['n']}-{row['average_score']}"
                ),
            })

    # 证据索引候选：四车款型明细（P0 申报）
    for model in models:
        car_id = car_ids[model]
        detail = _detail(cur, car_id)
        for label, raw_name, unit in DETAIL_FIELDS:
            item = detail.get(raw_name)
            if not item or not str(item["value"]).strip() or str(item["value"]).strip() in {"-", "None"}:
                continue
            value_text = str(item["value"]).split("\n")[0].strip()
            suffix = unit if unit and not value_text.endswith(unit) else ""
            if raw_name == "厂商指导价(元)" and value_text.endswith("万"):
                suffix = "元"
            source_rows.append({
                "source_type": "库表",
                "source_id": "miit.ods_pz_detail_info",
                "as_of": item["create_time"],
                "basis": "申报",
                "value": f"{model}（car_id={car_id}）{label}={value_text}{suffix}",
                "receipt_or_url": f"MIIT-PZ-{car_id}-{label}",
            })

    # 销量回执（矩阵内已有真实回执）
    for item in (matrix.get("evidence") or []):
        evidence_id = str(item.get("id") or "")
        if not evidence_id.startswith("R-DBSALES-XL-"):
            continue
        source_rows.append({
            "source_type": "库表",
            "source_id": "external_data.xl16888_model_sales_monthly",
            "as_of": str(item.get("published_at") or ""),
            "basis": "零售",
            "value": str(item.get("summary") or ""),
            "receipt_or_url": evidence_id,
        })

    (out_dir / "price-receipts.json").write_text(
        json.dumps(receipts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "source-index.json").write_text(
        json.dumps({"count": len(source_rows), "rows": source_rows}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    loader_conn.close()
    conn.close()

    summary = {
        "out": str(out_dir),
        "mapping": mapped,
        "n": {model: {column: payload.get("n")
                      for column, payload in receipts["models"][model]["columns"].items()}
              for model in models},
        "source_rows": len(source_rows),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
