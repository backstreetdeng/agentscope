# -*- coding: utf-8 -*-
"""Item I：政策面板整理为可复用特征产物（1,457 格；只读，不入库）。

输入：
  - policy_features_province_month_active_20261214.csv（31 省×47 月=1,457 格，权威计数）
  - policy_events_clean_20261212.csv（1,167 条事件，含 available_at/monitor_date）
处理：
  - 按事件规则重算每格 active 事件，与面板 active_events 对账（只报告，不改权威计数）；
  - 为每格补 feature_available_at（贡献事件 available_at 最大值）、provenance；
  - 输出事件级特征表（active_from_ym/active_to_ym/active_months）。
产出（CHRONOS-016/outputs/）：
  policy_features_province_month_v2_20261214.csv
  policy_events_feature_v2_20261214.csv
  policy_feature_dictionary_20261214.json
  policy_feature_pack_20261214.md
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6k_policy_feature_pack.py
"""
import json
from datetime import datetime
from pathlib import Path

import pandas as pd

FE = Path(__file__).resolve().parents[3]
OUT = FE / "share-files" / "tasks" / "CHRONOS-016" / "outputs"
PANEL = OUT / "policy_features_province_month_active_20261214.csv"
EVENTS = OUT / "policy_events_clean_20261212.csv"
DATA_CUTOFF = "2026-11"
MONTHS = [m for m in pd.period_range("2023-01", DATA_CUTOFF, freq="M").strftime("%Y-%m")]
PROVINCE_REMAP = {"苏州": "江苏"}


def month_of(value):
    if pd.isna(value):
        return None
    return pd.Timestamp(value).strftime("%Y-%m")


