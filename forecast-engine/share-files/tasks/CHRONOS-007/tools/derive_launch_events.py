# -*- coding: utf-8 -*-
"""CHRONOS-007 第一步：派生「新车上市事件表」并验证其对全国销量异常波动的解释力。

数据源：share-files/月度报告用上险数据国产+进口2012-2026.5-发送版(1).xlsx（数据源 sheet）。

口径说明：七字段分省表（月度销量-省份.xlsx）的 `车型系别` 只有 9 个车系国别类别
（自主/日系/德系…），不是车型，无法按车型取首次出现月；且该大表无省份维度。
因此上市月按车型级 `车型` 字段派生，`覆盖省份数` 置空并标注原因。

产物：
  outputs/launch_events.csv             每条：车型、上市月、覆盖省份数、上市首月/次月销量、动力类型
  outputs/launch_events_validation.json 月度上市强度与全国销量异常波动的对照指标
"""
from __future__ import annotations

import csv
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path

import openpyxl

TASK_DIR = Path(__file__).resolve().parents[1]
OUT_DIR = TASK_DIR / "outputs"
SOURCE = TASK_DIR.parents[1] / "月度报告用上险数据国产+进口2012-2026.5-发送版(1).xlsx"
LEFT_CENSORED = "2012-01"


def ym(year, month):
    return f"{int(year):04d}-{int(month):02d}"


def next_ym(value):
    year, month = (int(part) for part in value.split("-"))
    return f"{year + 1:04d}-01" if month == 12 else f"{year:04d}-{month + 1:02d}"


def load():
    """单次遍历：按 (品牌, 车型) 汇总月度销量与动力类型，同时累计全国月度总量。"""
    wb = openpyxl.load_workbook(SOURCE, read_only=True, data_only=True)
    ws = wb["数据源"]
    rows = ws.iter_rows(values_only=True)
    header = list(next(rows))
    index = {name: position for position, name in enumerate(header) if name}
    missing = [name for name in ("年", "月", "车型", "品牌", "新能源类型", "数量")
               if name not in index]
    if missing:
        raise SystemExit(f"源表缺少字段：{missing}")

    series = defaultdict(lambda: defaultdict(float))
    types = defaultdict(set)
    monthly_total = defaultdict(float)
    for row in rows:
        model = row[index["车型"]]
        if not model:
            continue
        month = ym(row[index["年"]], row[index["月"]])
        key = (str(row[index["品牌"]] or ""), str(model))
        series[key][month] += float(row[index["数量"]] or 0)
        types[key].add(str(row[index["新能源类型"]] or ""))
        monthly_total[month] += float(row[index["数量"]] or 0)
    wb.close()
    return series, types, monthly_total


def build_events(series, types):
    events = []
    launch_sales = defaultdict(float)
    for (brand, model), months in series.items():
        first = min(months)
        events.append(dict(
            brand=brand,
            model=model,
            launch_month=first,
            province_coverage="",
            province_coverage_note="源表无省份维度；七字段分省表无车型标识，无法计算",
            launch_month_sales=round(months[first], 0),
            next_month_sales=round(months.get(next_ym(first), 0.0), 0),
            powertrain="/".join(sorted(t for t in types[(brand, model)] if t)),
            left_censored=first == LEFT_CENSORED,
        ))
        if first != LEFT_CENSORED:
            launch_sales[first] += months[first]
    return events, launch_sales


def seasonal_anomaly(monthly_total):
    months = sorted(monthly_total)
    mom = {}
    for previous, current in zip(months, months[1:]):
        if monthly_total[previous]:
            mom[current] = monthly_total[current] / monthly_total[previous] - 1.0
    same_month = defaultdict(list)
    for month, value in mom.items():
        same_month[int(month.split("-")[1])].append(value)
    median = {key: statistics.median(values) for key, values in same_month.items()}
    residual = {month: value - median[int(month.split("-")[1])] for month, value in mom.items()}
    return mom, residual


def correlation(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = sum((x - mx) ** 2 for x in xs) ** 0.5
    sy = sum((y - my) ** 2 for y in ys) ** 0.5
    if not sx or not sy:
        return None
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy), 4)


def percentile(values, ratio):
    ordered = sorted(values)
    position = (len(ordered) - 1) * ratio
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def shifted(value, months_back):
    year, month = (int(part) for part in value.split("-"))
    month -= months_back
    while month <= 0:
        month += 12
        year -= 1
    return f"{year:04d}-{month:02d}"


def yoy_robustness(frame, monthly_total):
    """稳健性：改用同比增速相对同月份历史中位数的偏离作为异常口径。"""
    months = [row["month"] for row in frame]
    yoy = {}
    for month in months:
        base = shifted(month, 12)
        if monthly_total.get(base):
            yoy[month] = monthly_total[month] / monthly_total[base] - 1.0
    same_month = defaultdict(list)
    for month, value in yoy.items():
        same_month[int(month.split("-")[1])].append(value)
    median = {key: statistics.median(values) for key, values in same_month.items()}
    residual = {month: value - median[int(month.split("-")[1])] for month, value in yoy.items()}
    rows = [row for row in frame if row["month"] in residual]
    if len(rows) < 6:
        return None
    threshold = percentile([abs(residual[row["month"]]) for row in rows], 0.9)
    top = [row for row in rows if abs(residual[row["month"]]) >= threshold]
    median_share = statistics.median([row["launch_share_pct"] for row in rows])
    return dict(
        definition="同比增速减去同月份历史中位数",
        sample_months=len(rows),
        corr_launch_share_vs_anomaly=correlation(
            [row["launch_share_pct"] for row in rows],
            [residual[row["month"]] * 100 for row in rows]),
        corr_fresh6_share_vs_anomaly=correlation(
            [row["fresh6_share_pct"] for row in rows],
            [residual[row["month"]] * 100 for row in rows]),
        anomaly_months=len(top),
        anomaly_up_months=sum(1 for row in top if residual[row["month"]] > 0),
        top_months_with_above_median_launch=sum(
            1 for row in top if row["launch_share_pct"] > median_share),
    )


