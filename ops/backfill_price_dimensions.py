"""回填矩阵 4 车型的价格维度：指导价/权益价/终端价分字段，不联网、不花钱。

用法：
    ..\\Scripts\\python.exe -B ops/backfill_price_dimensions.py --write
数据来源：
- 指导价：miit.autohome_newcar_specs.min_price（P0，款型级，聚合成车系起售价+区间）
- 终端价：public.autohome_koubei / public.dongchedi_koubei（车主成交，P1）
- 经销商 offer：policy_monitor.website/wechat_vehicle_discount_events（P2）
- 权益价：矩阵已有“价格权益”格（价格权益台账，C 置信度，P2）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

import psycopg2
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.price_normalization import (  # noqa: E402
    normalize_activity,
    normalize_dealer_offers,
    normalize_msrp,
    normalize_owner_transactions,
    parse_price_range,
    validate_price_fields,
)
from utils.vehicle_model_mapping import map_name  # noqa: E402

DEFAULT_MATRIX = ROOT / "runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-matrix.json"


def _connect():
    load_dotenv(ROOT / ".env.new-car")
    conn = psycopg2.connect(
        host=os.environ["NEW_CAR_PG_HOST"], port=os.environ["NEW_CAR_PG_PORT"],
        dbname=os.environ["NEW_CAR_PG_DATABASE"], user=os.environ["NEW_CAR_PG_USER"],
        password=os.environ["NEW_CAR_PG_PASSWORD"], connect_timeout=5,
    )
    conn.set_session(readonly=True, autocommit=True)
    return conn


def _series_rows(cur) -> list[dict[str, Any]]:
    cur.execute("""
        select series_id, series_name, brand_name, min_price, vehicle_class,
               status, updated_at, launch_date
        from miit.autohome_newcar_specs
        where series_id is not null and series_name is not null
    """)
    columns = [item[0] for item in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def _msrp_values(cur, series_id: str) -> list[str]:
    cur.execute(
        "select min_price from miit.autohome_newcar_specs where series_id=%s and min_price is not null",
        (int(series_id),))
    return [str(row[0]) for row in cur.fetchall()]


def _owner_rows(cur, series_id: str, model: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for table, source in (("public.autohome_koubei", "autohome_koubei"),
                          ("public.dongchedi_koubei", "dongchedi_koubei")):
        cur.execute(
            f"select buyprice, bought_date from {table} "
            f"where series_id_input=%s or carname ilike %s",
            (int(series_id), f"%{model}%"))
        for buyprice, bought_date in cur.fetchall():
            rows.append({"value": buyprice, "date": bought_date, "source": source})
    return rows


def _policy_rows(cur, model: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for table, source in (
        ("policy_monitor.website_vehicle_discount_events", "website"),
        ("policy_monitor.wechat_vehicle_discount_events", "wechat"),
    ):
        cur.execute(
            f"select offer_price_wan, list_price_wan, benefit_value_wan, "
            f"discount_amount_wan, activity_start_date, source_url "
            f"from {table} where model_name ilike %s",
            (f"%{model}%",))
        for offer, listed, benefit, discount, started, url in cur.fetchall():
            rows.append({
                "offer_price_wan": offer, "list_price_wan": listed,
                "benefit_value_wan": benefit, "discount_amount_wan": discount,
                "date": str(started or ""), "source": source, "source_url": url,
            })
    return rows


def _activity_cell(cells: list[dict[str, Any]], model: str) -> dict[str, Any] | None:
    for cell in cells:
        if cell.get("model") == model and cell.get("dimension") == "价格权益":
            return cell
    return None


def _trim_msrp(cells: list[dict[str, Any]], model: str) -> str:
    for cell in cells:
        if (cell.get("model") == model and cell.get("dimension") == "指导价"
                and cell.get("level") == "trim"):
            return str(cell.get("value") or "")
    return ""


def _conflicts(msrp: dict[str, Any], activity: dict[str, Any],
               terminal: dict[str, Any], trim_value: str) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    if not msrp.get("available"):
        return issues
    low, high = msrp.get("msrp_min"), msrp.get("msrp_max")
    if activity.get("activity_price_wan") and activity["activity_price_wan"] > high:
        issues.append({"type": "activity_above_msrp", "activity": activity["activity_price_wan"],
                       "msrp_max": high})
    if terminal.get("available") and terminal["median"] > high:
        issues.append({"type": "terminal_above_msrp", "median": terminal["median"],
                       "msrp_max": high})
    parsed_trim = parse_price_range(trim_value)
    if parsed_trim["msrp_min"] is not None:
        trim = parsed_trim["msrp_min"]
        if trim < low - 0.01 or trim > high + 0.01:
            issues.append({"type": "trim_outside_series_range", "trim": trim,
                           "msrp_min": low, "msrp_max": high})
    return issues


def build_price(cells: list[dict[str, Any]], model: str, series_id: str,
                cur, today: date) -> dict[str, Any]:
    msrp = normalize_msrp(_msrp_values(cur, series_id), series_id=series_id)
    owner = normalize_owner_transactions(_owner_rows(cur, series_id, model))
    dealer = normalize_dealer_offers(_policy_rows(cur, model))
    cell = _activity_cell(cells, model)
    if cell:
        activity = normalize_activity(
            cell.get("value"), as_of=str(cell.get("as_of") or ""),
            confidence="C", source_url=str(cell.get("source_url") or ""),
            today=today)
        activity["receipt_id"] = cell.get("receipt_id")
    else:
        activity = {
            "price_kind": "activity_price", "price_basis": "activity_price",
            "available": False, "reason": "矩阵无价格权益格", "source_tier": "P2",
            "p0_eligible": False, "stale": True,
        }
    trim_value = _trim_msrp(cells, model)
    conflicts = _conflicts(msrp, activity, owner, trim_value)
    for item in (msrp, activity, owner, dealer):
        if item.get("available") is False:
            continue
        problems = validate_price_fields(item)
        if problems:
            item["validation_problems"] = problems
    return {
        "generated_at": today.isoformat(),
        "series_id": series_id,
        "msrp": msrp,
        "activity_price": activity,
        "owner_transaction": owner,
        "dealer_offer": dealer,
        "trim_msrp_raw": trim_value,
        "price_conflict": conflicts,
        "stale": bool(activity.get("stale")),
        "notes": [
            "指导价是车系起售价/区间，不是款型指导价；款型级仍见矩阵指导价格。",
            "权益价来自价格权益台账（C 置信度，P2），只作参考，不进 P0。",
            "终端价是车主成交参考，不是经销商报价；只在样本足够时给分位数。",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--matrix", default=str(DEFAULT_MATRIX))
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    path = Path(args.matrix)
    matrix = json.loads(path.read_text(encoding="utf-8"))
    cells = matrix.get("cells") or []
    conn = _connect()
    cur = conn.cursor()
    rows = _series_rows(cur)
    summary = []
    try:
        for model in matrix.get("models") or []:
            name = str(model.get("name") or "")
            mapped = map_name(name, rows)
            if not mapped.get("matched"):
                model["price"] = {"available": False, "reason": mapped.get("reason")}
                summary.append({"model": name, "matched": False})
                continue
            price = build_price(cells, name, mapped["series_id"], cur, date.today())
            price["mapping"] = {
                "how": mapped.get("how"), "series_name": mapped.get("series_name"),
                "brand_name": mapped.get("brand_name"),
                "conflicts": mapped.get("conflicts") or [],
            }
            model["price"] = price
            summary.append({
                "model": name, "matched": True, "series_id": mapped["series_id"],
                "msrp_min": price["msrp"].get("msrp_min"),
                "msrp_max": price["msrp"].get("msrp_max"),
                "owner_n": price["owner_transaction"].get("n"),
                "owner_median": price["owner_transaction"].get("median"),
                "activity_available": price["activity_price"].get("available"),
                "stale": price["stale"],
            })
    finally:
        conn.close()
    if args.write:
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)
    print(json.dumps({"matrix": str(path), "written": args.write, "models": summary},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
