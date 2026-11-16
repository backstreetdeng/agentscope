# -*- coding: utf-8 -*-
"""把分省真实工作簿展开为省份 x 月份 x 四类动力长表。

数据来源：share-files/月度销量-省份.xlsx（31 省份 x 5 动力，2012-01 起）。
口径：每个省份、月份、四类动力（不含燃料电池）的零售量；工作簿中缺失的
省份 x 月份 x 类别按零处理（业务已确认），整月缺失不生成该月。
输出：data/province_monthly_real.csv + data/province_monthly_real.meta.json。
"""
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

PROJECT = Path(__file__).resolve().parents[2]
ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(ENGINE))

from integrations.chronos2_data import ALL_PROVINCES, FOUR_TYPES, read_workbook  # noqa: E402

COLUMNS = {"传统燃料": "ice", "纯电动": "bev", "常规混合动力": "hev", "插电式混合动力": "phev"}
OUT = ENGINE / "data" / "province_monthly_real.csv"
META = ENGINE / "data" / "province_monthly_real.meta.json"


def build():
    workbook = read_workbook()
    months = [ym for ym, _ in workbook.series(ALL_PROVINCES, FOUR_TYPES)]
    rows = []
    for ym in months:
        for province in workbook.provinces:
            row = {"ym": ym, "province": province}
            for energy, name in COLUMNS.items():
                row[name] = int(round(workbook.records.get((ym, province, energy), 0.0)))
            rows.append(row)
    frame = pd.DataFrame(rows)[["ym", "province", "bev", "phev", "hev", "ice"]]
    return frame, workbook


def main():
    frame, workbook = build()
    nat = pd.read_csv(ENGINE / "data" / "retail_monthly.csv").set_index("ym")
    sums = frame.groupby("ym")[["bev", "phev", "hev", "ice"]].sum()
    shared = sums.join(nat[["bev", "phev", "hev", "ice"]], how="inner", lsuffix="_prov", rsuffix="_nat")
    diff = (shared[["bev_prov", "phev_prov", "hev_prov", "ice_prov"]].values
            - shared[["bev_nat", "phev_nat", "hev_nat", "ice_nat"]].values)
    max_diff = int(abs(diff).max())
    assert len(shared) == len(nat), "分省月份与全国月份不一致"
    assert max_diff <= 40 * frame.province.nunique(), "分省加总与全国偏差超出取整容差"

    frame.to_csv(OUT, index=False, encoding="utf-8")
    digest = hashlib.sha256(OUT.read_bytes()).hexdigest()
    meta = {
        "source": "PROVINCE_WORKBOOK_BY_PROVINCE_V1",
        "source_url": "forecast-engine/share-files/月度销量-省份.xlsx#分省×四类动力",
        "built_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "workbook_sha256": workbook.source_hash,
        "csv_sha256": digest,
        "rows": len(frame),
        "provinces": int(frame.province.nunique()),
        "first_month": frame["ym"].iloc[0],
        "last_month": frame["ym"].iloc[-1],
        "data_status": "real_unvalidated",
        "missing_combination": "zero_by_user_confirmation",
    }
    META.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已写入 %s" % OUT)
    print("月份: %s — %s，共 %d 个月；省份 %d 个；%d 行" % (
        meta["first_month"], meta["last_month"], len(nat), meta["provinces"], len(frame)))
    print("分省加总与全国最大偏差: %d 辆（取整误差级）" % max_diff)
    print("工作簿 SHA256: %s" % workbook.source_hash)
    print("输出  SHA256: %s" % digest)


if __name__ == "__main__":
    main()
