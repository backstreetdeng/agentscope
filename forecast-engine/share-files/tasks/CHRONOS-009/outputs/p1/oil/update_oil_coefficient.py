# -*- coding: utf-8 -*-
"""T012 入库：用本次标定结果替换 oil_price_ndrc 的 not_calibrated 占位行。

单一真值源：同一个 exo_event_coefficient 表、同一个 version（p1-2026-11-23）、
同一个 overlap_group（grp_oil_continuous）/ policy_tier（market），不新建表、不新建 version。
幂等：先删本 event + 本 version 的全部行，再插入 6 行（3 方法 × 份额/销量）。
不生成 multiplier：usable=no，且连续变量需要价格路径，本轮不接情景。

用法：python update_oil_coefficient.py
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

TASK = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(TASK / "collect"))
from load_exo import connect  # noqa: E402

HERE = Path(__file__).resolve().parent
CSV = HERE / "oil_coefficients.csv"
VERSION = "p1-2026-11-23"
EVENT = "oil_price_ndrc"
GROUP = "grp_oil_continuous"
TIER = "market"

WINDOW = {
    "event_study_window_share": "2013-04..2025-11 单次净调价±3 月窗口",
    "event_study_window_level": "2013-04..2025-11 单次净调价±3 月窗口",
    "iv_brent_lag_share": "2013-04..2025-11 月度，布伦特 t/t-1 机械滞后",
    "iv_brent_lag_level": "2013-04..2025-11 月度，布伦特 t/t-1 机械滞后",
    "level_ma12_lag06_share": "2014-03..2025-11，12 月移动均值 + 0-6 月滞后",
    "level_ma12_lag06_level": "2014-03..2025-11，12 月移动均值 + 0-6 月滞后",
}
CONTROL = ("月份 FE + 年份 FE + 春节 + 2015 购置税 + 2020 疫情；"
           "稳健性样本延至 2026-02 并加 2025-12 政策哑变量")
NOTE_OVERLAP = ("人群=燃油车购车者；区间=连续（2013-04 起）；口径=燃油分量（ice）。"
                "非政策工具，按 market 层级参与组内互斥；本轮判 no，不生成乘数。")
NAME = "油价（发改委零售价）→ 燃油车油耗成本"


def main():
    rows = list(csv.DictReader(CSV.open(encoding="utf-8-sig")))
    assert len(rows) == 6, len(rows)

    c = connect()
    cur = c.cursor()
    cur.execute("select count(*) from external_data.exo_event_coefficient")
    before_coef = cur.fetchone()[0]
    cur.execute("select count(*) from external_data.exo_event_multiplier")
    before_mult = cur.fetchone()[0]

    # 受保护表只读校验
    prot = {}
    for t in ("policy_event", "policy_event_coefficient", "policy_event_fact"):
        cur.execute(f"select count(*) from external_data.{t}")
        prot[t] = cur.fetchone()[0]

    cur.execute("select method, usable, point_est from external_data.exo_event_coefficient "
                "where event_id=%s and version=%s order by method", (EVENT, VERSION))
    old = cur.fetchall()
    print("替换前 oil 行:", old)

    cur.execute("delete from external_data.exo_event_coefficient "
                "where event_id=%s and version=%s", (EVENT, VERSION))
    deleted = cur.rowcount

    for r in rows:
        is_primary = r["method"] == "event_study_window_share"
        cur.execute("""
            insert into external_data.exo_event_coefficient
              (event_id, event_name, scope, effective_start, effective_end,
               window_text, control_text, method, n_obs, point_est, ci_low, ci_high,
               usable, usability_note, source_data, version,
               overlap_group, policy_tier, is_primary, overlap_note)
            values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (
            EVENT, NAME, "ice", "2013-04-01", "2025-11-30",
            f'{WINDOW[r["method"]]}；{r["dv"]}（{r["unit"]}）', CONTROL,
            r["method"], int(r["n_obs"]), float(r["point_est"]),
            float(r["ci_low"]), float(r["ci_high"]), r["usable"], r["note"],
            "retail_monthly.csv + external_data.exo_series_point(ndrc_oil_retail_adjust)"
            " + FRED DCOILBRENTEU(daily->monthly)",
            VERSION, GROUP, TIER, is_primary, NOTE_OVERLAP,
        ))

    c.commit()

    cur.execute("select method, usable, round(point_est::numeric,4), round(ci_low::numeric,4),"
                " round(ci_high::numeric,4), n_obs, is_primary "
                "from external_data.exo_event_coefficient where event_id=%s and version=%s "
                "order by method", (EVENT, VERSION))
    new = cur.fetchall()
    cur.execute("select count(*) from external_data.exo_event_coefficient")
    after_coef = cur.fetchone()[0]
    cur.execute("select count(*) from external_data.exo_event_multiplier")
    after_mult = cur.fetchone()[0]
    prot2 = {}
    for t in ("policy_event", "policy_event_coefficient", "policy_event_fact"):
        cur.execute(f"select count(*) from external_data.{t}")
        prot2[t] = cur.fetchone()[0]
    cur.execute("select count(*) from external_data.exo_event_multiplier where event_id=%s", (EVENT,))
    oil_mult = cur.fetchone()[0]

    print(f"删除 {deleted} 行，插入 {len(rows)} 行")
    for r in new:
        print(r)
    print(f"系数表 {before_coef} -> {after_coef}；乘数表 {before_mult} -> {after_mult}（油价行 {oil_mult}）")
    print("受保护表", prot, "->", prot2)
    c.close()


if __name__ == "__main__":
    main()
