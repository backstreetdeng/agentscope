# -*- coding: utf-8 -*-
"""W1：CSV -> SQLite 入库 + 口径校验。
恒等式校验：bev+phev+hev+ice == total（容差2辆，四舍五入误差）。
同源重灌幂等：先删同 source+ym 再插入（MVP简化，正式版改为只追加+版本号）。
"""
import os
import json
import sys
from datetime import datetime

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from db import init_db  # noqa: E402

_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
DATA = os.path.join(_DATA_DIR, "retail_monthly.csv")
META = os.path.join(_DATA_DIR, "retail_monthly.meta.json")


def _load_meta():
    try:
        with open(META, encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return {}


_META = _load_meta()
SOURCE = _META.get("source") or "SAMPLE_PLACEHOLDER"
SOURCE_URL = _META.get("source_url")


def validate(df):
    assert set(["ym", "total", "bev", "phev", "hev", "ice"]).issubset(df.columns), "列缺失"
    assert df.duplicated("ym").sum() == 0, "ym 重复"
    assert (df[["total", "bev", "phev", "hev", "ice"]] > 0).all().all(), "存在非正值"
    diff = (df[["bev", "phev", "hev", "ice"]].sum(axis=1) - df["total"]).abs()
    bad = df[diff > 2]
    assert bad.empty, "恒等式校验失败:\n%s" % bad


def ingest(df, source=SOURCE, source_url=SOURCE_URL):
    conn = init_db()
    now = datetime.now().isoformat(timespec="seconds")
    yms = list(df["ym"])
    conn.executemany(
        "DELETE FROM indicators_raw WHERE source=? AND ym=?", [(source, y) for y in yms])
    rows = []
    for _, r in df.iterrows():
        for pt in ["total", "bev", "phev", "hev", "ice"]:
            rows.append(("retail.%s" % pt, "retail", pt, "national", r["ym"],
                         float(r[pt]), source, source_url, now))
    conn.executemany(
        "INSERT INTO indicators_raw(series_id,metric,powertrain,province,ym,value,"
        "source,source_url,collected_at) VALUES (?,?,?,?,?,?,?,?,?)", rows)
    conn.executemany("INSERT OR REPLACE INTO metric_dict VALUES (?,?,?)", [
        ("NEV渗透率", "retail.(bev+phev)/retail.total", "乘联会零售口径，PHEV含增程"),
        ("零售总量", "retail.total", "乘联会乘用车零售，单位辆"),
    ])
    conn.commit()
    conn.close()
    return len(rows)


def select_source(df, source=None):
    """按 source 过滤，并对同一 series/ym 只保留最新 collected_at。

    source 为空时要求库内只有一个数据源，否则报错，避免真实与模拟行混读。
    """
    if df.empty:
        raise ValueError("indicators 无零售数据")
    if source is None:
        sources = sorted(str(s) for s in df["source"].dropna().unique())
        if len(sources) != 1:
            raise ValueError("存在多个数据源 %s，请显式指定 source" % sources)
        source = sources[0]
    picked = df[df["source"] == source].copy()
    if picked.empty:
        raise ValueError("数据源 %s 无零售数据" % source)
    picked = picked.sort_values("collected_at", na_position="first")
    picked = picked.drop_duplicates(["series_id", "ym"], keep="last")
    return picked, source


def _load_selected(source):
    conn = init_db()
    try:
        df = pd.read_sql_query(
            "SELECT series_id, ym, value, source, collected_at FROM indicators_raw "
            "WHERE metric='retail' AND province='national'", conn)
    finally:
        conn.close()
    return select_source(df, source)


def load_wide(source=SOURCE):
    """从库读取宽表：只取指定数据源，每 series/ym 取最新 collected_at。"""
    df, _ = _load_selected(source)
    wide = df.pivot(index="ym", columns="series_id", values="value")
    wide.columns = [c.split(".")[1] for c in wide.columns]
    wide = wide[[c for c in ["total", "bev", "phev", "hev", "ice"] if c in wide.columns]]
    return wide.sort_index()


def data_version(source=SOURCE):
    """返回当前读取的数据源、截止月与源指纹，供回测/预测回执引用。"""
    df, used = _load_selected(source)
    return {
        "source": used,
        "data_cutoff": str(df["ym"].max()),
        "source_sha256": _META.get("workbook_sha256") if used == SOURCE else None,
    }


def main():
    df = pd.read_csv(DATA)
    validate(df)
    ingest(df)
    print("入库OK: %d 月 x 5序列 (source=%s)" % (len(df), SOURCE))
    print("恒等式校验通过: bev+phev+hev+ice == total")


if __name__ == "__main__":
    main()
