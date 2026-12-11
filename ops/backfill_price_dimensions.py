"""回填矩阵 4 车型的价格维度：三源三列，源内统计，不联网、不花钱。

用法：
    ..\\Scripts\\python.exe -B ops/backfill_price_dimensions.py --write

数据来源与列：
- 指导价：miit.autohome_newcar_specs.min_price（P0，车系起售价+区间）
- dongchedi_owner_price：public.dongchedi_koubei（懂车帝口碑用户自填提车裸车价）
- user_submitted_price：public.autohome_koubei（汽车之家用户自报花费）
- editor_market_price：policy_monitor 折扣事件 + 矩阵价格权益台账（C 参考）
- 落地价：只取源内真实字段；当前源表无落地价字段，留空并写原因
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
from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.price_normalization import (  # noqa: E402
    estimate_landing_from_guide,
    load_landing_params,
    normalize_editor_market_price,
    normalize_msrp,
    normalize_transaction_price,
    parse_price_range,
    summarize_landing_from_rows,
    validate_landing_price,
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


def _connect_loader():
    """16888 行情表对 vectordb 角色无 SELECT，用 loader 只读账号查询。"""

    cfg = dotenv_values(ROOT / ".env")
    conn = psycopg2.connect(
        host=os.environ.get("NEW_CAR_PG_HOST", "192.168.3.146"), port=5432,
        dbname="vectordb", user=cfg["USER_INSIGHT_LOADER_USER"],
        password=cfg["USER_INSIGHT_LOADER_PASSWORD"], connect_timeout=5,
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


def _dongchedi_rows(cur, series_id: str, model: str) -> list[dict[str, Any]]:
    cur.execute("""
        select buyprice, bought_date, buyplace, specname, collected_at,
               raw_json->'buy_car_info'
        from public.dongchedi_koubei
        where series_id_input=%s or carname ilike %s
    """, (int(series_id), f"%{model}%"))
    rows = []
    for buyprice, bought_date, buyplace, specname, collected_at, info in cur.fetchall():
        info = info or {}
        rows.append({
            "source": "dongchedi_koubei",
            "price_wan": buyprice,
            "date": str(bought_date or info.get("bought_time") or ""),
            "city": str(buyplace or info.get("location") or ""),
            "config": str(specname or info.get("car_name") or ""),
            "collected_at": str(collected_at or ""),
            "raw": str(buyprice or ""),
        })
    return rows


def _autohome_rows(cur, series_id: str, model: str) -> list[dict[str, Any]]:
    cur.execute("""
        select buyprice, bought_date, coalesce(location, buyplace), specname, collected_at
        from public.autohome_koubei
        where series_id_input=%s or carname ilike %s
    """, (int(series_id), f"%{model}%"))
    return [{
        "source": "autohome_koubei",
        "price_wan": buyprice,
        "date": str(bought_date or ""),
        "city": str(city or ""),
        "config": str(specname or ""),
        "collected_at": str(collected_at or ""),
        "raw": str(buyprice or ""),
    } for buyprice, bought_date, city, specname, collected_at in cur.fetchall()]


def _policy_rows(cur, model: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for table, source, name_col in (
        ("policy_monitor.website_vehicle_discount_events", "policy_monitor.website", "source_name"),
        ("policy_monitor.wechat_vehicle_discount_events", "policy_monitor.wechat", "source_mp_name"),
    ):
        cur.execute(f"""
            select offer_price_wan, list_price_wan, discount_amount_wan,
                   activity_start_date, article_publish_date, {name_col},
                   source_url, last_seen_at
            from {table} where model_name ilike %s
        """, (f"%{model}%",))
        for offer, listed, discount, started, published, source_name, url, seen in cur.fetchall():
            rows.append({
                "source": source,
                "offer_price_wan": offer,
                "list_price_wan": listed,
                "discount_amount_wan": discount,
                "date": str(started or published or ""),
                "collected_at": str(seen or ""),
                "city": "",
                "config": str(source_name or ""),
                "raw": str(offer or discount or ""),
                "source_url": str(url or ""),
            })
    return rows


def _editor_16888_rows(cur, model: str) -> list[dict[str, Any]]:
    """车主之家行情表的可用行：精确车系、非到店面议、算术一致、质检 ok。

    只取 deal/guide/discount，不读 landing_price_wan（估算落地价暂不入报告）。
    collected_at 统一取 imported_at，date 取行情月份。
    """

    cur.execute("""
        select series, city, trim, month, pub_date, guide_price_wan, discount_wan,
               deal_price_wan, discount_desc, qc_flag, imported_at,
               landing_price_wan, purchase_tax_wan, insurance_wan, license_fee_wan
        from public.terminal_price_4d_landing
        where series = %s
          and discount_desc <> '到店面议'
          and qc_flag = 'ok'
          and abs(guide_price_wan - coalesce(discount_wan,0) - deal_price_wan) <= 0.02
    """, (model,))
    rows = []
    for (series, city, trim, month, pub_date, guide, discount, deal,
         desc, qc, imported_at, landing, tax, insurance, license_fee) in cur.fetchall():
        rows.append({
            "source": "16888",
            "offer_price_wan": deal,
            "list_price_wan": guide,
            "discount_amount_wan": discount,
            "deal_price_wan": deal,
            "guide_price_wan": guide,
            "discount_wan": discount,
            "landing_price_wan": landing,
            "purchase_tax_wan": tax,
            "insurance_wan": insurance,
            "license_fee_wan": license_fee,
            "date": str(month or ""),
            "pub_date": str(pub_date or ""),
            "collected_at": imported_at.isoformat() if imported_at else "",
            "city": str(city or ""),
            "config": str(trim or ""),
            "raw": f"deal={deal};guide={guide};discount={discount}",
            "price_basis": "editor_market",
            "confidence": "C",
            "p0_eligible": False,
            "series": str(series or ""),
            "discount_desc": str(desc or ""),
            "qc_flag": str(qc or ""),
        })
    return rows


def _activity_rows(cells: list[dict[str, Any]], model: str) -> list[dict[str, Any]]:
    rows = []
    for cell in cells:
        if cell.get("model") != model or cell.get("dimension") != "价格权益":
            continue
        rows.append({
            "source": "price_activity_ledger",
            "activity_text": str(cell.get("value") or ""),
            "date": str(cell.get("as_of") or ""),
            "collected_at": str(cell.get("as_of") or ""),
            "city": "",
            "config": "",
            "raw": str(cell.get("value") or ""),
            "receipt_id": cell.get("receipt_id"),
        })
    return rows


def _trim_msrp(cells: list[dict[str, Any]], model: str) -> str:
    for cell in cells:
        if (cell.get("model") == model and cell.get("dimension") == "指导价"
                and cell.get("level") == "trim"):
            return str(cell.get("value") or "")
    return ""


def _conflicts(msrp: dict[str, Any], dongchedi: dict[str, Any],
               user: dict[str, Any], editor: dict[str, Any], trim_value: str) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    low, high = msrp.get("msrp_min"), msrp.get("msrp_max")
    if not msrp.get("available"):
        return issues
    for column, record in (("dongchedi_owner_price", dongchedi),
                           ("user_submitted_price", user)):
        for source, payload in (record.get("by_source") or {}).items():
            median = payload.get("median")
            if median is not None and median > high + 0.01:
                issues.append({"type": f"{column}_above_msrp", "source": source,
                               "median": median, "msrp_max": high})
    for source, payload in (editor.get("by_source") or {}).items():
        offer_max = (payload.get("offer") or {}).get("max")
        if offer_max is not None and offer_max > high + 0.01:
            issues.append({"type": "editor_offer_above_msrp", "source": source,
                           "offer_max": offer_max, "msrp_max": high})
    parsed_trim = parse_price_range(trim_value)
    if parsed_trim["msrp_min"] is not None:
        trim = parsed_trim["msrp_min"]
        if trim < low - 0.01 or trim > high + 0.01:
            issues.append({"type": "trim_outside_series_range", "trim": trim,
                           "msrp_min": low, "msrp_max": high})
    return issues


def _build_landing(msrp: dict[str, Any], trim_value: str,
                   editor_rows: list[dict[str, Any]],
                   params: dict[str, Any]) -> dict[str, Any]:
    source_rows = [row for row in editor_rows
                   if row.get("landing_price_wan") is not None]
    if source_rows:
        return summarize_landing_from_rows(source_rows, params, source="16888")
    parsed = parse_price_range(trim_value)
    guide = parsed["msrp_min"] or msrp.get("msrp_min")
    if guide is None:
        return {"available": False, "price_basis": "landing_price",
                "estimate": True, "estimate_basis": "derived_from_guide_price",
                "reason": "指导价缺失，无法推算"}
    return estimate_landing_from_guide(
        guide, params, note="无成交样本，基于指导价推算；参数见 bands")


def build_price(cells: list[dict[str, Any]], model: str, series_id: str,
                cur, loader_cur, today: date,
                landing_params: dict[str, Any]) -> dict[str, Any]:
    msrp = normalize_msrp(_msrp_values(cur, series_id), series_id=series_id)
    dongchedi = normalize_transaction_price(
        _dongchedi_rows(cur, series_id, model), column="dongchedi_owner_price",
        value_keys=("price_wan", "buyprice"), landing_keys=("landing_price_wan",))
    dongchedi.pop("landing", None)
    user = normalize_transaction_price(
        _autohome_rows(cur, series_id, model), column="user_submitted_price",
        value_keys=("price_wan", "buyprice"), landing_keys=("landing_price_wan",))
    user.pop("landing", None)
    editor_rows = _policy_rows(cur, model) + _activity_rows(cells, model) \
        + _editor_16888_rows(loader_cur, model)
    editor = normalize_editor_market_price(editor_rows)
    trim_value = _trim_msrp(cells, model)
    landing = _build_landing(msrp, trim_value, editor_rows, landing_params)
    conflicts = _conflicts(msrp, dongchedi, user, editor, trim_value)

    unclassified = (
        list(dongchedi.pop("unclassified", []))
        + list(user.pop("unclassified", []))
        + list(editor.pop("unclassified", []))
    )
    total_rows = dongchedi["n"] + user["n"] + editor["n"] + len(unclassified)
    record = {
        "generated_at": today.isoformat(),
        "series_id": series_id,
        "msrp": msrp,
        "prices": {
            "dongchedi_owner_price": dongchedi,
            "user_submitted_price": user,
            "editor_market_price": editor,
        },
        "landing_price": landing,
        "unclassified": {
            "n": len(unclassified),
            "ratio": round(len(unclassified) / total_rows, 4) if total_rows else 0.0,
            "items": unclassified[:20],
        },
        "trim_msrp_raw": trim_value,
        "price_conflict": conflicts,
        "notes": [
            "三源三列：懂车帝=用户自填提车裸车价、汽车之家=用户自报、"
            "车主之家/政策监测=编辑行情；不跨列合并。",
            "分位数只在同一列、同一来源内计算；跨列只并列展示与说明差异。",
            "落地价独立成 landing_price 字段，全部标 estimate；"
            "A06/N7 用源内 editor_formula，Ray7/银河TT 用 derived_from_guide_price。",
            "落地价低/中/高三档参数见 model_config/landing_price_params.json；"
            "不同 estimate_basis 之间不做直接排名。",
        ],
    }
    for column, payload in record["prices"].items():
        problems = validate_price_fields(payload)
        if problems:
            payload["validation_problems"] = problems
    landing_problems = validate_landing_price(landing)
    if landing_problems:
        landing["validation_problems"] = landing_problems
    return record


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--matrix", default=str(DEFAULT_MATRIX))
    parser.add_argument("--landing-params",
                        default=str(ROOT / "model_config/landing_price_params.json"))
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    landing_params = load_landing_params(args.landing_params)
    path = Path(args.matrix)
    matrix = json.loads(path.read_text(encoding="utf-8-sig"))
    cells = matrix.get("cells") or []
    conn = _connect()
    cur = conn.cursor()
    loader_conn = _connect_loader()
    loader_cur = loader_conn.cursor()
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
            price = build_price(cells, name, mapped["series_id"], cur, loader_cur,
                                date.today(), landing_params)
            price["mapping"] = {
                "how": mapped.get("how"), "series_name": mapped.get("series_name"),
                "brand_name": mapped.get("brand_name"),
                "conflicts": mapped.get("conflicts") or [],
            }
            model["price"] = price
            summary.append({
                "model": name, "matched": True, "series_id": mapped["series_id"],
                "dongchedi_n": price["prices"]["dongchedi_owner_price"]["n"],
                "user_n": price["prices"]["user_submitted_price"]["n"],
                "editor_offer_n": sum(
                    item.get("offer_n", 0)
                    for item in price["prices"]["editor_market_price"]["by_source"].values()),
                "editor_16888_n": (
                    price["prices"]["editor_market_price"]["by_source"].get("16888", {})
                    .get("n", 0)),
                "unclassified_n": price["unclassified"]["n"],
                "skipped_no_price": sum(
                    item.get("skipped_no_price", 0)
                    for item in price["prices"].values()),
                "landing_available": price["landing_price"].get("available"),
                "landing_basis": price["landing_price"].get("estimate_basis"),
                "landing_mid": (
                    (price["landing_price"].get("bands") or {}).get("mid", {})
                    .get("value_wan")),
                "conflicts": len(price["price_conflict"]),
            })
    finally:
        loader_conn.close()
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
