# -*- coding: utf-8 -*-
"""政策特征构造（只读 3.146，输出特征表；不写库）。

输入：public.policy_record（1,184 条，payload.补贴金额 为多档文本）
输出（CHRONOS-016/outputs/）：
  policy_events_clean_20261212.csv        清洗后事件（含解析金额、类型、available_at）
  policy_features_national_month_20261212.csv   全国×月聚合特征（2012-01~2026-11，缺月补 0）
  policy_features_province_month_20261212.csv   省×月特征（31 省，2023-01~2026-11）
  policy_cleaning_log_20261212.json       清洗留痕（去重、归并、空值、解析统计）

规则（可复现）：
- available_at = monitor_date（发布/监测日）；生效日仅用于判断“当月是否在有效期内”，
  不回填发布日之前的任何状态。
- 去重：按（政策名称, 省, 市, 生效日）分组，保留 monitor_date 最早、record_id 最小的一条。
- 省份归并：province='苏州' → '江苏'；其余原样；province='全国' 单独标记 is_national。
- 金额解析：正则 (\\d+(?:\\.\\d+)?)\\s*(万元|万|元)，统一为元，取最大值；
  文本含“不适用/无/未设/不涉及”视为无数值补贴。
- 类型（按名称正则，顺序优先）：购置税|车船税 → tax；以旧换新|置换|报废更新 → tradein；
  消费券|消费节|消费季|购车节|汽车节 → coupon；购车补贴|购车补助|汽车补贴|购车奖励 → purchase；
  新能源 → nev；其余 → other。
"""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
import psycopg2  # noqa: E402
from tools.miit_tools import _load_env  # noqa: E402

FE = Path(__file__).resolve().parents[3]
OUT = FE / "share-files" / "tasks" / "CHRONOS-016" / "outputs"
STEM = "20261212"
AMOUNT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万元|万|元)")
TYPE_RULES = [
    ("tax", re.compile(r"购置税|车船税|税率")),
    ("tradein", re.compile(r"以旧换新|置换|报废更新|淘汰更新")),
    ("coupon", re.compile(r"消费券|消费节|消费季|购车节|汽车节")),
    ("purchase", re.compile(r"购车补贴|购车补助|汽车补贴|购车奖励|消费补贴|购车券")),
    ("nev", re.compile(r"新能源")),
]
NO_AMOUNT_RE = re.compile(r"不适用|不涉及|未设|无补贴|暂无|未明确")


def parse_amount(text):
    """返回 (max_yuan, n_amounts, unit_mixed)。"""
    if not text:
        return 0, 0, False
    amounts, units = [], set()
    for value, unit in AMOUNT_RE.findall(text):
        number = float(value)
        units.add(unit)
        amounts.append(number * 10000 if unit in ("万元", "万") else number)
    if not amounts:
        return 0, 0, False
    return int(max(amounts)), len(amounts), len(units) > 1


def policy_type(name):
    for label, pattern in TYPE_RULES:
        if pattern.search(name or ""):
            return label
    return "other"


def load_events():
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
    sql = """SELECT record_id, monitor_date, province, city, policy_name,
                    policy_start_date, policy_end_date,
                    payload->>'补贴金额' AS amount_text,
                    payload->>'政策层级' AS level
             FROM public.policy_record"""
    with conn.cursor() as cur:
        cur.execute(sql)
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]
    conn.close()
    df = pd.DataFrame(rows, columns=cols)
    for col in ("monitor_date", "policy_start_date", "policy_end_date"):
        df[col] = pd.to_datetime(df[col], errors="coerce")
    return df


def month_span(start, end):
    months, year, month = [], start[0], start[1]
    while (year, month) <= (end[0], end[1]):
        months.append("%04d-%02d" % (year, month))
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return months


def build_features(events, months):
    """按 available_at 展开：事件自发布月起、至结束月（含）计为 active。"""
    nation = {m: dict.fromkeys(
        ["pol_new", "pol_active", "pol_provinces", "pol_with_subsidy",
         "pol_subsidy_max_wan", "pol_subsidy_sum_wan",
         "pol_tradein", "pol_coupon", "pol_tax", "pol_purchase", "pol_nev",
         "pol_national_events"], 0) for m in months}
    prov = {}
    for month in months:
        prov[month] = {}
    for _, row in events.iterrows():
        if pd.isna(row["monitor_date"]):
            continue
        start = row["monitor_date"].strftime("%Y-%m")
        end = (row["policy_end_date"].strftime("%Y-%m")
               if pd.notna(row["policy_end_date"]) else months[-1])
        end = max(min(end, months[-1]), start)
        active_months = [m for m in months if start <= m <= end]
        amount_wan = (row["amount_yuan"] or 0) / 10000.0
        ptype = row["policy_type"]
        is_national = row["province"] == "全国"
        for month in active_months:
            rec = nation[month]
            if month == start:
                rec["pol_new"] += 1
            rec["pol_active"] += 1
            rec["pol_with_subsidy"] += 1 if row["has_subsidy"] else 0
            rec["pol_subsidy_max_wan"] = max(rec["pol_subsidy_max_wan"], amount_wan)
            rec["pol_subsidy_sum_wan"] += amount_wan
            rec["pol_national_events"] += 1 if is_national else 0
            if ptype in ("tradein", "coupon", "tax", "purchase", "nev"):
                rec["pol_" + ptype] += 1
            if not is_national:
                entry = prov[month].setdefault(row["province"], {
                    "ev_events": 0, "ev_with_subsidy": 0, "ev_subsidy_max_wan": 0.0,
                    "ev_tradein": 0, "ev_coupon": 0, "ev_purchase": 0})
                entry["ev_events"] += 1
                entry["ev_with_subsidy"] += 1 if row["has_subsidy"] else 0
                entry["ev_subsidy_max_wan"] = max(entry["ev_subsidy_max_wan"], amount_wan)
                if ptype in ("tradein", "coupon", "purchase"):
                    entry["ev_" + ptype] += 1
    for month in months:
        nation[month]["pol_provinces"] = len(prov[month])
    nat_df = pd.DataFrame([dict(ym=m, **nation[m]) for m in months])
    rows = []
    for month in months:
        for province, values in prov[month].items():
            rows.append(dict(ym=month, province=province, **values))
    prov_df = pd.DataFrame(rows).sort_values(["ym", "province"]) if rows else pd.DataFrame()
    return nat_df, prov_df


