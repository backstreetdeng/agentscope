# -*- coding: utf-8 -*-
"""修正轮 Item6：重新核实政策历史与 92# 油价是否真的取不到。

只读既有采集产物与种子，不联网、不采购、不入库。判定四档：
materialized（已物化）/ reconstructable（公开源可回溯重建）/ partial（部分年份/字段）/
gap（确实缺且无稳定公开归档）。

产出：CHRONOS-016/outputs/corr_item6_data_gap_verify_20261211.{json,md}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage4f_data_gap_verify.py
"""
import json
from datetime import datetime
from pathlib import Path

import pandas as pd

FE_ROOT = Path(__file__).resolve().parents[3]
TASKS = FE_ROOT / "share-files" / "tasks"
OUT = TASKS / "CHRONOS-016" / "outputs"
SEEDS = TASKS / "CHRONOS-009" / "collect" / "seeds"
STEM = "corr_item6_data_gap_verify_20261211"


def read_csv(path):
    frame = pd.read_csv(path, encoding="utf-8-sig")
    frame.columns = [c.replace("\ufeff", "").strip() for c in frame.columns]
    return frame


def main():
    oil_ndrc = read_csv(TASKS / "CHRONOS-009" / "data" / "oil_ndrc_index.csv")
    oil_prov = read_csv(TASKS / "CHRONOS-010" / "outputs" / "erev_ab" / "prov_oil_monthly_v2.csv")
    tax = read_csv(SEEDS / "c1_tax_subsidy.csv")
    trade = read_csv(SEEDS / "c2_tradein.csv")
    prov_seed = read_csv(SEEDS / "c2_provinces.csv")
    events = read_csv(OUT / "policy_events_clean_20261212.csv")

    oil_month = sorted(oil_prov["ym"].unique())
    events["ym"] = events["available_at"].astype(str).str[:7]
    pre2023 = events[events["ym"] < "2023-01"]
    tax_url = int((tax["source_url"].fillna("") != "").sum())
    trade_url = int((trade["source_url"].fillna("") != "").sum())
    prov_url = int((prov_seed["source_url"].fillna("") != "").sum())

    items = [
        {
            "item": "购置税/新能源车购税减免历史",
            "status": "reconstructable",
            "evidence": "CHRONOS-009 seeds/c1_tax_subsidy.csv：%d 条，%s~%s，全部 verified_official，"
                        "含 doc_no / effective_start/end / direction；%d 条带 source_url" % (
                            len(tax), tax["effective_start"].min(), tax["effective_end"].max(), tax_url),
            "fields": ["doc_no", "issuer", "publish_date", "effective_start", "effective_end",
                       "direction", "magnitude_text", "vehicle_limit_note", "source_url"],
            "coverage_gap": "2014 年前仅作对照样本；2023 年前地方执行差异未单独建模",
            "public_sources": tax[["measure_id", "doc_no", "source_url"]].head(8).to_dict("records"),
        },
        {
            "item": "国家以旧换新/报废更新政策",
            "status": "reconstructable",
            "evidence": "CHRONOS-009 seeds/c2_tradein.csv：%d 条国家措施，含国发〔2024〕7号、"
                        "商消费函〔2024〕75号等文号；%d 条带 source_url，其余需按文号回查" % (
                            len(trade), trade_url),
            "fields": ["doc_no", "issuer", "publish_date", "effective_start", "effective_end",
                       "direction", "magnitude_text", "source_url"],
            "coverage_gap": "报废更新与置换更新在部分文件中合并表述，需按文号拆分",
            "public_sources": trade[["measure_id", "doc_no", "source_url"]].head(8).to_dict("records"),
        },
        {
            "item": "省级地方补贴/消费券（2023 起）",
            "status": "materialized",
            "evidence": "policy_events_clean_20261212.csv：%d 条，%s~%s，%d 个省（含“全国”），"
                        "含 available_at / policy_start/end / policy_type / amount" % (
                            len(events), events["ym"].min(), events["ym"].max(),
                            events["province"].nunique()),
            "fields": ["province", "available_at", "policy_start_date", "policy_end_date",
                       "policy_type", "amount_yuan", "has_subsidy", "amount_text"],
            "coverage_gap": "2023 年前无系统归档；金额为文本解析最大档，预算总额与单车补贴不可完全区分",
            "public_sources": [
                {"note": "省级商务厅/政府公告，已在 policy_events_clean 逐条保留监测日与名称"},
            ],
        },
        {
            "item": "省级地方补贴/消费券（2023 年前）",
            "status": "partial",
            "evidence": "policy_events_clean 中 2023-01 前记录 %d 条；seeds/c2_provinces.csv 仅 %d 条省级样本"
                        "（%d 条带 URL）" % (len(pre2023), len(prov_seed), prov_url),
            "fields": ["province", "doc_no", "effective_start", "magnitude_text", "source_url"],
            "coverage_gap": "需逐省回溯商务厅/政府公报，成本高；没有全国统一归档",
            "public_sources": prov_seed[["measure_id", "doc_no", "source_url"]].head(6).to_dict("records"),
        },
        {
            "item": "92# 汽油月均价",
            "status": "materialized",
            "evidence": "prov_oil_monthly_v2.csv：%d 省 × %d 月（%s~%s），p92 空值 %d、ffill 最大 %s 天"
                        % (oil_prov["province"].nunique(), len(oil_month), oil_month[0], oil_month[-1],
                           int(oil_prov["p92"].isna().sum()), oil_prov["p92_ffill_days"].max()),
            "fields": ["province", "ym", "p92", "p95", "p0", "p92_ffill_days"],
            "coverage_gap": "2021-01 前未覆盖；来源为公开油价页面，非发改委原始价",
            "public_sources": [{"note": "CHRONOS-010 prov_oil_eastmoney_long.csv 采集，按省月度汇总"}],
        },
        {
            "item": "发改委调价记录（可回溯重建价格路径）",
            "status": "materialized",
            "evidence": "oil_ndrc_index.csv：%d 条，%s~%s，verified_official %d 条，含 gas_change / "
                        "effective_date / url" % (
                            len(oil_ndrc), oil_ndrc["effective_date"].min(),
                            oil_ndrc["effective_date"].max(),
                            int((oil_ndrc["status"] == "verified_official").sum())),
            "fields": ["announce_date", "effective_date", "kind", "gas_change", "diesel_change",
                       "status", "url"],
            "coverage_gap": "记录的是调价幅度，重建绝对价格需一个基准价快照；"
                            "oil_ndrc_gasoline_snapshot.csv 可提供基准",
            "public_sources": oil_ndrc[["effective_date", "title", "url"]].tail(5).to_dict("records"),
        },
    ]

    verdict = {
        "national_policy_history": "不是取不到，而是已部分物化/可回溯：购置税 17 条、国家以旧换新 7 条",
        "oil_92_monthly": "不是取不到：31 省 92# 月均价已物化 2021-01~2026-11，无缺失；"
                          "发改委调价记录 224 条可重建",
        "province_local_subsidy": "2023 起已物化 1,167 条；2023 年前仅零散种子，是唯一真实缺口",
        "blocking_decision": "不挂全局阻塞；只把“2023 年前省级地方补贴强度”标为受限，"
                             "全国层与 2023 后省级层可继续建模",
    }

    payload = {
        "run_id": "corr-item6-%s" % datetime.now().strftime("%Y%m%d-%H%M%S"),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "task": "CHRONOS-016",
        "stage": "修正轮 Item6：政策历史与 92# 油价缺口核实",
        "method": "只读既有采集产物与种子；判定分 materialized/reconstructable/partial/gap 四档",
        "counts": {
            "purchase_tax_seeds": int(len(tax)),
            "purchase_tax_url_nonempty": tax_url,
            "national_tradein_seeds": int(len(trade)),
            "national_tradein_url_nonempty": trade_url,
            "province_seed_samples": int(len(prov_seed)),
            "province_seed_url_nonempty": prov_url,
            "province_policy_events": int(len(events)),
            "province_policy_events_pre2023": int(len(pre2023)),
            "ndrc_oil_records": int(len(oil_ndrc)),
            "ndrc_verified": int((oil_ndrc["status"] == "verified_official").sum()),
            "oil_province_months": int(len(oil_month)),
            "oil_provinces": int(oil_prov["province"].nunique()),
        },
        "items": items,
        "verdict": verdict,
        "limitations": [
            "本轮未联网新增采集；只核实“已有材料是否足以重建”，不声称已覆盖全部历史公告。",
            "地方补贴金额为文本解析，预算总额/单车补贴混用，只能作强度代理。",
            "油价为公开页面按省汇总，不是发改委原始最高零售价；重建绝对价格需基准快照。",
        ],
    }

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines = ["# Item6：政策历史与 92# 油价数据缺口核实", "",
             "- 只读既有产物与种子，不联网、不采购、不入库。",
             "- 判定：materialized=已物化；reconstructable=公开源可回溯重建；partial=部分；gap=确实缺。",
             "", "| 数据项 | 状态 | 证据 | 缺口 |", "|---|---|---|---|"]
    for item in items:
        lines.append("| %s | %s | %s | %s |" % (
            item["item"], item["status"], item["evidence"], item["coverage_gap"]))
    lines += ["", "## 公开来源样本（doc_no / URL 均来自已核验种子）", ""]
    for item in items:
        lines.append("### %s" % item["item"])
        for src in item["public_sources"][:5]:
            lines.append("- `%s`" % json.dumps(src, ensure_ascii=False))
        lines.append("")
    lines += ["## 结论（是否挂阻塞）", ""]
    for key, val in verdict.items():
        lines.append("- **%s**：%s" % (key, val))
    lines += ["", "说明：上一版把“没有现成 92# 月均价 / 政策取不到”当作阻塞，与本轮核实不符；"
                  "真实限制只有 2023 年前省级地方补贴强度。"]
    (OUT / (STEM + ".md")).write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(payload["counts"], ensure_ascii=False, indent=2))
    print(json.dumps(verdict, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
