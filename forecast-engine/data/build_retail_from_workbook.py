# -*- coding: utf-8 -*-
"""把分省真实工作簿聚合成全国月度零售序列，写入 data/retail_monthly.csv。

数据来源：share-files/月度销量-省份.xlsx（31 省份 x 5 动力，2012-01 起）。
分段口径：
- 2012-01 ~ 2023-12：保留现有全国序列，不用新数据截断历史。
- 2024-01 ~ 数据截止月：用七字段明细（省 x 动力）聚合，业务已批准替换原来源。
total = bev + phev + hev + ice，保持引擎入库恒等式。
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

from integrations.chronos2_data import read_workbook, ALL_PROVINCES  # noqa: E402
from ingest.ingest import validate  # noqa: E402

COLUMNS = {"传统燃料": "ice", "纯电动": "bev", "常规混合动力": "hev", "插电式混合动力": "phev"}
OUT = ENGINE / "data" / "retail_monthly.csv"
HISTORY_END = "2023-12"
DETAIL_START = "2024-01"


def build():
    workbook = read_workbook()
    detail = pd.DataFrame({name: pd.Series(dict(workbook.series(ALL_PROVINCES, energy)))
                           for energy, name in COLUMNS.items()}).sort_index()
    detail = detail[detail.index >= DETAIL_START]
    detail["total"] = detail[["bev", "phev", "hev", "ice"]].sum(axis=1)
    detail = detail[["total", "bev", "phev", "hev", "ice"]].round().astype("int64")
    detail.index.name = "ym"
    history = pd.read_csv(OUT, dtype={"ym": str}).set_index("ym")
    history = history[history.index <= HISTORY_END]
    frame = pd.concat([history, detail]).sort_index().reset_index()
    expected = pd.period_range(frame["ym"].iloc[0], frame["ym"].iloc[-1], freq="M").astype(str)
    assert list(frame["ym"]) == list(expected), "全国序列月份不连续"
    return frame, workbook


def main():
    frame, workbook = build()
    validate(frame)
    frame.to_csv(OUT, index=False, encoding="utf-8")
    digest = hashlib.sha256(OUT.read_bytes()).hexdigest()
    meta = {
        "source": "PROVINCE_WORKBOOK_V1",
        "source_url": "forecast-engine/share-files/月度销量-省份.xlsx#31省份合计×四类动力",
        "built_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "workbook_sha256": workbook.source_hash,
        "csv_sha256": digest,
        "rows": len(frame),
        "first_month": frame["ym"].iloc[0],
        "last_month": frame["ym"].iloc[-1],
        "provinces": len(workbook.provinces),
        "segments": {
            "history": "2012-01~2023-12 沿用原全国序列",
            "detail": "2024-01~%s 由工作簿七字段 sheet 聚合" % frame["ym"].iloc[-1],
        },
    }
    (OUT.parent / "retail_monthly.meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已写入 %s" % OUT)
    print("月份: %s — %s，共 %d 个月；省份 %d 个" % (
        frame["ym"].iloc[0], frame["ym"].iloc[-1], len(frame), len(workbook.provinces)))
    print("工作簿 SHA256: %s" % workbook.source_hash)
    print("输出  SHA256: %s" % digest)
    print(frame.tail(3).to_string(index=False))


if __name__ == "__main__":
    main()