def main():
    raw = load_events()
    log = {"read_at": datetime.now().astimezone().isoformat(timespec="seconds"),
           "rows_raw": int(len(raw))}

    raw["province_orig"] = raw["province"]
    raw["province"] = raw["province"].replace({"苏州": "江苏"})
    log["province_remap"] = int((raw["province_orig"] == "苏州").sum())
    log["province_remap_rule"] = "province='苏州' → '江苏'（市误填省字段）"

    log["start_null"] = int(raw["policy_start_date"].isna().sum())
    log["end_null"] = int(raw["policy_end_date"].isna().sum())
    log["city_null"] = int((raw["city"].fillna("") == "").sum())
    log["end_null_rule"] = "结束日为空视为长期有效，active 到数据截止月"
    log["start_null_rule"] = "生效日为空不参与 active 判断，仅按 published（monitor_date）计 pol_new"

    before = len(raw)
    raw = raw.sort_values(["monitor_date", "record_id"])
    raw["city_key"] = raw["city"].fillna("")
    dedup = raw.drop_duplicates(subset=["policy_name", "province", "city_key",
                                        "policy_start_date"], keep="first")
    removed = raw.loc[~raw["record_id"].isin(dedup["record_id"]), "record_id"].tolist()
    log["dedupe_key"] = "（政策名称, 省, 市, 生效日），保留 monitor_date 最早、record_id 最小"
    log["dedupe_removed"] = len(removed)
    log["dedupe_removed_ids"] = removed
    raw = dedup

    parsed = raw["amount_text"].fillna("").apply(parse_amount)
    raw["amount_yuan"] = [p[0] for p in parsed]
    raw["amount_count"] = [p[1] for p in parsed]
    raw["unit_mixed"] = [p[2] for p in parsed]
    raw["has_subsidy"] = (raw["amount_yuan"] > 0).astype(int)
    raw["policy_type"] = raw["policy_name"].apply(policy_type)
    log["amount_rule"] = "正则取最大档并归一为元；含“不适用/无补贴”等视为无金额"
    log["amount_parsed"] = int((raw["amount_yuan"] > 0).sum())
    log["amount_unparsed"] = int((raw["amount_yuan"] == 0).sum())
    log["amount_multi_tier"] = int((raw["amount_count"] > 1).sum())
    log["amount_unit_mixed"] = int(raw["unit_mixed"].sum())
    log["type_rule"] = {k: v.pattern for k, v in TYPE_RULES}
    log["type_counts"] = raw["policy_type"].value_counts().to_dict()
    log["available_at"] = "monitor_date（发布时间），禁止使用生效日之后的信息"

    raw["available_at"] = raw["monitor_date"]
    months = month_span((2012, 1), (2026, 11))
    nat_df, prov_df = build_features(raw, months)
    log["features_national"] = [c for c in nat_df.columns if c != "ym"]
    log["features_province"] = [c for c in prov_df.columns if c not in ("ym", "province")]
    log["months"] = [months[0], months[-1], len(months)]

    OUT.mkdir(parents=True, exist_ok=True)
    keep = ["record_id", "available_at", "monitor_date", "province", "province_orig", "city",
            "policy_name", "policy_start_date", "policy_end_date", "policy_type",
            "amount_yuan", "amount_count", "unit_mixed", "has_subsidy", "amount_text"]
    raw[keep].to_csv(OUT / ("policy_events_clean_" + STEM + ".csv"),
                     index=False, encoding="utf-8-sig")
    nat_df.to_csv(OUT / ("policy_features_national_month_" + STEM + ".csv"),
                  index=False, encoding="utf-8-sig")
    prov_df.to_csv(OUT / ("policy_features_province_month_" + STEM + ".csv"),
                   index=False, encoding="utf-8-sig")
    (OUT / ("policy_cleaning_log_" + STEM + ".json")).write_text(
        json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")

    print("events:", len(raw), "dedupe removed:", len(removed), "remap:", log["province_remap"])
    print("types:", log["type_counts"])
    print("national feature rows:", len(nat_df), "province rows:", len(prov_df))
    print("2025-06 national sample:", nat_df[nat_df.ym == "2025-06"].to_dict("records"))


if __name__ == "__main__":
    main()
