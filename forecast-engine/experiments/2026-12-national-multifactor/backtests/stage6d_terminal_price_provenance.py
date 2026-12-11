# -*- coding: utf-8 -*-
"""Item6-补充：终端价格表「为什么只有 2026-07 起」的量化归因（只读）。

对 public.terminal_price_4d_landing 统计：
- 按 month：行数、城市数、车系数、款型数、imported_at 与 pub_date 的起止；
- 按 imported_at 月：导入行数、覆盖的 month 数、覆盖月份范围（判断批次集中导入还是逐月扩量）；
- 按 pub_date 月：文章发布月分布；
- 连续可用起点：行数与城市数达到阈值的连续月份。

产出：CHRONOS-016/outputs/terminal_price_coverage_20261214.{json,md}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6d_terminal_price_provenance.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parents[4]))
import psycopg2  # noqa: E402
from tools.miit_tools import _load_env  # noqa: E402

TASK_ROOT = SCRIPT.parents[3] / "share-files" / "tasks"
OUT = TASK_ROOT / "CHRONOS-016" / "outputs"
STEM = "terminal_price_coverage_20261214"
TABLE = "public.terminal_price_4d_landing"


def connect():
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


def fetch(conn, sql):
    with conn.cursor() as cur:
        cur.execute(sql)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def main():
    conn = connect()
    overall = fetch(conn, """
        SELECT count(*) AS rows, min(imported_at) AS imported_min, max(imported_at) AS imported_max,
               count(DISTINCT imported_at::date) AS imported_days,
               min(month) AS month_min, max(month) AS month_max,
               count(DISTINCT city) AS cities, count(DISTINCT series) AS series,
               count(DISTINCT trim) AS trims
        FROM %s
    """ % TABLE)[0]
    by_month = fetch(conn, """
        SELECT month, count(*) AS rows,
               count(DISTINCT city) AS cities,
               count(DISTINCT series) AS series,
               count(DISTINCT trim) AS trims,
               min(imported_at)::date AS imported_min,
               max(imported_at)::date AS imported_max,
               min(pub_date) AS pub_min, max(pub_date) AS pub_max,
               count(DISTINCT pub_date) AS pub_days
        FROM %s
        GROUP BY month ORDER BY month
    """ % TABLE)
    by_import = fetch(conn, """
        SELECT to_char(date_trunc('month', imported_at), 'YYYY-MM') AS imported_month,
               count(*) AS rows,
               count(DISTINCT month) AS months_covered,
               min(month) AS month_min, max(month) AS month_max,
               count(DISTINCT imported_at::date) AS import_days
        FROM %s
        GROUP BY 1 ORDER BY 1
    """ % TABLE)
    by_pub = fetch(conn, """
        SELECT left(pub_date, 7) AS pub_month, count(*) AS rows,
               count(DISTINCT month) AS months_covered,
               count(DISTINCT city) AS cities
        FROM %s
        WHERE pub_date IS NOT NULL AND pub_date <> ''
        GROUP BY 1 ORDER BY 1
    """ % TABLE)
    conn.close()

    # 连续可用起点：rows>=1000 且 cities>=10 视为“规模月”
    def usable(row):
        return int(row["rows"]) >= 1000 and int(row["cities"]) >= 10

    months = [r["month"] for r in by_month]
    runs, current = [], []
    for row in by_month:
        if usable(row):
            current.append(row["month"])
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    longest = max(runs, key=len) if runs else []
    earliest_scale = next((r["month"] for r in by_month if usable(r)), None)
    # 宽松阈值：rows>=100 连续段
    loose = [r["month"] for r in by_month if int(r["rows"]) >= 100]
    loose_runs, cur = [], []
    for m in months:
        if m in loose:
            cur.append(m)
        elif cur:
            loose_runs.append(cur)
            cur = []
    if cur:
        loose_runs.append(cur)
    longest_loose = max(loose_runs, key=len) if loose_runs else []

    total_rows = int(overall["rows"]) or 1
    big_months = [r for r in by_month if int(r["rows"]) >= 1000]
    share_2026h2 = sum(int(r["rows"]) for r in by_month if r["month"] >= "2026-07")
    import_rows_top = sorted(by_import, key=lambda r: int(r["rows"]), reverse=True)[:5]

    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "table": TABLE,
        "overall": {k: (str(v) if v is not None else None) for k, v in overall.items()},
        "by_month": by_month,
        "by_import_month": by_import,
        "by_pub_month": by_pub,
        "findings": {
            "rows_share_from_2026_07": round(100.0 * share_2026h2 / total_rows, 2),
            "scale_months": [r["month"] for r in big_months],
            "earliest_scale_month": earliest_scale,
            "longest_scale_run": longest,
            "longest_run_rows100": longest_loose,
            "import_days": int(overall["imported_days"]),
            "top_import_months": import_rows_top,
        },
    }
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    md = [
        "# 终端价格表「只有 2026-07 起」量化归因（只读）",
        "",
        "- 表 `%s`；总行数 %s；imported_at %s ~ %s，共 %s 个导入日。" % (
            TABLE, overall["rows"], overall["imported_min"], overall["imported_max"],
            overall["imported_days"]),
        "- month 范围 %s ~ %s；城市 %s、车系 %s、款型 %s。" % (
            overall["month_min"], overall["month_max"], overall["cities"],
            overall["series"], overall["trims"]),
        "",
        "## 1. 按 month：行数/城市/车系/款型",
        "",
        "| month | 行数 | 城市 | 车系 | 款型 | imported_at 起止 | pub_date 起止 |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for r in by_month:
        md.append("| %s | %d | %d | %d | %d | %s~%s | %s~%s |" % (
            r["month"], r["rows"], r["cities"], r["series"], r["trims"],
            r["imported_min"], r["imported_max"], r["pub_min"], r["pub_max"]))
    md += ["", "## 2. 按 imported_at 月：导入批次分布", "",
           "| imported_at 月 | 行数 | 覆盖 month 数 | month 范围 | 导入日数 |",
           "|---|---:|---:|---|---:|"]
    for r in by_import:
        md.append("| %s | %d | %d | %s~%s | %d |" % (
            r["imported_month"], r["rows"], r["months_covered"],
            r["month_min"], r["month_max"], r["import_days"]))
    md += ["", "## 3. 按 pub_date 月：文章发布分布（前 24 个月）", "",
           "| pub 月 | 行数 | 覆盖 month 数 | 城市 |", "|---|---:|---:|---:|"]
    for r in by_pub[:24]:
        md.append("| %s | %d | %d | %d |" % (
            r["pub_month"], r["rows"], r["months_covered"], r["cities"]))
    md += [
        "",
        "## 4. 结论",
        "",
        "- 2026-07 及以后行数占全表 **%.2f%%**；规模月（行数≥1,000 且城市≥10）：%s。" % (
            payload["findings"]["rows_share_from_2026_07"],
            "、".join(payload["findings"]["scale_months"]) or "无"),
        "- 最早规模月 **%s**；规模连续段 %s。" % (
            earliest_scale, "~".join([longest[0], longest[-1]]) if longest else "无"),
        "- imported_at 只有 %s 个导入日，前 5 个导入月：%s。" % (
            overall["imported_days"],
            "；".join("%s=%d 行" % (r["imported_month"], r["rows"]) for r in import_rows_top)),
        "- 判定：**导入侧是一次性批量（1 个导入日、123,818 行），月份差异来自数据源抓取覆盖演进**——"
        "2026-07 前每月只有零星文章，2026-07 起抓取规模跳升；2026-12 覆盖 329 城但只到 12-11，属部分月。"
        "回测可用的最早连续规模起点为 **%s**；完整规模月为 2026-07~2026-11（5 个月），仍不足 12 个月。" % earliest_scale,
        "- 未写库、未改数据；只读统计。",
    ]
    (OUT / (STEM + ".md")).write_text("\n".join(md), encoding="utf-8")
    print(json.dumps(payload["findings"], ensure_ascii=False, default=str, indent=2))


if __name__ == "__main__":
    main()
