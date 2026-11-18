# -*- coding: utf-8 -*-
"""把分省真实工作簿展开为省份 x 月份 x 四类动力长表。

数据来源：share-files/月度销量-省份.xlsx（31 省份 x 5 动力，2012-01 起）。
分段口径：
- 2012-01 ~ 2023-12：保留现有分省表。
- 2024-01 ~ 数据截止月：用七字段明细（省 x 动力 x 进口国产 x 系别）求和，
  业务已批准替换原来源。
工作簿中缺失的省份 x 月份 x 类别按零处理（业务已确认），整月缺失不生成该月。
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

from integrations import forecast_labels  # noqa: E402
from integrations.chronos2_data import read_workbook  # noqa: E402

COLUMNS = {"传统燃料": "ice", "纯电动": "bev", "常规混合动力": "hev", "插电式混合动力": "phev"}
OUT = ENGINE / "data" / "province_monthly_real.csv"
META = ENGINE / "data" / "province_monthly_real.meta.json"
HISTORY_END = "2023-12"
DETAIL_START = "2024-01"


def build():
    workbook = read_workbook()
    history = pd.read_csv(OUT, dtype={"ym": str})
    history = history[history["ym"] <= HISTORY_END]
    months = sorted({ym for ym, _, _ in workbook.records if ym >= DETAIL_START})
    rows = []
    for ym in months:
        for province in workbook.provinces:
            row = {"ym": ym, "province": province}
            for energy, name in COLUMNS.items():
                row[name] = int(round(workbook.records.get((ym, province, energy), 0.0)))
            rows.append(row)
    frame = pd.concat([history, pd.DataFrame(rows, columns=history.columns)], ignore_index=True)
    frame = frame.sort_values(["ym", "province"]).reset_index(drop=True)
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
    assert max_diff == 0, "分省加总与全国不一致（容差 0）"
    assert (frame.groupby("ym").size() == frame.province.nunique()).all(), "存在省份缺失的月份"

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
        "data_status": forecast_labels.DATA_STATUS_REAL,
        "missing_combination": "zero_by_user_confirmation",
        "segments": {
            "history": "2012-01~2023-12 沿用原分省表",
            "detail": "2024-01~%s 由工作簿七字段 sheet 聚合" % frame["ym"].iloc[-1],
        },
    }
    META.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已写入 %s" % OUT)
    print("月份: %s — %s，共 %d 个月；省份 %d 个；%d 行" % (
        meta["first_month"], meta["last_month"], len(nat), meta["provinces"], len(frame)))
    print("分省加总与全国最大偏差: %d 辆（容差 0）" % max_diff)
    print("工作簿 SHA256: %s" % workbook.source_hash)
    print("输出  SHA256: %s" % digest)


if __name__ == "__main__":
    main()
