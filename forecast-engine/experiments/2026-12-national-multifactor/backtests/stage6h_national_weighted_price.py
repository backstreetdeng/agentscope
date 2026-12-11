# -*- coding: utf-8 -*-
"""Item C：全国×月×能源四类加权成交价与优惠率原型（只读，不入库）。

数据：
  - 终端价：public.terminal_price_4d_landing（只读），2026-07~2026-11；
  - 权重：xl16888_full_energy_tagged.csv 的月度车型销量（零售，全国，至 2026-10）；
  - 车系→车型/四类：series_model_norm_20261214.csv（Item B-2 产物）。

口径：
  - 先按 (月, xl车型) 求车型均价/平均优惠率，再按该月销量加权到能源类；
  - 未加权版并列：行级均值（每行等权）与车型级均值（每车型等权）；
  - 优惠率 = discount_wan / guide_price_wan，仅 guide>0 且 discount 非空的行参与；
  - 2026-11 无销量权重（xl 截止 2026-10），加权值标 NA，仅给未加权。
能源类：ice / bev / phev_incl_erev；hev 因 xl 混动未细分单列 hev_or_phev，不计入四类。

产出（CHRONOS-016/outputs/）：
  national_energy_price_20261214.csv
  national_energy_price_20261214.{json,md}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6h_national_weighted_price.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPT = Path(__file__).resolve()
FE = SCRIPT.parents[3]
OUT = FE / "share-files" / "tasks" / "CHRONOS-016" / "outputs"
STEM = "national_energy_price_20261214"
TABLE = "public.terminal_price_4d_landing"
NORM = OUT / "series_model_norm_20261214.csv"
XL_PATH = Path(r"D:\work\2026\02_核心业务_智能体项目\11_外部采集信息\05_销量"
               r"\零售销量\xl16888_full_energy_tagged.csv")
MONTHS = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
CLASS_LABEL = {"ice": "燃油", "bev": "纯电", "phev_incl_erev": "插混含增程",
               "hev_or_phev": "混动未细分"}


def connect():
    sys.path.insert(0, str(SCRIPT.parents[4]))
    import psycopg2  # noqa: E402
    from tools.miit_tools import _load_env  # noqa: E402
    cfg = _load_env()
    conn = psycopg2.connect(
        host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
        port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
        dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
        user=cfg.get("NEW_CAR_PG_USER", ""),
        password=cfg.get("NEW_CAR_PG_PASSWORD", ""),
        connect_timeout=8,
    )
    conn.autocommit = True
    return conn


def wavg(values, weights):
    values = np.asarray(values, dtype=float)
    weights = np.asarray(weights, dtype=float)
    mask = ~np.isnan(values) & (weights > 0)
    if not mask.any():
        return None
    return float((values[mask] * weights[mask]).sum() / weights[mask].sum())


def main():
    norm = pd.read_csv(NORM, encoding="utf-8-sig")
    norm = norm[norm["xl_model"].notna() & (norm["xl_model"] != "")]
    series_map = norm.set_index("series")[["xl_model", "energy_class4", "match_method"]]

    xl = pd.read_csv(XL_PATH, encoding="utf-8-sig")
    xl["销量"] = pd.to_numeric(xl["销量"], errors="coerce").fillna(0)
    sales = xl.groupby(["月份", "车型"], as_index=False)["销量"].sum()

    conn = connect()
    with conn.cursor() as cur:
        cur.execute(
            "select month, city, series, guide_price_wan, discount_wan from %s "
            "where month between '2026-07' and '2026-11'" % TABLE)
        rows = cur.fetchall()
    conn.close()

    df = pd.DataFrame(rows, columns=["month", "city", "series", "guide", "discount"])
    df["guide"] = pd.to_numeric(df["guide"], errors="coerce")
    df["discount"] = pd.to_numeric(df["discount"], errors="coerce")
    df = df.join(series_map, on="series")
    df["energy_class4"] = df["energy_class4"].fillna("unmatched")
    df["disc_rate"] = np.where(df["guide"] > 0, df["discount"] / df["guide"], np.nan)

    matched = df[df["energy_class4"].isin(CLASS_LABEL)].copy()
    model_month = matched.groupby(["month", "xl_model", "energy_class4"], as_index=False).agg(
        guide=("guide", "mean"),
        disc_rate=("disc_rate", "mean"),
        rows=("guide", "size"),
        cities=("city", "nunique"),
    )
    model_month = model_month.merge(sales, left_on=["month", "xl_model"],
                                    right_on=["月份", "车型"], how="left")
    model_month["销量"] = model_month["销量"].fillna(0)

    records = []
    for month in MONTHS:
        month_rows = matched[matched["month"] == month]
        mm = model_month[model_month["month"] == month]
        for cls in CLASS_LABEL:
            cls_rows = month_rows[month_rows["energy_class4"] == cls]
            cls_models = mm[mm["energy_class4"] == cls]
            if len(cls_rows) == 0:
                continue
            rec = {
                "month": month,
                "energy_class": cls,
                "energy_label": CLASS_LABEL[cls],
                "rows": int(len(cls_rows)),
                "series": int(cls_rows["series"].nunique()),
                "models": int(cls_models["xl_model"].nunique()),
                "cities": int(cls_rows["city"].nunique()),
                "guide_unweighted_row": round(float(cls_rows["guide"].mean()), 4),
                "guide_unweighted_model": round(float(cls_models["guide"].mean()), 4)
                if len(cls_models) else None,
                "guide_weighted": round(wavg(cls_models["guide"], cls_models["销量"]), 4)
                if len(cls_models) and cls_models["销量"].sum() > 0 else None,
                "discount_unweighted_row": round(float(cls_rows["disc_rate"].mean()), 4)
                if cls_rows["disc_rate"].notna().any() else None,
                "discount_unweighted_model": round(float(cls_models["disc_rate"].mean()), 4)
                if cls_models["disc_rate"].notna().any() else None,
                "discount_weighted": round(wavg(cls_models["disc_rate"], cls_models["销量"]), 4)
                if len(cls_models) and cls_models["销量"].sum() > 0 else None,
                "discount_flagged_rows": int(cls_rows["discount"].notna().sum()),
                "weight_sum_10k": round(float(cls_models["销量"].sum()) / 1e4, 2),
                "weight_status": "available" if cls_models["销量"].sum() > 0 else "no_weight",
            }
            records.append(rec)

    table = pd.DataFrame(records)
    table.to_csv(OUT / (STEM + ".csv"), index=False, encoding="utf-8-sig")

    month_cov = []
    for month in MONTHS:
        mrows = df[df["month"] == month]
        mmatched = matched[matched["month"] == month]
        month_cov.append({
            "month": month,
            "rows": int(len(mrows)),
            "rows_matched": int(len(mmatched)),
            "row_match_rate": round(100.0 * len(mmatched) / max(1, len(mrows)), 2),
            "cities": int(mrows["city"].nunique()),
            "series": int(mrows["series"].nunique()),
            "series_matched": int(mmatched["series"].nunique()),
        })

    unmatched = df[~df["energy_class4"].isin(CLASS_LABEL)]
    unmatched_top = (unmatched.groupby("series").size().sort_values(ascending=False)
                     .head(15))
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "scope": {"geography": "全国（终端行为城市级，汇总到全国）", "months": MONTHS,
                  "weight_source": str(XL_PATH),
                  "weight_cutoff": "2026-10（xl 表最新月），2026-11 加权值不可用"},
        "definition": {
            "guide_price": "guide_price_wan（厂商指导价，万元）",
            "discount_rate": "discount_wan / guide_price_wan；仅 discount 非空行",
            "weighted": "先按 (月,车型) 求均值，再按该月销量加权的类均值",
            "unweighted_row": "全部终端行等权均值",
            "unweighted_model": "车型均值再等权平均",
        },
        "month_coverage": month_cov,
        "unmatched_top": [{"series": k, "rows": int(v)} for k, v in unmatched_top.items()],
        "limitations": [
            "车型销量为零售口径（xl16888），与终端价表的经销商报价不是同一采集口径，加权仅用于原型。",
            "hev 无法从 xl「混动(油电/插电未细分)」拆出，四类中 hev 缺失，混动单列不计入。",
            "未匹配车系（皮卡/微卡/商用车为主）无权重，不进入加权版；占比见 month_coverage。",
            "2026-11 权重缺失，仅有未加权值；不能把 11 月加权值与 7-10 月直接比较。",
            "全国城市覆盖 48 城（2026-07~11），不是真全国普查；报价行数受城市覆盖影响。",
        ],
    }
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    md = [
        "# 全国×月×能源类 加权成交价与优惠率原型（2026-07~11）", "",
        "- 只读原型；加权=销量权重（xl16888 零售），未加权=终端行/车型等权；单位万元。",
        "- 城市覆盖：%s。" % "、".join(
            "%s %d 城/%d 行/匹配 %.1f%%" % (m["month"], m["cities"], m["rows"],
                                           m["row_match_rate"]) for m in month_cov),
        "",
        "## 指导价（万元）", "",
        "| 月 | 类 | 加权 | 未加权(行) | 未加权(车型) | 车型数 | 行数 | 权重(万辆) | 状态 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in records:
        md.append("| %s | %s | %s | %.2f | %s | %d | %d | %.1f | %s |" % (
            r["month"], r["energy_label"],
            "—" if r["guide_weighted"] is None else "%.2f" % r["guide_weighted"],
            r["guide_unweighted_row"],
            "—" if r["guide_unweighted_model"] is None else "%.2f" % r["guide_unweighted_model"],
            r["models"], r["rows"], r["weight_sum_10k"], r["weight_status"]))
    md += ["", "## 优惠率（discount / guide）", "",
           "| 月 | 类 | 加权 | 未加权(行) | 未加权(车型) | 有优惠标注行 |",
           "|---|---|---:|---:|---:|---:|"]
    for r in records:
        md.append("| %s | %s | %s | %s | %s | %d |" % (
            r["month"], r["energy_label"],
            "—" if r["discount_weighted"] is None else "%.2f%%" % (100 * r["discount_weighted"]),
            "—" if r["discount_unweighted_row"] is None
            else "%.2f%%" % (100 * r["discount_unweighted_row"]),
            "—" if r["discount_unweighted_model"] is None
            else "%.2f%%" % (100 * r["discount_unweighted_model"]),
            r["discount_flagged_rows"]))
    md += ["", "## 边界", ""]
    md += ["- %s" % x for x in payload["limitations"]]
    (OUT / (STEM + ".md")).write_text("\n".join(md) + "\n", encoding="utf-8")

    print(table.to_string(index=False))
    print(json.dumps(month_cov, ensure_ascii=False))
    print("unmatched top:", payload["unmatched_top"][:5])


if __name__ == "__main__":
    main()
