# -*- coding: utf-8 -*-
"""stage6i：上险权重物化（只读源文件、只写 forecast-engine/data 与 016 outputs）。

输入（只读）：
  share-files/月度报告用上险数据国产+进口2012-2026.5-发送版(1).xlsx
  share-files/月度报告用上险数据国产+进口2026.6-2026.11-月报版-全量含进口.csv

产物：
  data/insurance_model_energy_monthly_202201_202611.csv
  data/insurance_model_energy_monthly_202201_202611.meta.json
  share-files/tasks/CHRONOS-016/outputs/insurance_weight_materialize_20261213.json

口径：
  - 只物化 2022-01 起（AGENTS.md 硬性：2022 前数据不进生产）；2012-2021 行数记入 meta 备查。
  - 粒度：月 × 车型（车系名）× 新能源类型（源五类原值）× 进口国产；销量为数量求和。
  - 同一 (年,月,车型,新能源类型) 最多 14 行（差在排量/价格段/系别），必须求和不去重。
  - 燃料电池并入 bev 只在 class4 列，energy5 保留源值。
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6i_materialize_insurance_weights.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

SCRIPT = Path(__file__).resolve()
FE = SCRIPT.parents[3]
OUT = FE / "share-files" / "tasks" / "CHRONOS-016" / "outputs"
XLSX = FE / "share-files" / "月度报告用上险数据国产+进口2012-2026.5-发送版(1).xlsx"
CSV = FE / "share-files" / "月度报告用上险数据国产+进口2026.6-2026.11-月报版-全量含进口.csv"
DATA_OUT = FE / "data" / "insurance_model_energy_monthly_202201_202611.csv"
META_OUT = FE / "data" / "insurance_model_energy_monthly_202201_202611.meta.json"
RETAIL = FE / "data" / "retail_monthly.csv"
STEM = "insurance_weight_materialize_20261213"

CLASS4 = {"纯电动": "bev", "燃料电池": "bev", "插电式混合动力": "phev_erev",
          "常规混合动力": "hev", "传统燃料": "ice"}
COLS = ["企业简称", "年", "月", "车型", "新能源类型", "排量L", "排量段", "品牌",
        "车型系别", "车型类别", "车型级别", "价格段", "是否豪华", "进口国产",
        "新车型系别（使用-月报）", "电动汽车续驶里程", "价格区间", "数量"]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    xl = pd.ExcelFile(XLSX, engine="openpyxl")
    seg1 = xl.parse(xl.sheet_names[0], dtype={"排量L": str})
    seg2 = pd.read_csv(CSV, encoding="utf-8-sig", dtype={"排量L": str})
    assert list(seg1.columns) == COLS and list(seg2.columns) == COLS

    raw = pd.concat([seg1.assign(src="xlsx2012_202605"), seg2.assign(src="csv202606_202611")],
                    ignore_index=True)
    raw["ym"] = raw["年"].astype(int).astype(str) + "-" + raw["月"].astype(int).map("{:02d}".format)
    pre_rows = int((raw["ym"] < "2022-01").sum())

    prod = raw[raw["ym"] >= "2022-01"].copy()
    prod["class4"] = prod["新能源类型"].map(CLASS4)
    assert prod["class4"].notna().all(), prod["新能源类型"].unique().tolist()

    table = (prod.groupby(["ym", "车型", "新能源类型", "进口国产", "class4"], as_index=False)["数量"]
             .sum().rename(columns={"车型": "model", "新能源类型": "energy5",
                                    "进口国产": "origin", "数量": "qty",
                                    "ym": "month"}))
    table = table[["month", "model", "energy5", "class4", "origin", "qty"]]
    table = table.sort_values(["month", "model", "energy5", "origin"]).reset_index(drop=True)
    table.to_csv(DATA_OUT, index=False, encoding="utf-8-sig")

    # 校验：全国月度合计 vs 生产 retail_monthly
    agg = table.groupby("month")["qty"].sum().rename("ins_qty")
    ret = pd.read_csv(RETAIL).set_index("ym")["total"]
    j = pd.concat([agg, ret.rename("ret_qty")], axis=1, join="inner").dropna()
    mape = float((j["ins_qty"] - j["ret_qty"]).abs().div(j["ret_qty"]).mean() * 100)
    max_abs = int((j["ins_qty"] - j["ret_qty"]).abs().max())
    nonzero = int((j["ins_qty"] != j["ret_qty"]).sum())

    meta = {
        "dataset": "上险车型×月×能源权重（生产用 2022-01 起）",
        "csv": str(DATA_OUT.relative_to(FE)),
        "csv_sha256": sha256(DATA_OUT),
        "built_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "built_by": "experiments/2026-12-national-multifactor/backtests/stage6i_materialize_insurance_weights.py",
        "sources": [
            {"file": XLSX.name, "sha256": sha256(XLSX), "rows": int(len(seg1)),
             "months": "%s~%s" % (seg1.assign(ym=seg1["年"].astype(str) + "-" + seg1["月"].astype(str).str.zfill(2))["ym"].min(),
                                  seg1.assign(ym=seg1["年"].astype(str) + "-" + seg1["月"].astype(str).str.zfill(2))["ym"].max())},
            {"file": CSV.name, "sha256": sha256(CSV), "rows": int(len(seg2)),
             "months": "2026-06~2026-11"},
        ],
        "fields": {
            "month": "YYYY-MM（上险月份）",
            "model": "车型/车系名（源表原值，未归一）",
            "energy5": "源表新能源类型五类原值：传统燃料/纯电动/插电式混合动力/常规混合动力/燃料电池",
            "class4": "四类映射：ice / bev（含燃料电池）/ phev_erev / hev",
            "origin": "进口国产：国产 / 进口",
            "qty": "上险数量（同键多行求和；非去重）",
        },
        "rows": int(len(table)),
        "months": int(table["month"].nunique()),
        "first_month": str(table["month"].min()),
        "last_month": str(table["month"].max()),
        "models": int(table["model"].nunique()),
        "excluded_pre_2022_rows": pre_rows,
        "excluded_reason": "AGENTS.md 硬性：2022 年前数据只作参考不进生产；源文件仍保留 2012-01~2021-12 共 %d 行" % pre_rows,
        "validation_vs_retail_monthly": {
            "months": int(len(j)),
            "mape_pct": round(mape, 4),
            "max_abs_diff_veh": max_abs,
            "months_with_diff": nonzero,
            "threshold_pct": 0.01,
            "passed": bool(mape < 0.01),
        },
        "known_gaps": [
            "无省/市字段，不能做省×车型权重",
            "无款型（trim）字段，与终端价表只能对到车系级",
            "2026-12 无数据（源截止 2026-11）",
        ],
    }
    META_OUT.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    OUT.mkdir(parents=True, exist_ok=True)
    payload = {"generated_at": meta["built_at"], "csv_sha256": meta["csv_sha256"],
               "rows": meta["rows"], "months": meta["months"], "models": meta["models"],
               "excluded_pre_2022_rows": pre_rows,
               "validation": meta["validation_vs_retail_monthly"]}
    (OUT / (STEM + ".json")).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if not meta["validation_vs_retail_monthly"]["passed"]:
        print("FAIL: MAPE 超过 0.01%", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
