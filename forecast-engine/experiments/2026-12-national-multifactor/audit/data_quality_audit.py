# -*- coding: utf-8 -*-
"""CHRONOS-016/017 第一阶段：全国与省级销量数据质量审计（只读）。

输入（全部位于本仓库，依赖封闭）：
  forecast-engine/data/retail_monthly.csv                 全国月度四类零售
  forecast-engine/data/province_monthly_five_class.csv    分省月度五类零售（含增程拆分）
  forecast-engine/data/retail_monthly.meta.json           全国数据 meta
  forecast-engine/data/province_monthly_real.meta.json    分省数据 meta

输出：
  --national-out   全国质量 JSON（默认 CHRONOS-016/outputs/data_quality_national_20261210.json）
  --province-csv   省级逐省评估表 CSV（默认 CHRONOS-017/outputs/province_data_quality_20261210.csv）
  --province-json  省级评估明细 JSON（默认 CHRONOS-017/outputs/province_data_quality_20261210.json）

用法（项目根目录）：
  ../Scripts/python.exe -B forecast-engine/experiments/2026-12-national-multifactor/audit/data_quality_audit.py

判定阈值（执行方设定，非用户口径；理由见报告）：
  不可用：有效月份 < 55/59，或总量出现 0/负值，或四类/增程恒等式被破坏
  受限  ：月均总量 < 10000（小样本基数），或 CV > 0.32，或
          无法归因的大幅环比（|环比|>50%）>= 3 个月，或四类中 >= 3 类月均 < 300
  可用  ：不满足以上受限/不可用条件
  大幅环比先做归因：1—3 月记春节效应；2022-03—12 记疫情冲击；其余为待核实。
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

FE = Path(__file__).resolve().parents[3]

PROVINCE_CODE = {
    "北京": "110000", "天津": "120000", "河北": "130000", "山西": "140000",
    "内蒙古": "150000", "辽宁": "210000", "吉林": "220000", "黑龙江": "230000",
    "上海": "310000", "江苏": "320000", "浙江": "330000", "安徽": "340000",
    "福建": "350000", "江西": "360000", "山东": "370000", "河南": "410000",
    "湖北": "420000", "湖南": "430000", "广东": "440000", "广西": "450000",
    "海南": "460000", "重庆": "500000", "四川": "510000", "贵州": "520000",
    "云南": "530000", "西藏": "540000", "陕西": "610000", "甘肃": "620000",
    "青海": "630000", "宁夏": "640000", "新疆": "650000",
}

CLASS_COLS = ["ice", "bev", "phev", "hev", "erev"]
FOUR_COLS = ["ice", "bev", "phev_incl_erev", "hev"]

THRESHOLDS = {
    "min_valid_months": 55,
    "min_mean_total": 10000.0,
    "max_cv": 0.32,
    "max_unexplained_mom_months": 2,
    "big_mom": 0.50,
}

# 2022 年疫情冲击窗口：用于区分「数据缺陷」和「真实市场冲击」
SHOCK_2022 = {"2022-%02d" % m for m in range(3, 13)}


def attribute_mom(ym: str) -> str:
    """对大幅环比做归因，只有归因不了的才计入数据风险。"""
    month = int(ym[5:7])
    if month in (1, 2, 3):
        return "春节效应"
    if ym in SHOCK_2022:
        return "2022疫情冲击"
    return "待核实"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def month_list(start: str, end: str) -> list:
    y, m = map(int, start.split("-"))
    ey, em = map(int, end.split("-"))
    out = []
    while (y, m) <= (ey, em):
        out.append("%04d-%02d" % (y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def clean_json(obj):
    """numpy 标量转原生类型，NaN 转 None，保证 JSON 可序列化。"""
    if isinstance(obj, dict):
        return {str(k): clean_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean_json(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        val = float(obj)
        return None if not np.isfinite(val) else round(val, 6)
    if isinstance(obj, float):
        return None if not np.isfinite(obj) else round(obj, 6)
    if obj is None or isinstance(obj, (str, int, bool)):
        return obj
    return obj


def national_audit() -> dict:
    path = FE / "data" / "retail_monthly.csv"
    meta_path = FE / "data" / "retail_monthly.meta.json"
    df = pd.read_csv(path)
    df["ym"] = df["ym"].astype(str)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    cols = ["total", "bev", "phev", "hev", "ice"]
    expected = month_list(df["ym"].iloc[0], df["ym"].iloc[-1])
    missing = [m for m in expected if m not in set(df["ym"])]
    dup = int(df["ym"].duplicated().sum())

    ident = (df["total"] - df[[c for c in cols if c != "total"]].sum(axis=1)).abs()
    nonpositive = {c: int((df[c] <= 0).sum()) for c in cols}
    nulls = {c: int(df[c].isna().sum()) for c in cols}

    s = df.set_index("ym")["total"].astype(float)
    mom = s.pct_change().dropna()
    big_mom = mom[mom.abs() > 0.30].sort_values(ascending=False)
    extremes = [
        {"month": ym, "mom_pct": round(float(v) * 100, 2),
         "value": int(s.loc[ym]), "prev": int(s.shift(1).loc[ym])}
        for ym, v in big_mom.head(8).items()
    ]
    # 2024-01 历史段→明细段衔接检查（meta 声明分两段）
    break_note = None
    if "2024-01" in s.index:
        brk = s.pct_change().loc["2024-01"]
        prev12 = s.loc["2023-01":"2023-12"]
        curr12 = s.loc["2024-01":"2024-12"] if "2024-12" in s.index else None
        break_note = {
            "month": "2024-01",
            "mom_pct": round(float(brk) * 100, 2),
            "level_mom_yoy_2023": round(float(prev12.mean()), 2),
            "level_mean_2024": round(float(curr12.mean()), 2) if curr12 is not None else None,
        }

    result = {
        "source_file": "forecast-engine/data/retail_monthly.csv",
        "source_sha256": sha256(path),
        "meta": meta,
        "rows": int(len(df)),
        "first_month": df["ym"].iloc[0],
        "last_month": df["ym"].iloc[-1],
        "expected_months": len(expected),
        "missing_months": missing,
        "duplicate_months": dup,
        "identity_max_abs_diff": round(float(ident.max()), 6),
        "identity_violation_months": int((ident > 0).sum()),
        "nulls": nulls,
        "nonpositive_months": nonpositive,
        "total_mean": round(float(s.mean()), 2),
        "total_median": round(float(s.median()), 2),
        "total_cv": round(float(s.std() / s.mean()), 4),
        "total_min": int(s.min()),
        "total_max": int(s.max()),
        "mom_abs_gt30_count": int((mom.abs() > 0.30).sum()),
        "mom_extremes": extremes,
        "segment_break_2024_01": break_note,
    }

    # 与分省五类合计对照（重叠月份，逐月）
    prov = pd.read_csv(FE / "data" / "province_monthly_five_class.csv")
    prov["ym"] = prov["ym"].astype(str)
    prov_total = prov.groupby("ym")[FOUR_COLS].sum().sum(axis=1)
    common = [m for m in expected if m in set(prov_total.index)]
    diff = (prov_total.loc[common] - s.loc[common]).abs()
    result["province_sum_check"] = {
        "overlap_months": len(common),
        "overlap_start": common[0] if common else None,
        "overlap_end": common[-1] if common else None,
        "max_abs_diff": round(float(diff.max()), 6) if common else None,
        "months_with_diff_gt_0": int((diff > 0).sum()) if common else None,
        "max_rel_diff_pct": round(float((diff / s.loc[common]).max() * 100), 6) if common else None,
    }
    return result


def province_audit() -> tuple:
    path = FE / "data" / "province_monthly_five_class.csv"
    meta_path = FE / "data" / "province_monthly_real.meta.json"
    df = pd.read_csv(path)
    df["ym"] = df["ym"].astype(str)
    df["province"] = df["province"].astype(str)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    months = month_list(df["ym"].min(), df["ym"].max())
    month_set = set(months)

    df["total"] = df[FOUR_COLS].sum(axis=1)
    df["_ident_err"] = (df["phev_incl_erev"] - (df["phev"] + df["erev"])).abs()

    rows = []
    nat = pd.read_csv(FE / "data" / "retail_monthly.csv")
    nat["ym"] = nat["ym"].astype(str)
    nat_total = nat.set_index("ym")["total"]
    overlap = [m for m in months if m in nat_total.index]
    nat_sum = float(nat_total.loc[overlap].sum()) if overlap else 0.0

    for prov, g in df.groupby("province", sort=True):
        g = g.sort_values("ym")
        present = set(g["ym"])
        missing = [m for m in months if m not in present]
        dup = int(g["ym"].duplicated().sum())
        total = g.set_index("ym")["total"].reindex(months)
        neg_cols = {c: int((g[c] < 0).sum()) for c in CLASS_COLS if (g[c] < 0).any()}
        neg_cells = int(sum(neg_cols.values()))
        zero_total = int((g["total"] <= 0).sum())
        ident_err = float(g["_ident_err"].max())

        valid = total.dropna()
        mean_t = float(valid.mean()) if len(valid) else float("nan")
        med_t = float(valid.median()) if len(valid) else float("nan")
        std_t = float(valid.std()) if len(valid) > 1 else float("nan")
        cv = std_t / mean_t if mean_t and np.isfinite(mean_t) and mean_t > 0 else float("nan")
        share = float(valid.sum() / nat_sum * 100) if nat_sum else float("nan")

        mom = valid.pct_change().dropna()
        max_abs_mom = float(mom.abs().max()) if len(mom) else float("nan")
        big = mom[mom.abs() > THRESHOLDS["big_mom"]]
        attributed = {str(ym): attribute_mom(str(ym)) for ym in big.index}
        unexplained = [ym for ym, tag in attributed.items() if tag == "待核实"]

        thin_classes = []
        for c in FOUR_COLS:
            cc = g.set_index("ym")[c].reindex(months).dropna()
            if len(cc) and float(cc.mean()) < 300.0:
                thin_classes.append(c)

        reasons = []
        usable = True
        if len(valid) < THRESHOLDS["min_valid_months"]:
            usable = False
            reasons.append("有效月份 %d/%d 不足" % (len(valid), len(months)))
        if zero_total > 0:
            usable = False
            reasons.append("总量为 0/负的月份 %d 个" % zero_total)
        if ident_err > 1e-6:
            usable = False
            reasons.append("增程拆分恒等式误差 %.4f" % ident_err)
        if neg_cells > 0:
            reasons.append("负值格 %d 个（%s）" % (neg_cells, neg_cols))

        limited = False
        if usable:
            if mean_t < THRESHOLDS["min_mean_total"]:
                limited = True
                reasons.append("月均 %.0f 辆 < 10000，小样本基数" % mean_t)
            if np.isfinite(cv) and cv > THRESHOLDS["max_cv"]:
                limited = True
                reasons.append("CV %.2f > 0.32（波动偏大）" % cv)
            if len(unexplained) > THRESHOLDS["max_unexplained_mom_months"]:
                limited = True
                reasons.append("待核实大幅环比 %d 个月（%s）"
                               % (len(unexplained), ";".join(unexplained)))
            if len(thin_classes) >= 3:
                limited = True
                reasons.append("四类中 %d 类月均 < 300，不适合扩四类"
                               % len(thin_classes))

        verdict = "不可用" if not usable else ("受限" if limited else "可用")
        if not reasons:
            reasons.append("覆盖完整、无负值/零值、恒等式一致、规模与波动在阈值内")
        if attributed and not limited:
            reasons.append("大幅环比已归因：%s"
                           % ",".join("%s=%s" % (k, v) for k, v in attributed.items()))

        rows.append({
            "省份": prov,
            "行政区划代码": PROVINCE_CODE.get(prov, ""),
            "覆盖起止": "%s~%s" % (g["ym"].min(), g["ym"].max()),
            "月份数": int(len(g)),
            "缺失月份数": len(missing),
            "缺失月份": ";".join(missing),
            "重复月份数": dup,
            "负值格数": neg_cells,
            "总量零负月份数": zero_total,
            "恒等式最大误差": round(ident_err, 6),
            "月均销量": round(mean_t, 0) if np.isfinite(mean_t) else None,
            "中位月销量": round(med_t, 0) if np.isfinite(med_t) else None,
            "变异系数CV": round(cv, 3) if np.isfinite(cv) else None,
            "占全国份额%": round(share, 2) if np.isfinite(share) else None,
            "最大环比波动%": round(max_abs_mom * 100, 1) if np.isfinite(max_abs_mom) else None,
            "大幅波动月数": len(attributed),
            "大幅波动归因": ";".join("%s=%s" % (k, v) for k, v in attributed.items()),
            "待核实波动月数": len(unexplained),
            "四类薄弱类数": len(thin_classes),
            "四类薄弱类": ";".join(thin_classes),
            "判定": verdict,
            "原因": "；".join(reasons),
        })

    out = pd.DataFrame(rows).sort_values("占全国份额%", ascending=False)
    summary = {
        "source_file": "forecast-engine/data/province_monthly_five_class.csv",
        "source_sha256": sha256(path),
        "meta": meta,
        "months": months,
        "month_count": len(months),
        "province_count": int(len(out)),
        "thresholds": THRESHOLDS,
        "verdict_counts": out["判定"].value_counts().to_dict(),
        "total_roster": int(len(out)),
        "national_sum_overlap": round(nat_sum, 0),
        "rows": out.to_dict(orient="records"),
    }
    return out, summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--national-out", default=str(
        FE / "share-files" / "tasks" / "CHRONOS-016" / "outputs" / "data_quality_national_20261210.json"))
    ap.add_argument("--province-csv", default=str(
        FE / "share-files" / "tasks" / "CHRONOS-017" / "outputs" / "province_data_quality_20261210.csv"))
    ap.add_argument("--province-json", default=str(
        FE / "share-files" / "tasks" / "CHRONOS-017" / "outputs" / "province_data_quality_20261210.json"))
    args = ap.parse_args()

    nat = national_audit()
    nat["generated_at"] = datetime.now().isoformat(timespec="seconds")
    Path(args.national_out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.national_out).write_text(
        json.dumps(clean_json(nat), ensure_ascii=False, indent=2), encoding="utf-8")

    table, summary = province_audit()
    summary["generated_at"] = datetime.now().isoformat(timespec="seconds")
    Path(args.province_csv).parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(args.province_csv, index=False, encoding="utf-8-sig")
    Path(args.province_json).write_text(
        json.dumps(clean_json(summary), ensure_ascii=False, indent=2), encoding="utf-8")

    print("national:", nat["rows"], "rows", nat["first_month"], "~", nat["last_month"],
          "| missing", len(nat["missing_months"]),
          "| identity max", nat["identity_max_abs_diff"],
          "| prov-sum max diff", nat["province_sum_check"]["max_abs_diff"])
    print("province:", summary["province_count"], "provinces x", summary["month_count"], "months",
          "| verdicts", summary["verdict_counts"])
    print("written:", args.national_out)
    print("written:", args.province_csv)
    print("written:", args.province_json)


if __name__ == "__main__":
    main()
