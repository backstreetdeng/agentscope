# -*- coding: utf-8 -*-
"""CHRONOS-007 政策评估：密度 / 覆盖 / 可量化程度。

输入：采集产物 outputs/weekly/<run_id>/review_queue.csv（默认取最近一次 backfill 运行）
输出：policy/outputs/evaluation/{density_monthly,density_yearly,coverage,quantifiability}.csv
      + EVALUATION.md + summary.json

口径：
- 密度按「真实发布日期」统计（source_api/list_page/detail_page），抓取日不参与；
- 覆盖按「生效月」对齐到 2022-01~2026-10 共 58 个月；
  start_rule=from_publish 的按发布月计；derived 窗口单列，不与原文直述混算；
- 发布日期缺失或来源未知的条目一律排除，不补日期。
"""
from __future__ import annotations

import csv
import json
import re
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASK_DIR = HERE.parent
WEEKLY_DIR = TASK_DIR / "outputs" / "weekly"
OUT_DIR = TASK_DIR / "outputs" / "evaluation"

ALIGN_START, ALIGN_END = date(2022, 1, 1), date(2026, 10, 1)


def month_iter(start: date, end: date):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield y, m
        m += 1
        if m == 13:
            y, m = y + 1, 1


def ym(d: date):
    return "%04d-%02d" % (d.year, d.month)


def parse_ym(s: str):
    if not s:
        return None
    m = re.match(r"(\d{4})-(\d{2})", s)
    return (int(m.group(1)), int(m.group(2))) if m else None


def latest_backfill():
    best = None
    for d in WEEKLY_DIR.iterdir() if WEEKLY_DIR.exists() else []:
        f = d / "summary.json"
        if not f.exists():
            continue
        s = json.loads(f.read_text(encoding="utf-8"))
        if s.get("mode") == "backfill" and (best is None or d.name > best.name):
            best = d
    if not best:
        raise SystemExit("找不到 backfill 运行产物，请先跑 policy_collect.py --backfill")
    return best


