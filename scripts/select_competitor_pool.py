#!/usr/bin/env python
"""按可判定规则重选竞品池（只读 DB，不写矩阵）。

规则（可用参数覆盖，全部落进 pool.json 的 rule 字段）：
1. 销量口径：``external_data.xl16888_model_sales_monthly`` 的指定月份（默认 2026-10），
   第三方推定零售（retail_inferred），按月销量降序；
2. 分级口径：``miit.autohome_newcar_specs.vehicle_class`` 含 ``SUV``；
3. 价格带：销量表 ``price_min_wan`` 落在 [--price-min, --price-max]（默认 10~15 万，入门价口径）；
4. 能源口径：销售表 ``energy_type`` 多为「未标注」，改用款型级 ``miit.ods_pz_detail_info.能源类型``
   判定（纯电动 / 插电式混合动力 / 增程式 计入；汽油 / 油电混合 剔除）；
5. 款型口径：同一车系若有纯电款型，主对比取纯电（三电同口径）；款型按厂商指导价排序后取中位
   （偶数个取上中位，同价按 car_id 升序），不人工挑款；
6. 排名：通过 1–5 的车系按销量降序取前 ``--top``（默认 3）入选，其余逐条写落选理由。

输出：
- ``pool.json``：target + 入选竞品（name/car_id/series_id/trim/销量/价格带/能源/入选理由）
- ``pool-candidates.json``：全部候选与落选理由（可复核“为什么是这几台”）

用法：
    ..\\Scripts\\python.exe -B scripts/select_competitor_pool.py \\
        --out outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261212-02
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

import psycopg2
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.vehicle_model_mapping import map_name  # noqa: E402

NEW_ENERGY_TYPES = {"纯电动", "插电式混合动力", "增程式"}
ENERGY_PRIORITY = ("纯电动", "增程式", "插电式混合动力")


def _connect():
    load_dotenv(ROOT / ".env.new-car")
    conn = psycopg2.connect(
        host=os.environ["NEW_CAR_PG_HOST"], port=os.environ["NEW_CAR_PG_PORT"],
        dbname=os.environ["NEW_CAR_PG_DATABASE"], user=os.environ["NEW_CAR_PG_USER"],
        password=os.environ["NEW_CAR_PG_PASSWORD"], connect_timeout=8,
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


def _sales_rows(cur, period: str) -> list[dict[str, Any]]:
    cur.execute("""
        select model_name, sales_volume, price_min_wan, price_max_wan, energy_type,
               sales_caliber, source_grade
        from external_data.xl16888_model_sales_monthly
        where period = %s
        order by sales_volume desc, model_name asc
    """, (period,))
    columns = [item[0] for item in cur.description]
    rows = []
    for row in cur.fetchall():
        item = dict(zip(columns, row))
        item["sales_volume"] = int(item.get("sales_volume") or 0)
        rows.append(item)
    return rows


def _trim_pool(cur, series_name: str) -> list[dict[str, Any]]:
    """车系 → 款型列表（car_id + 指导价 + 能源类型），不做任何人工筛选。"""

    cur.execute("""
        select car_id, model_name, type_name from miit.ods_pz_base_info
        where model_name = %s order by car_id
    """, (series_name,))
    trims = [{"car_id": str(row[0]), "model_name": str(row[1]), "type_name": str(row[2])}
             for row in cur.fetchall()]
    if not trims:
        return []
    ids = [item["car_id"] for item in trims]
    cur.execute("""
        select car_id, pz_name, pz_value from miit.ods_pz_detail_info
        where car_id = any(%s) and pz_name in ('厂商指导价(元)', '能源类型')
    """, (ids,))
    fields: dict[str, dict[str, str]] = {}
    for car_id, name, value in cur.fetchall():
        fields.setdefault(str(car_id), {})[str(name)] = str(value or "")
    for item in trims:
        raw = fields.get(item["car_id"], {})
        guide = re.search(r"\d+(?:\.\d+)?", raw.get("厂商指导价(元)", ""))
        item["guide_wan"] = float(guide.group()) if guide else None
        item["energy_type"] = raw.get("能源类型", "").strip()
    return trims


def _pick_trim(trims: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
    """在款型里取中位指导价的一台；有纯电款型时只在纯电款型里取。"""

    valued = [item for item in trims if item.get("guide_wan") is not None]
    if not valued:
        return None, "库内款型无「厂商指导价(元)」，无法定位中位款型"
    for energy in ENERGY_PRIORITY:
        subset = [item for item in valued if item["energy_type"] == energy]
        if subset:
            ordered = sorted(subset, key=lambda item: (item["guide_wan"], item["car_id"]))
            return ordered[len(ordered) // 2], energy
    return None, "库内款型能源类型均非新能源（汽油/油电混合/空）"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, help="运行目录（pool.json 落在这里）")
    parser.add_argument("--period", default="2026-10")
    parser.add_argument("--price-min", type=float, default=10.0, help="入门价下限（万元）")
    parser.add_argument("--price-max", type=float, default=15.0, help="入门价上限（万元）")
    parser.add_argument("--top", type=int, default=3)
    parser.add_argument("--target", default="Ray7", help="目标车（不参与选池）")
    parser.add_argument("--target-car-id", default="79413")
    parser.add_argument("--target-trim", default="2027款 702 后驱EMB激光宁德版")
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    conn = _connect()
    cur = conn.cursor()
    series_rows = _series_rows(cur)
    sales_rows = _sales_rows(cur, args.period)

    target_map = map_name(args.target, series_rows)
    target_series_id = str(target_map.get("series_id") or "")
    target_sales = next(
        (row for row in sales_rows
         if row["model_name"] == args.target
         or (target_series_id and str(map_name(row["model_name"], series_rows).get("series_id") or "")
             == target_series_id)),
        None,
    )

    rule = {
        "period": args.period,
        "sales_table": "external_data.xl16888_model_sales_monthly",
        "sales_caliber": "retail_inferred（第三方推定零售，非上险）",
        "class_table": "miit.autohome_newcar_specs.vehicle_class",
        "class_filter": "vehicle_class 含「SUV」",
        "price_filter": f"销量表 price_min_wan ∈ [{args.price_min:g}, {args.price_max:g}] 万元（入门价口径）",
        "energy_filter": ("销量表 energy_type 多为「未标注」，改按款型级 "
                          "miit.ods_pz_detail_info.能源类型 判定，计入 "
                          + "/".join(sorted(NEW_ENERGY_TYPES))),
        "trim_rule": ("同车系有纯电款型时只在纯电款型内取；按厂商指导价升序取中位"
                      "（偶数个取上中位，同价按 car_id 升序）"),
        "rank": f"通过全部筛选后按月销量降序取前 {args.top}，销量相同按车名升序",
        "target": args.target,
    }

    candidates: list[dict[str, Any]] = []
    for row in sales_rows:
        name = str(row["model_name"])
        mapped = map_name(name, series_rows)
        series_id = str(mapped.get("series_id") or "")
        record: dict[str, Any] = {
            "name": name,
            "sales_2026_10": row["sales_volume"],
            "price_min_wan": float(row["price_min_wan"]) if row["price_min_wan"] is not None else None,
            "price_max_wan": float(row["price_max_wan"]) if row["price_max_wan"] is not None else None,
            "energy_type_sales": str(row.get("energy_type") or ""),
            "series_id": series_id,
            "vehicle_class": str(mapped.get("vehicle_class") or ""),
            "matched": bool(mapped.get("matched")),
            "included": False,
            "reason": "",
            "trim": "", "car_id": "", "guide_wan": None, "energy_type": "",
        }
        if name == args.target or (target_series_id and series_id == target_series_id):
            record["reason"] = "目标车，不参与选池"
            candidates.append(record)
            continue
        if not record["matched"]:
            record["reason"] = "miit.autohome_newcar_specs 未命中该车系，无法取分级/款型口径"
            candidates.append(record)
            continue
        if "SUV" not in record["vehicle_class"].upper():
            record["reason"] = f"分级为「{record['vehicle_class'] or 'unknown'}」，不是 SUV"
            candidates.append(record)
            continue
        price_min = record["price_min_wan"]
        if price_min is None or not (args.price_min <= price_min <= args.price_max):
            record["reason"] = (f"入门价 {price_min} 万元不在 "
                                f"[{args.price_min:g}, {args.price_max:g}] 带内")
            candidates.append(record)
            continue
        trims = _trim_pool(cur, str(mapped.get("series_name") or name))
        trim, note = _pick_trim(trims)
        if trim is None:
            record["reason"] = note
            candidates.append(record)
            continue
        record.update({
            "trim": trim["type_name"], "car_id": trim["car_id"],
            "guide_wan": trim["guide_wan"], "energy_type": trim["energy_type"],
        })
        record["reason"] = "通过 1–5 项筛选，进入销量排名"
        candidates.append(record)

    qualified = [item for item in candidates
                 if item["reason"].startswith("通过 1–5 项筛选")]
    qualified.sort(key=lambda item: (-item["sales_2026_10"], item["name"]))
    for index, item in enumerate(qualified, start=1):
        if index <= args.top:
            item["included"] = True
            item["reason"] = (
                f"2026-10 月销 {item['sales_2026_10']} 辆，带内排名第 {index}；"
                f"款型 {item['trim']}（{item['guide_wan']} 万元，{item['energy_type']}）"
            )
        else:
            item["reason"] = f"通过筛选，但销量排名第 {index}，前 {args.top} 才入选"

    competitors = [
        {
            "name": item["name"], "display": item["name"], "car_id": item["car_id"],
            "series_id": item["series_id"], "trim": item["trim"],
            "vehicle_class": item["vehicle_class"],
            "sales_2026_10": item["sales_2026_10"],
            "price_min_wan": item["price_min_wan"], "price_max_wan": item["price_max_wan"],
            "energy_type": item["energy_type"], "guide_wan": item["guide_wan"],
            "why": item["reason"],
        }
        for item in qualified if item["included"]
    ]
    if len(competitors) < args.top:
        print(f"合格候选不足：只选出 {len(competitors)} 台（要求 {args.top} 台），"
              f"请放宽 --price-* 或核对数据；不手工补池")
        return 2

    pool = {
        "generated_at": date.today().isoformat(),
        "rule": rule,
        "target": {
            "name": args.target,
            "display": "埃安 Ray7",
            "car_id": args.target_car_id,
            "series_id": target_series_id,
            "trim": args.target_trim,
            "vehicle_class": str(target_map.get("vehicle_class") or ""),
            "sales_2026_10": int(target_sales["sales_volume"]) if target_sales else 0,
            "price_min_wan": (float(target_sales["price_min_wan"])
                              if target_sales and target_sales["price_min_wan"] is not None else None),
            "price_max_wan": (float(target_sales["price_max_wan"])
                              if target_sales and target_sales["price_max_wan"] is not None else None),
            "why": "目标车（本专题固定），不参与选池",
        },
        "competitors": competitors,
    }
    (out / "pool.json").write_text(
        json.dumps(pool, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "pool-candidates.json").write_text(
        json.dumps({"rule": rule, "count": len(candidates), "candidates": candidates},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    conn.close()
    print(json.dumps({
        "pool": str(out / "pool.json"),
        "candidates": str(out / "pool-candidates.json"),
        "competitors": [item["name"] for item in competitors],
        "qualified": len(qualified),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