def main():
    panel = pd.read_csv(PANEL, encoding="utf-8-sig")
    events = pd.read_csv(EVENTS, encoding="utf-8-sig")
    events["province"] = events["province"].fillna("").replace(PROVINCE_REMAP)

    event_rows = []
    active = {}
    for _, row in events.iterrows():
        avail_ym = month_of(row.get("available_at"))
        if avail_ym is None:
            continue
        start_raw = month_of(row.get("policy_start_date"))
        if start_raw is None:
            # 与面板口径一致：生效日缺失的事件不计 active（只在 new_events 计一次）
            event_rows.append({
                "record_id": row.get("record_id"), "province": row["province"],
                "city": row.get("city"), "policy_name": row.get("policy_name"),
                "policy_type": row.get("policy_type"),
                "available_at": pd.Timestamp(row["available_at"]).date().isoformat(),
                "available_ym": avail_ym, "effective_start": row.get("policy_start_date"),
                "effective_end": row.get("policy_end_date"),
                "active_from_ym": "", "active_to_ym": "", "active_months": 0,
                "amount_yuan": int(row.get("amount_yuan") or 0),
                "has_subsidy": int(row.get("has_subsidy") or 0),
            })
            slot = active.setdefault((row["province"], avail_ym),
                                     {"effective": 0, "gated": 0,
                                      "max_available_at": None, "new": 0})
            slot["new"] += 1
            continue
        start = max(start_raw, MONTHS[0])
        end = month_of(row.get("policy_end_date")) or DATA_CUTOFF
        end = min(end, DATA_CUTOFF)
        months = [m for m in MONTHS if start <= m <= end] if end >= start else []
        available_at = pd.Timestamp(row["available_at"])
        event_rows.append({
            "record_id": row.get("record_id"),
            "province": row["province"],
            "city": row.get("city"),
            "policy_name": row.get("policy_name"),
            "policy_type": row.get("policy_type"),
            "available_at": available_at.date().isoformat(),
            "available_ym": avail_ym,
            "effective_start": row.get("policy_start_date"),
            "effective_end": row.get("policy_end_date"),
            "active_from_ym": start if months else "",
            "active_to_ym": end if months else "",
            "active_months": len(months),
            "amount_yuan": int(row.get("amount_yuan") or 0),
            "has_subsidy": int(row.get("has_subsidy") or 0),
        })
        for month in months:
            key = (row["province"], month)
            slot = active.setdefault(key, {"effective": 0, "gated": 0,
                                           "max_available_at": None, "new": 0})
            slot["effective"] += 1
            if avail_ym <= month:
                slot["gated"] += 1
            if month == avail_ym:
                slot["new"] += 1
            if slot["max_available_at"] is None or available_at > slot["max_available_at"]:
                slot["max_available_at"] = available_at

    enriched = panel.copy()
    enriched["province"] = enriched["province"].replace(PROVINCE_REMAP)
    rec_eff, rec_gated, max_avail, new_events, mismatch_eff = [], [], [], [], []
    for _, row in enriched.iterrows():
        slot = active.get((row["province"], row["ym"]))
        eff = int(slot["effective"]) if slot else 0
        gated = int(slot["gated"]) if slot else 0
        rec_eff.append(eff)
        rec_gated.append(gated)
        new_events.append(int(slot["new"]) if slot else 0)
        max_avail.append(slot["max_available_at"].date().isoformat()
                         if slot and slot["max_available_at"] is not None else "")
        if eff != int(row.get("active_events") or 0):
            mismatch_eff.append({"ym": row["ym"], "province": row["province"],
                                 "panel": int(row.get("active_events") or 0), "recomputed": eff})
    enriched["active_events_effective"] = rec_eff
    enriched["active_events_avail_gated"] = rec_gated
    enriched["lookahead_gap"] = enriched["active_events_effective"] - enriched["active_events_avail_gated"]
    enriched["provenance_events"] = rec_eff
    enriched["recomputed_new_events"] = new_events
    enriched["feature_available_at"] = max_avail
    enriched["count_match"] = [int(a == b) for a, b in zip(
        enriched["provenance_events"], enriched["active_events"].astype(int))]
    enriched["available_at_rule"] = ("事件 available_at(=monitor_date) 月起计入可用；"
                                     "active 有效期按 policy_start_date~policy_end_date 判定；"
                                     "avail_gated 仅统计 available_ym≤ym 的事件（无前视）")
    enriched["as_of"] = DATA_CUTOFF
    enriched["feature_version"] = "policy-province-month-v2-20261214"

    enriched.to_csv(OUT / "policy_features_province_month_v2_20261214.csv",
                    index=False, encoding="utf-8-sig")
    pd.DataFrame(event_rows).to_csv(OUT / "policy_events_feature_v2_20261214.csv",
                                    index=False, encoding="utf-8-sig")

    grid_expected = len(MONTHS) * enriched["province"].nunique()
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "purpose": "省级×月政策特征可复用产物（模型特征/看板共用），只读，不入库。",
        "panel": {
            "file": "policy_features_province_month_v2_20261214.csv",
            "rows": int(len(enriched)),
            "provinces": int(enriched["province"].nunique()),
            "months": len(MONTHS),
            "grid_expected": grid_expected,
            "grid_complete": bool(len(enriched) == grid_expected),
            "data_cutoff": DATA_CUTOFF,
        },
        "events": {
            "file": "policy_events_feature_v2_20261214.csv",
            "rows": int(len(event_rows)),
            "available_at_range": [min(r["available_at"] for r in event_rows),
                                   max(r["available_at"] for r in event_rows)],
        },
        "fields": {
            "ym": "特征月（YYYY-MM），2023-01~2026-11",
            "province": "省名（苏州→江苏归并后）",
            "new_events": "当月新增（available_at 月=当月）事件数，面板权威值",
            "active_events": "当月处于有效期的事件数，面板权威值",
            "active_with_subsidy": "active 中带金额补贴的事件数",
            "active_tradein": "active 中以旧换新/置换/报废更新事件数",
            "active_coupon": "active 中消费券/购车节类事件数",
            "active_purchase": "active 中购车补贴/奖励类事件数",
            "active_subsidy_max_wan": "active 事件单笔最高补贴（万元，多档取最大）",
            "active_events_effective": "按生效期（start/end）重算的 active 事件数（用于对账）",
            "active_events_avail_gated": "仅统计 available_ym≤ym 的 active 事件数（无前视，建模推荐）",
            "lookahead_gap": "active_events_effective − active_events_avail_gated，>0 表示面板含当月尚未发布的信息",
            "provenance_events": "同 active_events_effective（对账用）",
            "recomputed_new_events": "重算的当月新增事件数（用于对账）",
            "feature_available_at": "该格信息完整可知时间=贡献事件 available_at 最大值；无事件为空",
            "count_match": "1=重算 effective active 数与面板一致；0=不一致（保留面板值）",
            "available_at_rule": "可用时点规则说明",
            "as_of": "数据截止月（2026-11）",
            "feature_version": "特征版本号",
        },
        "availability": {
            "rule": "事件自 available_at（=monitor_date，发布/监测日）起可知；active 有效期按 "
                    "policy_start_date~policy_end_date 判定，结束缺失视为长期至数据截止。",
            "no_backfill": True,
            "recommended_column": "active_events_avail_gated（仅含 available_ym≤ym 的事件，无前视）",
            "usage": "训练/回测某月特征时，用 active_events_avail_gated；或用 "
                     "active_events 时必须以 feature_available_at≤预测起点过滤。",
        },
        "consistency": {
            "cells": int(len(enriched)),
            "effective_vs_panel_match_cells": int(enriched["count_match"].sum()),
            "effective_vs_panel_mismatch_cells": len(mismatch_eff),
            "mismatch_samples": mismatch_eff[:20],
            "lookahead_cells": int((enriched["lookahead_gap"] > 0).sum()),
            "lookahead_share": round(float((enriched["lookahead_gap"] > 0).mean()), 4),
            "lookahead_events_total": int(enriched["lookahead_gap"].clip(lower=0).sum()),
        },
        "limitations": [
            "面板计数为权威值；重算仅用于对账，不覆盖差异。",
            "政策事件来源为公共政策库快照，未覆盖全部地市级文件；available_at 为监测日，非官方发布日。",
            "省份归并仅处理已知的 苏州→江苏；其他误填未识别。",
        ],
    }
    (OUT / "policy_feature_dictionary_20261214.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# 政策特征产物 v2（省级×月，1,457 格，只读）", "",
        "- 面板 `policy_features_province_month_v2_20261214.csv`：%d 行 = %d 省 × %d 月（%s~%s），完整=%s。" % (
            len(enriched), enriched["province"].nunique(), len(MONTHS), MONTHS[0],
            MONTHS[-1], payload["panel"]["grid_complete"]),
        "- 事件表 `policy_events_feature_v2_20261214.csv`：%d 条，available_at %s~%s。" % (
            len(event_rows), payload["events"]["available_at_range"][0],
            payload["events"]["available_at_range"][1]),
        "- 对账：生效期重算 active 与面板一致 %d/%d 格；差异 %d 格（保留面板值，样本见 JSON）。" % (
            payload["consistency"]["effective_vs_panel_match_cells"], len(enriched),
            payload["consistency"]["effective_vs_panel_mismatch_cells"]),
        "- 前视检查：%d 格（%.2f%%）存在「事件已生效但当月尚未发布」，合计 %d 个事件月；"
        "建模请用 `active_events_avail_gated`。" % (
            payload["consistency"]["lookahead_cells"],
            100 * payload["consistency"]["lookahead_share"],
            payload["consistency"]["lookahead_events_total"]),
        "",
        "## available_at 口径", "",
        "- available_at = monitor_date（发布/监测日）；事件自该月起可知，不回填发布前。",
        "- `feature_available_at` = 该格贡献事件 available_at 的最大值；无事件为空。",
        "- 面板 `active_events` 按生效期统计，可能含当月尚未发布的事件（前视）；",
        "  无前视建模用 `active_events_avail_gated`，或按 `feature_available_at ≤ 预测起点` 过滤。",
        "- 结束月取 policy_end_date 所在月，缺失视为长期有效至 2026-11。",
        "",
        "## 字段口径", "",
        "| 字段 | 含义 |", "|---|---|",
    ]
    for key, desc in payload["fields"].items():
        md.append("| `%s` | %s |" % (key, desc))
    md += ["", "## 边界", ""] + ["- %s" % x for x in payload["limitations"]]
    md += ["", "- 完整字段定义与对账明细见 `policy_feature_dictionary_20261214.json`；未写库、未改生产。"]
    (OUT / "policy_feature_pack_20261214.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print(json.dumps({"panel": payload["panel"], "events": payload["events"],
                      "consistency": {k: v for k, v in payload["consistency"].items()
                                      if k != "mismatch_samples"}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