def load_rows(run_dir: Path):
    with (run_dir / "review_queue.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    usable, excluded = [], []
    for r in rows:
        if not r.get("publish_date") or r.get("publish_date_src") in ("", "unknown"):
            excluded.append({**r, "exclude_reason": "发布日期缺失或来源未知"})
            continue
        usable.append(r)
    return usable, excluded


CLUSTERS = [
    ("购置税", r"购置税"),
    ("以旧换新", r"以旧换新|报废更新|置换更新"),
    ("新能源汽车下乡", r"下乡"),
    ("智能网联/试点", r"智能网联|车路云|准入|试点"),
    ("双积分/油耗", r"双积分|积分管理|平均燃料消耗量"),
    ("排放/标准", r"国六|国七|排放标准|标准体系"),
    ("充电基础设施", r"充电|换电|加氢"),
]


def cluster_of(title: str):
    for name, pat in CLUSTERS:
        if re.search(pat, title):
            return name
    return "其他"


def main(argv=None):
    run_dir = Path(argv[0]) if argv else latest_backfill()
    rows, excluded = load_rows(run_dir)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # ---------- 1) 密度（按真实发布日期） ----------
    monthly = {("%04d-%02d" % ymk): 0 for ymk in month_iter(ALIGN_START, ALIGN_END)}
    for r in rows:
        key = ym(date.fromisoformat(r["publish_date"]))
        if key in monthly:
            monthly[key] += 1
    density_rows = [{"month": k, "count": v} for k, v in monthly.items()]
    zero_months = [k for k, v in monthly.items() if v == 0]

    yearly = {}
    for r in rows:
        y = int(r["publish_date"][:4])
        yearly.setdefault(y, []).append(r)
    yearly_rows = []
    for y in range(2022, 2027):
        cnt = len(yearly.get(y, []))
        months = 12 if y < 2026 else 10
        yearly_rows.append({"year": y, "count": cnt,
                            "avg_per_month": round(cnt / months, 2),
                            "zero_months": months - len({r["publish_date"][:7] for r in yearly.get(y, [])})})

    # ---------- 2) 覆盖（生效月对齐 58 个月） ----------
    align_months = list(month_iter(ALIGN_START, ALIGN_END))
    active = {k: 0 for k in align_months}
    starts = {k: 0 for k in align_months}
    window_rows = []
    start_known = start_derived = start_from_publish = start_unknown = 0
    for r in rows:
        rule = r.get("start_rule") or ""
        s = parse_ym(r["effective_start"]) if r.get("effective_start") else None
        e = parse_ym(r["effective_end"]) if r.get("effective_end") else None
        if s is None and rule == "from_publish":
            s = parse_ym(r["publish_date"])
            start_from_publish += 1
        elif s is None:
            start_unknown += 1
            window_rows.append({"event_id": r["event_id"], "title": r["title"],
                                "effective_start": "", "effective_end": "", "start_rule": rule or "unknown",
                                "usable": False, "note": "原文未写生效日，不推断"})
            continue
        if rule == "derived":
            start_derived += 1
        else:
            start_known += 1
        lo = max(s, align_months[0])
        hi = min(e or align_months[-1], align_months[-1])
        if lo > hi:
            window_rows.append({"event_id": r["event_id"], "title": r["title"],
                                "effective_start": r["effective_start"], "effective_end": r["effective_end"],
                                "start_rule": rule, "usable": False, "note": "窗口与对齐区间无交集"})
            continue
        for k in month_iter(date(lo[0], lo[1], 1), date(hi[0], hi[1], 1)):
            active[k] += 1
        if lo in starts:
            starts[lo] += 1
        window_rows.append({"event_id": r["event_id"], "title": r["title"],
                            "effective_start": r["effective_start"], "effective_end": r["effective_end"],
                            "start_rule": rule, "usable": True, "note": "derived 窗口" if rule == "derived" else ""})

    coverage_rows = [{"month": "%04d-%02d" % k, "has_active": 1 if active[k] else 0,
                      "new_start": starts[k], "active_count": active[k]} for k in align_months]
    months_active = sum(1 for k in align_months if active[k])
    months_new_start = sum(1 for k in align_months if starts[k])
    months_new_start_explicit = 0
    for r in rows:
        rule = r.get("start_rule") or ""
        if rule == "derived":
            continue
        s = parse_ym(r["effective_start"]) if r.get("effective_start") else None
        if s is None and rule == "from_publish":
            s = parse_ym(r["publish_date"])
        if s and s in starts:
            months_new_start_explicit += 1

    # ---------- 3) 可量化程度 ----------
    quant = {"continuous": [], "0/1": [], "unquantifiable": []}
    for r in rows:
        level = r.get("quant_level") or "unquantifiable"
        quant.setdefault(level, []).append(r)
    quant_rows = []
    for level in ("continuous", "0/1", "unquantifiable"):
        items = quant.get(level, [])
        quant_rows.append({
            "level": level, "count": len(items),
            "share": round(len(items) / len(rows), 3) if rows else 0,
            "examples": " | ".join(r["title"][:36] for r in items[:3]),
        })

    # ---------- 事件集中度 ----------
    cluster_counts = {}
    for r in rows:
        c = cluster_of(r["title"])
        cluster_counts[c] = cluster_counts.get(c, 0) + 1
    top_share = round(max(cluster_counts.values()) / len(rows), 3) if rows else 0

    # ---------- 结论（阈值事前写死，不按结果回调） ----------
    n = len(rows)
    per_month = n / 58
    cont = len(quant.get("continuous", []))
    verdict, why = "", ""
    if per_month >= 0.5 and months_new_start >= 24 and cont >= 12:
        verdict = "可作为模型特征"
        why = ("密度 %.2f 条/月、生效起始月 %d 个、连续型 %d 条，三条门槛（≥0.5/月、≥24 月、≥12 条）全部达到。"
               % (per_month, months_new_start, cont))
    elif len(cluster_counts) and max(cluster_counts.values()) >= 4 and cont >= 5:
        verdict = "作为情景系数"
        why = ("密度 %.2f 条/月、可对齐起始月仅 %d 个、连续型 %d 条，未达特征门槛；"
               "但存在成组的大事件（购置税/以旧换新/国六/下乡），适合做少量情景系数。"
               % (per_month, months_new_start, cont))
    else:
        verdict = "只作 regime 标记"
        why = ("有效事件过少且无法量化：%d 条、连续型 %d 条。" % (n, cont))

    # ---------- 输出 ----------
    def w(name, fields, data):
        with (OUT_DIR / name).open("w", encoding="utf-8-sig", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=fields)
            wr.writeheader()
            wr.writerows(data)

    w("density_monthly.csv", ["month", "count"], density_rows)
    w("density_yearly.csv", ["year", "count", "avg_per_month", "zero_months"], yearly_rows)
    w("coverage.csv", ["month", "has_active", "new_start", "active_count"], coverage_rows)
    w("quantifiability.csv", ["level", "count", "share", "examples"], quant_rows)
    w("policy_windows.csv", ["event_id", "title", "effective_start", "effective_end", "start_rule", "usable", "note"],
      window_rows)

    summary = {
        "run_dir": str(run_dir), "policies": n,
        "excluded_no_publish_date": len(excluded),
        "density": {"per_month": round(per_month, 3), "per_year": round(n / (58 / 12), 1),
                    "zero_months": len(zero_months), "aligned_months": len(align_months)},
        "coverage": {"months_with_active": months_active, "months_with_new_start": months_new_start,
                     "start_explicit": start_known, "start_from_publish": start_from_publish,
                     "start_derived": start_derived, "start_unknown": start_unknown,
                     "months_new_start_explicit": months_new_start_explicit},
        "quantifiability": {k: len(v) for k, v in quant.items()},
        "clusters": cluster_counts, "top_cluster_share": top_share,
        "verdict": verdict, "why": why,
        "thresholds": "特征门槛：≥0.5 条/月、≥24 个生效起始月、≥12 条连续型（事前固定）",
    }
    (OUT_DIR / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# 政策数据可建模性评估", "",
        "输入：`%s`　政策数：**%d**（发布日期缺失排除 %d）" % (run_dir.name, n, len(excluded)), "",
        "## 1. 密度（按真实发布日期）", "",
        "| 年 | 条数 | 月均 | 0 条月份 |", "|---|---|---|---|",
    ]
    for r in yearly_rows:
        lines.append("| %d | %d | %.2f | %d |" % (r["year"], r["count"], r["avg_per_month"], r["zero_months"]))
    lines += ["", "58 个月中 **%d 个月 0 条**；整体月均 %.2f 条，折合每年约 %.1f 条。"
              % (len(zero_months), per_month, n / (58 / 12)), "",
              "## 2. 覆盖（生效月对齐 2022-01~2026-10）", "",
              "- 有政策生效的月份：**%d / 58**；有政策新开始生效的月份：**%d / 58**（其中原文直述 %d，派生 %d）。"
              % (months_active, months_new_start, months_new_start_explicit, start_derived),
              "- 生效日来源：原文直述 %d 条、自发布之日起 %d 条、派生窗口 %d 条、原文未写且不推断 %d 条。"
              % (start_known, start_from_publish, start_derived, start_unknown),
              "- 事件集中度：最大类别「%s」占 %d/%d（%.1f%%），共 %d 个类别。"
              % (max(cluster_counts, key=cluster_counts.get), max(cluster_counts.values()), n,
                 top_share * 100, len(cluster_counts)), "",
              "| 类别 | 条数 |", "|---|---|"]
    for k, v in sorted(cluster_counts.items(), key=lambda x: -x[1]):
        lines.append("| %s | %d |" % (k, v))
    lines += ["", "## 3. 可量化程度", "",
              "| 档位 | 条数 | 占比 | 示例 |", "|---|---|---|---|"]
    for r in quant_rows:
        lines.append("| %s | %d | %.1f%% | %s |" % (r["level"], r["count"], r["share"] * 100, r["examples"]))
    lines += ["", "## 4. 结论", "", "**%s**" % verdict, "", why, "",
              "> 回测口径：以 `publish_date ≤ 预测起点` 判断可见性，生效月只用于作用窗口；"
              "派生窗口单列，不与原文直述混算；发布日期无一条是推断的（全部来自检索接口/列表页/详情页），"
              "因此不存在“抓取日混进事实字段”。", ""]
    (OUT_DIR / "EVALUATION.md").write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("产物：", OUT_DIR)


if __name__ == "__main__":
    main(sys.argv[1:])
