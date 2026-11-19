# -*- coding: utf-8 -*-
"""CHRONOS-008 T004 第一步：新分省明细工作簿验收（只读）。

输入：share-files/月度零售销量数据_2022-01至2026-10.xlsx
参照：data/province_monthly_real.csv（31 省名单）、data/retail_monthly.csv（全国四类）
输出：outputs/acceptance_v2.json / acceptance_v2.md

原则：只报差异，不修数据。阻塞项不通过时退出码 1。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
SHARE = TASK_DIR.parents[1]
ENGINE = SHARE.parent
XLSX = SHARE / "月度零售销量数据_2022-01至2026-10.xlsx"
PROV_REF = ENGINE / "data" / "province_monthly_real.csv"
NAT_REF = ENGINE / "data" / "retail_monthly.csv"
OUT = TASK_DIR / "outputs"

EXPECTED_MONTHS = [f"{y}-{m:02d}" for y in range(2022, 2027) for m in range(1, 13)]
EXPECTED_MONTHS = [m for m in EXPECTED_MONTHS if m <= "2026-10"]
TYPES = ["传统燃料", "纯电动", "插电式混合动力", "常规混合动力", "燃料电池"]
TYPE_TO_COL = {"传统燃料": "ice", "纯电动": "bev",
               "插电式混合动力": "phev", "常规混合动力": "hev"}
KEY = ["ym", "使用省份", "新能源类型", "进口国产", "车型系别", "是否增程式"]


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(xlsx=XLSX, out_prefix="acceptance_v2"):
    OUT.mkdir(parents=True, exist_ok=True)
    df = pd.read_excel(xlsx)
    df["ym"] = pd.to_datetime(df["年月"], errors="coerce").dt.strftime("%Y-%m")
    df["数量"] = pd.to_numeric(df["数量"], errors="coerce")

    # 非数据行（如末尾「合计」）单独报出并从校验中剔除
    non_data = df[df["ym"].isna()]
    non_data_marker = [str(v) for v in non_data["年月"].unique()]
    df = df[df["ym"].notna()].copy()

    result = {"file": xlsx.name, "sha256": sha256(xlsx), "rows": int(len(df)),
              "non_data_rows": dict(rows=int(len(non_data)), markers=non_data_marker),
              "checks": {}}
    blockers, notices = [], []
    if len(non_data):
        notices.append(f"剔除非数据行 {len(non_data)} 行（标记：{non_data_marker}），未参与任何校验")

    # 1. 月份连续性
    months = sorted(df["ym"].unique())
    missing = [m for m in EXPECTED_MONTHS if m not in months]
    extra = [m for m in months if m not in EXPECTED_MONTHS]
    result["checks"]["months"] = dict(
        count=len(months), first=months[0], last=months[-1],
        missing=missing, extra=extra)
    if missing or extra:
        blockers.append(f"月份不连续：缺 {len(missing)} 个月、多 {len(extra)} 个月")

    # 2. 省份
    ref_prov = sorted(pd.read_csv(PROV_REF)["province"].unique())
    src_prov = sorted(df["使用省份"].unique())
    result["checks"]["provinces"] = dict(
        count=len(src_prov), missing=[p for p in ref_prov if p not in src_prov],
        extra=[p for p in src_prov if p not in ref_prov])
    if result["checks"]["provinces"]["missing"] or result["checks"]["provinces"]["extra"]:
        blockers.append("省份名单与引擎不一致")

    # 3. 动力枚举
    enum = sorted(df["新能源类型"].unique())
    result["checks"]["types"] = dict(values=enum,
                                     unexpected=[t for t in enum if t not in TYPES])
    if result["checks"]["types"]["unexpected"]:
        blockers.append("新能源类型出现未预期枚举")

    # 4. 是否增程式分布 + 非增程行是否为空
    df["是否增程式"] = df["是否增程式"].fillna("(空)")
    dist = {str(k): int(v) for k, v in df["是否增程式"].value_counts().items()}
    by_type = df.groupby(["新能源类型", "是否增程式"]).size().unstack(fill_value=0)
    blank_by_type = {t: int(by_type.loc[t].get("(空)", 0)) for t in by_type.index}
    result["checks"]["range_extender"] = dict(
        distribution=dist,
        blank_by_type=blank_by_type,
        blank_by_import={str(k): int(v) for k, v in
                         df[df["是否增程式"] == "(空)"].groupby("进口国产").size().items()})
    any_blank = sum(blank_by_type.values())
    if any_blank:
        notices.append(f"是否增程式有空值 {any_blank} 行（按动力/进口国产见 md）")

    # 5. 重复行
    dup_key = df.duplicated(subset=KEY, keep=False)
    dup_rows = int(dup_key.sum())
    dup_examples = df[dup_key].head(5)[KEY + ["数量"]].to_dict("records") if dup_rows else []
    result["checks"]["duplicates"] = dict(rows=dup_rows, examples=dup_examples)
    if dup_rows:
        blockers.append(f"唯一键重复 {dup_rows} 行")

    # 6. 加总 vs 全国
    agg = df[df["新能源类型"].isin(TYPE_TO_COL)].groupby(["ym", "新能源类型"])["数量"].sum()
    wide = agg.unstack(fill_value=0).rename(columns=TYPE_TO_COL)
    nat = pd.read_csv(NAT_REF).set_index("ym")
    cmp_rows = []
    for ym in wide.index:
        if ym not in nat.index:
            cmp_rows.append(dict(ym=ym, note="全国序列缺该月"))
            continue
        rec = {"ym": ym}
        for col in ["ice", "bev", "phev", "hev"]:
            rec[col] = int(wide.loc[ym, col] - nat.loc[ym, col])
        rec["total"] = int(wide.loc[ym].sum() - nat.loc[ym, "total"])
        cmp_rows.append(rec)
    diffs = [r for r in cmp_rows if any(r.get(c, 0) for c in ["ice", "bev", "phev", "hev", "total"])]
    split = {
        "2022-2023": [r for r in diffs if "2022-01" <= r["ym"] <= "2023-12"],
        "2024-2026": [r for r in diffs if r["ym"] >= "2024-01"],
    }
    result["checks"]["vs_national"] = dict(
        months_compared=len(cmp_rows),
        mismatch_months=len(diffs),
        mismatch_by_period={k: len(v) for k, v in split.items()},
        worst=[dict(ym=r["ym"], **{c: r.get(c, 0) for c in
                                   ["ice", "bev", "phev", "hev", "total"]})
               for r in sorted(diffs, key=lambda x: -abs(x.get("total", 0)))[:10]],
    )
    if diffs:
        blockers.append(f"分省加总与全国不一致的月份 {len(diffs)} 个")

    # 7. 空值 / 负值
    null_n = int(df["数量"].isna().sum())
    neg_n = int((df["数量"] < 0).sum())
    result["checks"]["values"] = dict(null=null_n, negative=neg_n,
                                     min=float(df["数量"].min()), max=float(df["数量"].max()))
    if null_n or neg_n:
        blockers.append(f"数量空值 {null_n} 行、负值 {neg_n} 行")

    # 8. 燃料电池
    fc = df[df["新能源类型"] == "燃料电池"]
    result["checks"]["fuel_cell"] = dict(
        rows=int(len(fc)), quantity=int(fc["数量"].sum()),
        months=int(fc["ym"].nunique()), provinces=int(fc["使用省份"].nunique()),
        excluded=True)
    notices.append(f"燃料电池 {len(fc)} 行、合计 {int(fc['数量'].sum())} 辆，按口径排除")

    # 9. 增程单独建模可行性（按省、按月）
    re_df = df[df["是否增程式"] == "是"]
    re_by_type = {str(k): int(v) for k, v in re_df.groupby("新能源类型").size().items()}
    import_qty = (df[df["进口国产"] == "进口"].groupby("新能源类型")["数量"].sum())
    total_qty = df.groupby("新能源类型")["数量"].sum()
    import_share = {str(k): round(100 * float(import_qty.get(k, 0)) / float(total_qty[k]), 2)
                    for k in total_qty.index}
    blank_qty = df[df["是否增程式"] == "(空)"].groupby("新能源类型")["数量"].sum()
    result["checks"]["range_extender"]["by_type"] = re_by_type
    result["checks"]["range_extender"]["import_quantity_share_pct"] = import_share
    result["checks"]["range_extender"]["blank_quantity_by_type"] = {
        str(k): int(v) for k, v in blank_qty.items()}
    per_prov = []
    last24 = EXPECTED_MONTHS[-24:]
    for prov, g in re_df.groupby("使用省份"):
        s = g.groupby("ym")["数量"].sum().reindex(EXPECTED_MONTHS, fill_value=0)
        per_prov.append(dict(province=prov, months=len(s), mean=round(float(s.mean()), 1),
                             min=float(s.min()), nonzero=int((s > 0).sum()),
                             mean24=round(float(s.loc[last24].mean()), 1),
                             total=float(s.sum())))
    per_prov.sort(key=lambda r: -r["mean"])
    result["checks"]["range_extender_feasibility"] = dict(
        provinces=len(per_prov), rows=per_prov,
        mean_of_means=round(sum(r["mean"] for r in per_prov) / len(per_prov), 1) if per_prov else None,
        provinces_nonzero_58=sum(1 for r in per_prov if r["nonzero"] == len(EXPECTED_MONTHS)),
        provinces_below_100=sum(1 for r in per_prov if r["mean"] < 100),
        provinces_mean24_ge_300=sum(1 for r in per_prov if r["mean24"] >= 300),
        provinces_mean24_below_300=[r["province"] for r in per_prov if r["mean24"] < 300])

    result["blockers"] = blockers
    result["notices"] = notices
    result["passed"] = not blockers
    (OUT / (out_prefix + ".json")).write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [f"# 新分省明细验收（{xlsx.name}）", "",
             f"- 行数：{len(df)}；sha256：`{result['sha256']}`",
             f"- 月份：{months[0]} ~ {months[-1]}，共 {len(months)} 个月",
             f"- 结论：**{'通过' if not blockers else '不通过'}**", ""]
    if blockers:
        lines += ["## 阻塞项", ""] + [f"- {b}" for b in blockers] + [""]
    if notices:
        lines += ["## 提示项", ""] + [f"- {n}" for n in notices] + [""]
    lines += ["## 关键分布", "",
              f"- 新能源类型：{result['checks']['types']['values']}",
              f"- 是否增程式：{dist}",
              f"- 空值按动力：{blank_by_type}",
              f"- 空值按进口国产：{result['checks']['range_extender']['blank_by_import']}",
              f"- 增程行按动力：{result['checks']['range_extender']['by_type']}",
              f"- 进口量占各动力比例：{result['checks']['range_extender']['import_quantity_share_pct']}%",
              f"- 空值行数量按动力：{result['checks']['range_extender']['blank_quantity_by_type']}",
              f"- 燃料电池：{result['checks']['fuel_cell']['rows']} 行 / "
              f"{result['checks']['fuel_cell']['quantity']} 辆，已排除", "",
              "## 与全国序列比对（差异为 0 才算对齐）", "",
              f"- 比对 {len(cmp_rows)} 个月，不一致 {len(diffs)} 个月"
              f"（2022-2023：{len(split['2022-2023'])}，2024-2026：{len(split['2024-2026'])}）", ""]
    if diffs:
        lines += ["| 月份 | ice | bev | phev | hev | total |", "|---|---:|---:|---:|---:|---:|"]
        for r in result["checks"]["vs_national"]["worst"]:
            lines.append(f"| {r['ym']} | {r['ice']} | {r['bev']} | {r['phev']} | "
                         f"{r['hev']} | {r['total']} |")
        lines.append("")
    lines += ["## 增程单独建模（按省）", "",
              f"- 有增程行的省份 {len(per_prov)} 个；58 个月全非零的省份 "
              f"{result['checks']['range_extender_feasibility']['provinces_nonzero_58']} 个；"
              f"月均 <100 辆的省份 {result['checks']['range_extender_feasibility']['provinces_below_100']} 个；"
              f"近 24 月月均 ≥300 辆（沿用记分卡既有门槛）的省份 "
              f"{result['checks']['range_extender_feasibility']['provinces_mean24_ge_300']} 个", "",
              "| 省份 | 月均(58) | 月均(近24) | 最小月 | 非零月数 |", "|---|---:|---:|---:|---:|"]
    for r in per_prov:
        lines.append(f"| {r['province']} | {r['mean']} | {r['mean24']} | {r['min']:.0f} | "
                     f"{r['nonzero']}/58 |")
    (OUT / (out_prefix + ".md")).write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps({k: v for k, v in result.items() if k != "checks"}, ensure_ascii=False))
    print(json.dumps(result["checks"]["months"], ensure_ascii=False))
    print(json.dumps(result["checks"]["provinces"], ensure_ascii=False))
    print(json.dumps(result["checks"]["types"], ensure_ascii=False))
    print(json.dumps(result["checks"]["range_extender"], ensure_ascii=False))
    print(json.dumps(result["checks"]["duplicates"], ensure_ascii=False))
    print(json.dumps(result["checks"]["vs_national"], ensure_ascii=False))
    print(json.dumps(result["checks"]["values"], ensure_ascii=False))
    print(json.dumps(result["checks"]["fuel_cell"], ensure_ascii=False))
    print(json.dumps({k: v for k, v in result["checks"]["range_extender_feasibility"].items()
                      if k != "rows"}, ensure_ascii=False))
    return 0 if not blockers else 1


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1]) if len(sys.argv) > 1 else XLSX))
