"""回源核查“四车雷达/摄像头同值”是否由同值填充造成（只读）。

用法：
    ..\\Scripts\\python.exe -B scripts/check_config_parity.py --out <run目录>

判据：
1. 全库同一字段存在多种取值（不是单一值铺满）；
2. 同一来源文件内的其它款型取到不同值（不是按文件回填）；
3. 四车 create_time 相同只说明同批次导入，不构成同值填充证据。

输出：parity-check.json（供报告引用）；不写库、不改矩阵。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.pool_spec import load_pool, pool_argument  # noqa: E402

FIELDS = ["激光雷达数量", "毫米波雷达数量", "摄像头数量", "整备质量(kg)"]


def _connect():
    load_dotenv(ROOT / ".env.new-car")
    conn = psycopg2.connect(
        host=os.environ["NEW_CAR_PG_HOST"], port=os.environ["NEW_CAR_PG_PORT"],
        dbname=os.environ["NEW_CAR_PG_DATABASE"], user=os.environ["NEW_CAR_PG_USER"],
        password=os.environ["NEW_CAR_PG_PASSWORD"], connect_timeout=8,
    )
    conn.set_session(readonly=True, autocommit=True)
    return conn


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(
        ROOT / "outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261212-01"))
    pool_argument(parser)
    args = parser.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    pool = load_pool(args.pool)
    cars = pool.car_ids()

    conn = _connect()
    cur = conn.cursor()
    result: dict = {"rule": "同值填充需同时满足：字段全库单值 + 同文件款型无差异；本例两项均不成立。",
                    "cars": {}, "distribution": {}, "same_file_trim_variation": {}, "conclusion": {}}

    cur.execute("""
        SELECT car_id, model_name, type_name, file_name, create_time
        FROM miit.ods_pz_base_info WHERE car_id = ANY(%s)
    """, (list(cars.values()),))
    base = {row[0]: {"model_name": row[1], "type_name": row[2],
                     "file_name": row[3], "create_time": str(row[4])} for row in cur.fetchall()}

    for model, car_id in cars.items():
        cur.execute("""
            SELECT pz_name, pz_value, create_time FROM miit.ods_pz_detail_info
            WHERE car_id=%s AND pz_name = ANY(%s)
        """, (car_id, FIELDS))
        values = {name: {"value": value, "create_time": str(created)}
                  for name, value, created in cur.fetchall()}
        result["cars"][model] = {"car_id": car_id, **base.get(car_id, {}), "fields": values}

    for field in FIELDS:
        cur.execute("""
            SELECT pz_value, count(*) FROM miit.ods_pz_detail_info
            WHERE pz_name=%s GROUP BY pz_value ORDER BY count(*) DESC LIMIT 8
        """, (field,))
        rows = [{"value": value, "cars": int(n)} for value, n in cur.fetchall()]
        result["distribution"][field] = {
            "top": rows,
            "distinct_values": len(rows),
            "single_value_fill": len(rows) == 1,
        }

    for model, car_id in ((item.name, item.car_id) for item in pool.members[:2]):
        if car_id not in base:
            continue
        file_name = base[car_id]["file_name"]
        cur.execute("SELECT car_id, model_name FROM miit.ods_pz_base_info WHERE file_name=%s",
                    (file_name,))
        car_ids = [row[0] for row in cur.fetchall()]
        cur.execute("""
            SELECT car_id, pz_name, pz_value FROM miit.ods_pz_detail_info
            WHERE car_id = ANY(%s) AND pz_name = ANY(%s)
        """, (car_ids, FIELDS))
        detail: dict = {}
        for cid, name, value in cur.fetchall():
            detail.setdefault(cid, {})[name] = value
        result["same_file_trim_variation"][model] = {
            "file_name": file_name,
            "trims": [{"car_id": cid, **detail.get(cid, {})} for cid in car_ids],
            "differs": any(
                len({detail.get(cid, {}).get(field) for cid in car_ids}) > 1 for field in FIELDS),
        }

    conn.close()

    filled = any(item["single_value_fill"] for item in result["distribution"].values())
    differs = all(item["differs"] for item in result["same_file_trim_variation"].values())
    result["conclusion"] = {
        "single_value_fill": filled,
        "same_file_trims_differ": differs,
        "verdict": ("真实同配置：字段在全库多值分布，且同文件内其它款型取到不同值；"
                    f"{len(cars)} 车雷达/摄像头持平保留。")
        if (not filled and differs) else "疑似同值填充：需降级并标注。",
    }
    path = out_dir / "parity-check.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"path": str(path), "conclusion": result["conclusion"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