def validate(events, series, launch_sales, monthly_total):
    months = sorted(month for month in monthly_total if month > LEFT_CENSORED)
    mom, residual = seasonal_anomaly(monthly_total)
    launches = Counter(row["launch_month"] for row in events if not row["left_censored"])
    launched = defaultdict(list)
    for row in events:
        if not row["left_censored"]:
            launched[row["launch_month"]].append((row["brand"], row["model"]))

    frame = []
    for month in months:
        if month not in residual:
            continue
        fresh6 = sum(series[key][month] for back in range(6) for key in launched.get(shifted(month, back), [])
                     if month in series[key])
        pipeline3 = sum(launches.get(shifted(month, back), 0) for back in range(3))
        frame.append(dict(
            month=month,
            national=round(monthly_total[month], 0),
            mom_pct=round(mom[month] * 100, 2),
            anomaly_pct=round(residual[month] * 100, 2),
            launch_count=launches.get(month, 0),
            launch_sales=round(launch_sales.get(month, 0.0), 0),
            launch_share_pct=round(launch_sales.get(month, 0.0) / monthly_total[month] * 100, 3)
            if monthly_total[month] else 0.0,
            fresh6_share_pct=round(fresh6 / monthly_total[month] * 100, 3)
            if monthly_total[month] else 0.0,
            launch_pipeline_3m=pipeline3,
        ))

    threshold = percentile([abs(row["anomaly_pct"]) for row in frame], 0.9)
    top_anomaly = [row for row in frame if abs(row["anomaly_pct"]) >= threshold]
    up = [row for row in top_anomaly if row["anomaly_pct"] > 0]
    down = [row for row in top_anomaly if row["anomaly_pct"] < 0]

    shares = [row["launch_share_pct"] for row in frame]
    share_median = statistics.median(shares)
    high_launch = [row for row in frame if row["launch_share_pct"] >= percentile(shares, 0.75)]

    def mean(values):
        return round(sum(values) / len(values), 3) if values else None

    return dict(
        source=SOURCE.name,
        sample_months=len(frame),
        window=[frame[0]["month"], frame[-1]["month"]],
        definition=dict(
            anomaly="环比增速减去同月份历史中位数（季节调整后环比，百分点）",
            anomaly_top_decile_pct=round(threshold, 3),
            launch_share="当月首次上市车型的上市首月销量 / 全国当月销量",
            left_censored_rule=f"首次出现为 {LEFT_CENSORED} 的车型视为存续车型，不计入上市事件",
        ),
        metrics=dict(
            corr_launch_share_vs_anomaly=correlation(
                [row["launch_share_pct"] for row in frame], [row["anomaly_pct"] for row in frame]),
            corr_launch_count_vs_anomaly=correlation(
                [row["launch_count"] for row in frame], [row["anomaly_pct"] for row in frame]),
            corr_fresh6_share_vs_anomaly=correlation(
                [row["fresh6_share_pct"] for row in frame], [row["anomaly_pct"] for row in frame]),
            corr_launch_pipeline_3m_vs_anomaly=correlation(
                [row["launch_pipeline_3m"] for row in frame], [row["anomaly_pct"] for row in frame]),
            anomaly_months=len(top_anomaly),
            anomaly_up_months=len(up),
            anomaly_down_months=len(down),
            up_months_above_median_launch=sum(
                1 for row in up if row["launch_share_pct"] > share_median),
            down_months_above_median_launch=sum(
                1 for row in down if row["launch_share_pct"] > share_median),
            high_launch_months=len(high_launch),
            high_launch_mean_anomaly_pct=mean([row["anomaly_pct"] for row in high_launch]),
            other_mean_anomaly_pct=mean(
                [row["anomaly_pct"] for row in frame if row not in high_launch]),
            overall_mean_launch_share_pct=mean(shares),
        ),
        top_anomaly_months=[dict(
            month=row["month"], anomaly_pct=row["anomaly_pct"],
            launch_count=row["launch_count"], launch_share_pct=row["launch_share_pct"])
            for row in top_anomaly],
        top_launch_months=[dict(
            month=row["month"], launch_count=row["launch_count"],
            launch_share_pct=row["launch_share_pct"], anomaly_pct=row["anomaly_pct"])
            for row in sorted(frame, key=lambda row: row["launch_share_pct"], reverse=True)[:12]],
        robustness_yoy=yoy_robustness(frame, monthly_total),
        monthly=frame,
    )


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    series, types, monthly_total = load()
    events, launch_sales = build_events(series, types)

    events.sort(key=lambda row: (row["launch_month"], row["brand"], row["model"]))
    columns = ["brand", "model", "launch_month", "province_coverage", "province_coverage_note",
               "launch_month_sales", "next_month_sales", "powertrain", "left_censored"]
    with (OUT_DIR / "launch_events.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(events)

    report = validate(events, series, launch_sales, monthly_total)
    report["event_rows"] = len(events)
    report["genuine_launch_rows"] = sum(1 for row in events if not row["left_censored"])
    (OUT_DIR / "launch_events_validation.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: report[key] for key in
                      ("event_rows", "genuine_launch_rows", "window", "metrics")},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
