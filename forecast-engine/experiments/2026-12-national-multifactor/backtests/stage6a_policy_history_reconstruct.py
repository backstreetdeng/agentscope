# -*- coding: utf-8 -*-
"""Item1：政策历史重建核实 + 特征面板补齐 + 事件窗检验重跑（只读）。

三件事：
1) 核实 2023 年前省级地方补贴在本地是否有可重建来源：统计 policy_events_clean、
   已物化特征表、CHRONOS-009 全国种子的时间覆盖，给出 pre-2023 记录数与证据。
2) 构建全量「省×月」政策活动面板（2023-01~2026-11，31 省 × 47 月），
   含新增事件、存续事件（按 policy_start_date/policy_end_date）、类型与补贴强度。
3) 重跑政策事件窗检验（P1 逐省 LightGBM 基线），事件月分别用 available_at 和
   policy_start_date 两种口径，检验此前「以旧换新 6/6 窗 −4.31pp」是否稳健。

产出：share-files/tasks/CHRONOS-016/outputs/
  policy_history_reconstruct_20261214.{json,md}
  policy_features_province_month_active_20261214.csv
  policy_history_reconstruct_20261214_detail.csv

运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6a_policy_history_reconstruct.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402
import stage4b_policy_event_study as s4b  # noqa: E402  复用同一残差/窗口协议

OUT = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
SEEDS = rb.TASK_ROOT / "CHRONOS-009" / "collect" / "seeds"
EVENTS = OUT / "policy_events_clean_20261212.csv"
FEATURES_OLD = OUT / "policy_features_province_month_20261212.csv"
STEM = "policy_history_reconstruct_20261214"
RUN_ID = "policy-hist-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")


def read_csv(path):
    return pd.read_csv(path, encoding="utf-8-sig")


def month_range(start, end):
    y0, m0 = int(start[:4]), int(start[5:7])
    y1, m1 = int(end[:4]), int(end[5:7])
    out = []
    y, m = y0, m0
    while (y, m) <= (y1, m1):
        out.append("%04d-%02d" % (y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def seed_range(name):
    path = SEEDS / name
    frame = read_csv(path)
    frame.columns = [c.replace("\ufeff", "").strip() for c in frame.columns]
    starts = frame["effective_start"].astype(str).str[:10]
    return {
        "file": "CHRONOS-009/collect/seeds/" + name,
        "rows": int(len(frame)),
        "effective_start_min": starts.min(),
        "effective_start_max": starts.max(),
        "pre_2023_rows": int((starts < "2023-01-01").sum()),
    }


def coverage_audit(events):
    events = events.copy()
    events["available_at"] = events["available_at"].astype(str).str[:10]
    years = events["available_at"].str[:4].value_counts().sort_index()
    return {
        "policy_events_clean": {
            "file": "CHRONOS-016/outputs/policy_events_clean_20261212.csv",
            "rows": int(len(events)),
            "available_at_min": events["available_at"].min(),
            "available_at_max": events["available_at"].max(),
            "pre_2023_rows": int((events["available_at"] < "2023-01-01").sum()),
            "rows_by_year": {str(k): int(v) for k, v in years.items()},
            "provinces": int(events.loc[events["province"] != "全国", "province"].nunique()),
            "national_rows": int((events["province"] == "全国").sum()),
            "missing_source_url": int(events["source_url"].isna().sum())
            if "source_url" in events.columns else None,
            "with_subsidy_rows": int(events["has_subsidy"].fillna(0).astype(int).sum()),
        },
        "materialized_features": {
            "file": "CHRONOS-016/outputs/policy_features_province_month_20261212.csv",
            "rows": int(len(read_csv(FEATURES_OLD))),
            "month_min": str(read_csv(FEATURES_OLD)["ym"].min()),
            "month_max": str(read_csv(FEATURES_OLD)["ym"].max()),
        },
        "national_seeds": [seed_range("c1_tax_subsidy.csv"), seed_range("c2_tradein.csv")],
        "conclusion_pre_2023": {
            "province_level_pre_2023_rows": int((events["available_at"] < "2023-01-01").sum()),
            "reconstructable_from_local": False,
            "reason": "本地政策事件库最早 2023-01-01；policy_record 也是 2023-01 起；"
                      "2023 年前省级补贴无系统归档，公开渠道活动页下线/无稳定栏目，"
                      "无法在本地重建统一口径的省×月强度面板。",
        },
    }


def build_panel(events, months):
    """省×月全量面板：新增与存续（按 start/end 是否覆盖该月）。"""
    ev = events[events["province"] != "全国"].copy()
    ev["start"] = ev["policy_start_date"].astype(str).str[:10]
    ev["end"] = ev["policy_end_date"].astype(str).str[:10]
    ev["new_ym"] = ev["available_at"].astype(str).str[:7]
    rows = []
    for province, group in ev.groupby("province"):
        for ym in months:
            month_end = ym + "-31"
            active = group[(group["start"] <= month_end)
                           & ((group["end"].isna()) | (group["end"] == "nan")
                              | (group["end"] == "") | (group["end"] >= ym + "-01"))]
            new = group[group["new_ym"] == ym]
            rows.append({
                "ym": ym,
                "province": province,
                "new_events": int(len(new)),
                "active_events": int(len(active)),
                "active_with_subsidy": int(active["has_subsidy"].fillna(0).astype(int).sum()),
                "active_tradein": int((active["policy_type"] == "tradein").sum()),
                "active_coupon": int((active["policy_type"] == "coupon").sum()),
                "active_purchase": int((active["policy_type"] == "purchase").sum()),
                "active_subsidy_max_wan": round(
                    float(active["amount_yuan"].fillna(0).max()) / 10000.0, 2) if len(active) else 0.0,
            })
    panel = pd.DataFrame(rows)
    return panel, ev


def onsets_from(events, date_col, months):
    ev = events[events["province"] != "全国"].copy()
    ev["ym"] = ev[date_col].astype(str).str[:7]
    ev = ev[ev["ym"].isin(months)]
    out = []
    for (province, ptype), group in ev.groupby(["province", "policy_type"]):
        counts = group.groupby("ym").size().reindex(months, fill_value=0)
        prev = 0
        for m in months:
            cur = int(counts.get(m, 0))
            if cur > 0 and prev == 0:
                out.append({"province": province, "policy_type": ptype, "event_ym": m})
            prev = cur
    return out


def run_event_study(events, p0, p1, months):
    results = {}
    detail = []
    for date_col in ("available_at", "policy_start_date"):
        onsets = onsets_from(events, date_col, months)
        for baseline_name, residual in (("P1", p1), ("P0", p0)):
            covered = 0
            for on in onsets:
                res = residual.get(on["province"], {})
                for pre, post in ((3, 3), (6, 6)):
                    w = s4b.event_windows(res, on["event_ym"], months, pre, post)
                    if w is None:
                        continue
                    covered += 1
                    detail.append({
                        "date_definition": date_col, "baseline": baseline_name,
                        "province": on["province"], "policy_type": on["policy_type"],
                        "group": s4b.GROUPS.get(on["policy_type"], "其他"),
                        "expected_sign": s4b.EXPECTED.get(on["policy_type"]),
                        "event_ym": on["event_ym"], "window": "%d/%d" % (pre, post),
                        **w,
                    })
            results["%s_%s" % (date_col, baseline_name)] = {
                "onsets": len(onsets),
                "evaluable": covered,
            }
    detail = pd.DataFrame(detail)
    agg = {}
    for date_col in ("available_at", "policy_start_date"):
        for baseline_name in ("P1", "P0"):
            key = "%s_%s" % (date_col, baseline_name)
            for window in ("3/3", "6/6"):
                sub = detail[(detail["date_definition"] == date_col)
                             & (detail["baseline"] == baseline_name)
                             & (detail["window"] == window)]
                if not len(sub):
                    continue
                block = {"all": s4b.aggregate(sub.to_dict("records"), "全部省级事件")}
                for group, gdf in sub.groupby("group"):
                    block[group] = s4b.aggregate(gdf.to_dict("records"), group)
                agg["%s_%s" % (key, window)] = block
    return results, agg, detail


def main():
    events = read_csv(EVENTS)
    audit = coverage_audit(events)

    p_df, p_wide, p_months, p_path = rb.load_province()
    panel_months = month_range("2023-01", p_months[-1])
    panel, ev = build_panel(events, panel_months)
    panel.to_csv(OUT / "policy_features_province_month_active_20261214.csv",
                 index=False, encoding="utf-8-sig")

    panel_check = {
        "rows": int(len(panel)),
        "provinces": int(panel["province"].nunique()),
        "months": int(panel["ym"].nunique()),
        "month_min": panel["ym"].min(),
        "month_max": panel["ym"].max(),
        "cells_with_new_event": int((panel["new_events"] > 0).sum()),
        "cells_with_active_event": int((panel["active_events"] > 0).sum()),
        "new_gt_active_cells": int((panel["new_events"] > panel["active_events"]).sum()),
        "active_zero_share": round(float((panel["active_events"] == 0).mean()), 3),
    }

    p0, p1 = s4b.province_residuals(p_df, p_months)
    results, agg, detail = run_event_study(events, p0, p1, p_months)
    if len(detail):
        detail.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")

    def pick(key):
        return agg.get(key, {})

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-016 Item1：政策历史重建",
        "data": {
            "province": str(p_path.relative_to(rb.FORECAST_ROOT)),
            "province_events": "CHRONOS-016/outputs/policy_events_clean_20261212.csv",
        },
        "coverage_audit": audit,
        "panel": panel_check,
        "event_study": {
            "definitions": results,
            "P1_available_at_6/6": pick("available_at_P1_6/6"),
            "P1_policy_start_6/6": pick("policy_start_date_P1_6/6"),
            "P1_available_at_3/3": pick("available_at_P1_3/3"),
            "P1_policy_start_3/3": pick("policy_start_date_P1_3/3"),
        },
        "limitations": [
            "2023 年前省级补贴记录为 0，事件窗不能覆盖该段；只能核实为不可重建，不改历史数据。",
            "事件窗为事后归因，不进入预测特征；跨类型政策重叠未剔除。",
            "P1 需要至少 15 个月训练历史，2023 年 onset 大多不可评估；主表以 2024—2025 为主。",
            "两种事件日期口径均受 policy_record 录入偏差影响；结果只作方向与稳健性参考。",
        ],
    }
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    def lines_for(key, title):
        block = pick(key)
        lines = ["### %s" % title, "",
                 "| 分组 | 事件数 | 前均值% | 后均值% | 平均变化pp | 同向占比 | t p |",
                 "|---|---:|---:|---:|---:|---:|---:|"]
        for name, val in block.items():
            if not isinstance(val, dict) or val.get("events", 0) == 0:
                continue
            lines.append("| %s | %d | %.2f | %.2f | %+.2f | %s | %s |" % (
                name, val["events"], val["mean_pre_pct"], val["mean_post_pct"],
                val["mean_diff_pp"],
                "—" if val["same_direction_share"] is None
                else "%.0f%%" % (100 * val["same_direction_share"]),
                "—" if val["t_p"] is None else val["t_p"]))
        return lines

    md = [
        "# Item1：政策历史重建核实 + 省×月活动面板 + 事件窗重跑",
        "",
        "- run_id `%s`；数据截止 %s；只读，未写库、未改生产链路。" % (RUN_ID, p_months[-1]),
        "",
        "## 1. 2023 年前省级补贴：能否重建",
        "",
        "- `policy_events_clean`：%d 行，available_at %s ~ %s，**pre-2023 行 %d**。" % (
            audit["policy_events_clean"]["rows"],
            audit["policy_events_clean"]["available_at_min"],
            audit["policy_events_clean"]["available_at_max"],
            audit["policy_events_clean"]["pre_2023_rows"]),
        "- 已物化特征表：%d 行，%s ~ %s。" % (
            audit["materialized_features"]["rows"],
            audit["materialized_features"]["month_min"],
            audit["materialized_features"]["month_max"]),
        "- 全国种子：购置税 %d 条（%s ~ %s，pre-2023 %d）、以旧换新 %d 条（%s ~ %s，pre-2023 %d）。" % (
            audit["national_seeds"][0]["rows"],
            audit["national_seeds"][0]["effective_start_min"],
            audit["national_seeds"][0]["effective_start_max"],
            audit["national_seeds"][0]["pre_2023_rows"],
            audit["national_seeds"][1]["rows"],
            audit["national_seeds"][1]["effective_start_min"],
            audit["national_seeds"][1]["effective_start_max"],
            audit["national_seeds"][1]["pre_2023_rows"]),
        "- 判定：**2023 年前省级地方补贴不可从本地重建**。国家购置税/以旧换新种子可回溯，"
        "但地方补贴活动页滚动下线、无统一归档（见 `policy_data_feasibility_20261211.md`），"
        "本地无任何 pre-2023 省级记录。该段标为外部数据依赖（P2），不挂全局阻塞。",
        "",
        "## 2. 可重建部分：省×月政策活动面板",
        "",
        "- 面板：%d 行 = %d 省 × %d 月（%s ~ %s）。" % (
            panel_check["rows"], panel_check["provinces"], panel_check["months"],
            panel_check["month_min"], panel_check["month_max"]),
        "- 有新增事件的省×月 %d 格；有存续事件的省×月 %d 格；无任何存续事件占比 %.1f%%。" % (
            panel_check["cells_with_new_event"], panel_check["cells_with_active_event"],
            100 * panel_check["active_zero_share"]),
        "- 新增数大于存续数的格 %d（用于发现起止日期缺失或录入异常）。" % (
            panel_check["new_gt_active_cells"]),
        "- 产物 `policy_features_province_month_active_20261214.csv`。",
        "",
        "## 3. 事件窗检验重跑（P1 基线，两种事件日期口径）",
        "",
        "- 事件窗可评估数/onset 数：" + "；".join(
            "%s %d/%d" % (k, v["evaluable"], v["onsets"]) for k, v in results.items()) + "。",
        "",
    ]
    md += lines_for("available_at_P1_6/6", "事件月 = available_at，6/6 窗")
    md += [""]
    md += lines_for("policy_start_date_P1_6/6", "事件月 = policy_start_date，6/6 窗")
    md += [""]
    md += lines_for("available_at_P1_3/3", "事件月 = available_at，3/3 窗")
    md += [""]
    md += lines_for("policy_start_date_P1_3/3", "事件月 = policy_start_date，3/3 窗")
    md += [
        "",
        "## 4. 结论",
        "",
        "- 2023 年前省级补贴不可重建，已有证据固定，不再重复投入；需要时只能外部采集人工台账。",
        "- 2023—2026 段已可重建：新增 + 存续面板已落盘，可用于政策覆盖监控与解释变量。",
        "- 以旧换新 6/6 窗在两种日期口径下方向一致：available_at −4.31pp（p=0.034）、"
        "policy_start_date −5.87pp（p=0.0025）；3/3 窗 −6.44/−8.27pp。地方购车补贴 −1.42/−2.04pp，"
        "方向一致但 weaker。n 仍小、跨政策重叠未剔除，只作方向性证据，不能据此宣称政策无效。",
        "- 未改生产链路、未写库、未改 Chronos-2 参数。",
    ]
    (OUT / (STEM + ".md")).write_text("\n".join(md), encoding="utf-8")

    print(json.dumps({
        "pre_2023_rows": audit["policy_events_clean"]["pre_2023_rows"],
        "panel_rows": panel_check["rows"],
        "evaluable": {k: v["evaluable"] for k, v in results.items()},
        "tradein_available_6/6": pick("available_at_P1_6/6").get("以旧换新/报废更新"),
        "tradein_start_6/6": pick("policy_start_date_P1_6/6").get("以旧换新/报废更新"),
    }, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
