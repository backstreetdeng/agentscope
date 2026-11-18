# -*- coding: utf-8 -*-
"""CHRONOS-005 T001：分省×动力七列文件验收（只读，不派生数据）。

七列：年、月、省份、新能源类型、进口国产、车型系别、数量。
输出 JSON 报告，退出码 0=通过、2=不通过、3=缺文件。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]
DATA = PROJECT / "forecast-engine" / "data"
NATIONAL_CSV = DATA / "retail_monthly.csv"
PROVINCE_CSV = DATA / "province_monthly_real.csv"

START_YM = "2012-01"
COLUMNS = {
    "year": ("年", "年份", "year"),
    "month": ("月", "月份", "month"),
    "province": ("省份", "省", "province"),
    "energy": ("新能源类型", "能源类型", "动力类型", "energy"),
    "origin": ("进口国产", "国产进口", "origin"),
    "series": ("车型系别", "车系", "系别", "series"),
    "value": ("数量", "销量", "value"),
}
ENERGY_MAP = {"纯电动": "bev", "插电式混合动力": "phev",
              "常规混合动力": "hev", "传统燃料": "ice"}
EXCLUDED_ENERGY = "燃料电池"
ORIGINS = ("国产", "进口")
ZERO_FILL_RULE = "缺失的月份×省份×动力组合按零处理，派生文件需显式写零值行，不省略。"


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_provinces(path=PROVINCE_CSV):
    return sorted(pd.read_csv(path, encoding="utf-8-sig")["province"].unique())


def load_national(path=NATIONAL_CSV):
    frame = pd.read_csv(path, encoding="utf-8-sig", dtype={"ym": str})
    kinds = ["bev", "phev", "hev", "ice"]
    frame = frame.set_index("ym")
    if "total" not in frame.columns:
        frame["total"] = frame[kinds].sum(axis=1)
    return frame


def read_input(path):
    suffix = Path(path).suffix.lower()
    if suffix in (".xlsx", ".xls"):
        return pd.read_excel(path)
    if suffix == ".csv":
        return pd.read_csv(path, encoding="utf-8-sig")
    raise ValueError("不支持的输入格式：%s（仅接受 .csv/.xlsx/.xls）" % suffix)


def _check(name, ok, message, details=None, level="fail"):
    return {"name": name, "status": "pass" if ok else level,
            "message": message, "details": details or []}


def _month_grid(start, end):
    return [str(item) for item in pd.period_range(start=start, end=end, freq="M")]


def _normalize(frame):
    """列名对齐到 year/month/...；返回 (规范化帧, 缺失列)。"""
    lookup = {}
    for key, aliases in COLUMNS.items():
        for alias in aliases:
            if alias in frame.columns:
                lookup[alias] = key
                break
    mapping = {alias: key for alias, key in lookup.items()}
    normalized = frame.rename(columns=mapping)
    missing = [key for key in COLUMNS if key not in normalized.columns]
    return normalized, missing


def validate(frame, national=None, provinces=None, start_ym=START_YM, tolerance=0.0):
    provinces = list(provinces or load_provinces())
    national = load_national() if national is None else national
    normalized, missing = _normalize(frame)
    report = {"status": "fail", "checks": [], "summary": {"rows": int(len(frame))}}
    if missing:
        names = [COLUMNS[key][0] for key in missing]
        report["checks"].append(_check("columns", False,
                                       "缺少必需列：%s" % "、".join(names), names))
        return report

    data = normalized.copy()
    for key in ("year", "month", "value"):
        data[key] = pd.to_numeric(data[key], errors="coerce")
    bad_rows = data[data[["year", "month", "value"]].isna().any(axis=1)]
    if len(bad_rows):
        report["checks"].append(_check("row_parse", False,
                                       "年/月/数量存在非数值行 %d 条" % len(bad_rows),
                                       bad_rows.head(10).astype(str).to_dict("records")))
        data = data.drop(bad_rows.index)

    bad_month = data[~data["month"].between(1, 12)]
    report["checks"].append(_check("month_range", not len(bad_month),
                                   "月份取值需在 1–12，异常 %d 条" % len(bad_month),
                                   bad_month.head(10).to_dict("records")))
    data = data[data["month"].between(1, 12)]
    data["ym"] = (data["year"].astype(int).astype(str) + "-"
                  + data["month"].astype(int).astype(str).str.zfill(2))

    if data.empty:
        report["checks"].append(_check("rows", False, "过滤后没有有效数据行"))
        return report

    keys = ["ym", "province", "energy", "origin", "series"]
    duplicated = data[data.duplicated(subset=keys, keep=False)]
    report["checks"].append(_check("duplicates", not len(duplicated),
                                   "重复行 %d 条（同一 年/月/省/动力/进口国产/系别 出现多次）" % len(duplicated),
                                   duplicated[keys].head(10).to_dict("records")))

    cutoff = data["ym"].max()
    expected_months = _month_grid(start_ym, cutoff)
    missing_months = sorted(set(expected_months) - set(data["ym"]))
    report["checks"].append(_check("months", not missing_months,
                                   "应有 %s~%s 共 %d 个月，缺 %d 个月" % (start_ym, cutoff, len(expected_months), len(missing_months)),
                                   missing_months[:24]))

    unknown_provinces = sorted(set(data["province"].astype(str)) - set(provinces))
    absent_provinces = sorted(set(provinces) - set(data["province"].astype(str)))
    report["checks"].append(_check("provinces", not unknown_provinces and not absent_provinces,
                                   "省份应覆盖 %d 个；未知 %d 个，缺失 %d 个" % (len(provinces), len(unknown_provinces), len(absent_provinces)),
                                   {"unknown": unknown_provinces, "absent": absent_provinces}))

    energies = sorted(data["energy"].astype(str).unique())
    unknown_energy = sorted(set(energies) - set(ENERGY_MAP) - {EXCLUDED_ENERGY})
    report["checks"].append(_check("energy_enum", not unknown_energy,
                                   "新能源类型出现未知取值：%s" % ("、".join(unknown_energy) or "无"),
                                   unknown_energy))

    origins = sorted(data["origin"].astype(str).unique())
    unknown_origin = sorted(set(origins) - set(ORIGINS))
    report["checks"].append(_check("origin_enum", not unknown_origin,
                                   "进口国产应仅为 %s；未知取值：%s" % ("/".join(ORIGINS), "、".join(unknown_origin) or "无"),
                                   unknown_origin))

    blank_mask = data["series"].isna() | (data["series"].astype(str).str.strip() == "")
    blank_series = int(blank_mask.sum())
    report["checks"].append(_check("series", blank_series == 0,
                                   "车型系别为空 %d 条" % blank_series,
                                   data[blank_mask][keys].head(10).to_dict("records")))
    data["series"] = data["series"].astype(str).str.strip()

    known = data[data["energy"].isin(ENERGY_MAP)].copy()
    known["kind"] = known["energy"].map(ENERGY_MAP)
    pivot = (known.groupby(["ym", "kind"])["value"].sum()
             .unstack("kind").reindex(index=expected_months, columns=list(ENERGY_MAP.values())).fillna(0))

    mismatches = []
    for ym in expected_months:
        if ym not in national.index:
            mismatches.append({"ym": ym, "powertrain": "all", "expected": None,
                               "actual": None, "diff": None, "reason": "全国基准缺少该月"})
            continue
        for kind in ENERGY_MAP.values():
            expected = float(national.loc[ym, kind])
            actual = float(pivot.loc[ym, kind])
            if abs(expected - actual) > tolerance:
                mismatches.append({"ym": ym, "powertrain": kind, "expected": expected,
                                   "actual": actual, "diff": actual - expected})
    report["checks"].append(_check("national_totals", not mismatches,
                                   "分省×动力加总与全国四类逐月比对：不一致 %d 处（容差 %s）" % (len(mismatches), tolerance),
                                   mismatches[:50]))

    present = known.drop_duplicates(["ym", "province", "energy"])
    present = present[present["ym"].isin(expected_months) & present["province"].isin(provinces)]
    full = len(expected_months) * len(provinces) * len(ENERGY_MAP)
    missing_combos = max(full - len(present), 0)
    report["checks"].append(_check("missing_combinations", missing_combos == 0,
                                   "完整网格 %d 个组合，缺 %d 个（按零规则显式补零）" % (full, missing_combos),
                                   [], level="warn"))

    report["summary"].update({
        "months": len(expected_months), "month_start": start_ym, "month_end": cutoff,
        "province_count": len(sorted(set(data["province"].astype(str)) & set(provinces))),
        "energies": energies, "origins": origins,
        "series_count": int(data["series"].nunique()),
        "fuel_cell_rows": int((data["energy"] == EXCLUDED_ENERGY).sum()),
        "missing_months": missing_months,
        "missing_combinations": missing_combos,
        "zero_fill_rule": ZERO_FILL_RULE,
    })
    report["status"] = "fail" if any(item["status"] == "fail" for item in report["checks"]) else "pass"
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="分省×动力七列文件验收（只读）")
    parser.add_argument("--input", help="七列文件路径（csv/xlsx）")
    parser.add_argument("--national", help="全国基准 CSV，默认 forecast-engine/data/retail_monthly.csv")
    parser.add_argument("--json-out", help="JSON 报告输出路径")
    parser.add_argument("--tolerance", type=float, default=0.0)
    parser.add_argument("--start-ym", default=START_YM,
                        help="起始月（YYYY-MM）。整表从 2012-01 起验收；分段文件可设为 2024-01。")
    args = parser.parse_args(argv)

    if not args.input:
        report = {"status": "missing_input",
                  "message": "缺七列数据文件（年、月、省份、新能源类型、进口国产、车型系别、数量）；未提供前不派生、不回测。"}
    else:
        path = Path(args.input)
        if not path.is_file():
            report = {"status": "missing_input", "message": "文件不存在：%s" % path}
        else:
            try:
                frame = read_input(path)
                national = load_national(Path(args.national)) if args.national else None
                report = validate(frame, national=national, start_ym=args.start_ym,
                                  tolerance=args.tolerance)
                report.update({"input": str(path), "sha256": sha256(path),
                               "generated_at": datetime.now().astimezone().isoformat(timespec="seconds")})
            except (OSError, ValueError) as exc:
                report = {"status": "unreadable", "message": str(exc)}

    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    print(text)
    if args.json_out:
        Path(args.json_out).write_text(text, encoding="utf-8")
    if report["status"] == "pass":
        return 0
    return 2 if report["status"] == "fail" else 3


if __name__ == "__main__":
    sys.exit(main())
