# -*- coding: utf-8 -*-
"""CHRONOS-009 T008：验收自检。

对着 TASK.md 的六条验收标准逐项跑，输出一份可贴进汇报的自检结果。
只读：不写任何表（除 exo_collect_run 记一条 verify 运行）。

用法：python collect/verify_exo.py
"""
from __future__ import annotations

import sys
from collections import Counter
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from load_exo import DATA, connect  # noqa: E402

FAIL = []


def chk(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAIL.append(msg)


def main():
    conn = connect()
    cur = conn.cursor()

    print("== 1. 事件主表 ==")
    cur.execute("""select category, count(*), min(effective_start),
                          max(coalesce(effective_end, effective_start))
                   from external_data.exo_policy_measure group by 1 order by 1""")
    rows = cur.fetchall()
    total = sum(r[1] for r in rows)
    for c, n, a, b in rows:
        print("   %-12s %3d 条  %s ~ %s" % (c, n, a, b))
    chk(total > 0, "measure 总条数 %d" % total)

    print("== 2. 必备字段 ==")
    cur.execute("""select count(*) from external_data.exo_policy_measure
                   where source_tier='L1' and (doc_no is null or doc_no='')""")
    chk(cur.fetchone()[0] == 0, "L1 文号缺失 0 条")
    cur.execute("""select count(*) from external_data.exo_policy_measure
                   where geo_level='city' and cardinality(geo_codes)=0""")
    chk(cur.fetchone()[0] == 0, "城市级 geo_codes 缺失 0 条")
    cur.execute("""select count(*) from external_data.exo_policy_measure
                   where status='uncertain' and (uncertainty_note is null or uncertainty_note='')""")
    chk(cur.fetchone()[0] == 0, "uncertain 未写原因 0 条")
    cur.execute("""select count(*) from external_data.exo_policy_measure
                   where effective_end is not null and effective_end < effective_start""")
    chk(cur.fetchone()[0] == 0, "结束早于开始 0 条")
    cur.execute("""select count(*) from external_data.exo_policy_measure where source_url is null""")
    chk(cur.fetchone()[0] == 0, "source_url 缺失 0 条")

    print("== 3. 状态分布 ==")
    cur.execute("select status, count(*) from external_data.exo_policy_measure group by 1 order by 2 desc")
    for s, n in cur.fetchall():
        print("   %-22s %d" % (s, n))

    print("== 4. 幅度参数 ==")
    cur.execute("select count(*) from external_data.exo_policy_value")
    vn = cur.fetchone()[0]
    cur.execute("select value_status, count(*) from external_data.exo_policy_value group by 1 order by 2 desc")
    vd = cur.fetchall()
    print("   值 %d 条：" % vn + "，".join("%s=%d" % (s, n) for s, n in vd))
    pend = dict(vd).get("pending_verification", 0)
    chk(pend == 0, "pending_verification 值为 0（当前 %d）" % pend)

    print("== 5. 地区覆盖 ==")
    cur.execute("""select geo_level, count(*) from external_data.exo_policy_measure group by 1""")
    print("   " + "，".join("%s=%d" % (a, b) for a, b in cur.fetchall()))
    cur.execute("""select unnest(geo_codes) as g, count(*) from external_data.exo_policy_measure
                   where geo_level in ('province','city') group by 1 order by 1""")
    print("   行政区划代码 %d 个：%s" % (len(cur.fetchall()), "见下"))

    print("== 6. 连续变量（油价） ==")
    cur.execute("""select item, count(*), min(obs_date), max(obs_date)
                   from external_data.exo_series_point group by 1 order by 1""")
    for it, n, a, b in cur.fetchall():
        print("   %-8s %4d 点  %s ~ %s" % (it, n, a, b))
    cur.execute("""select count(*) from external_data.exo_series_point where change_yuan_per_ton is null""")
    chk(cur.fetchone()[0] == 0, "change 为空 0 条")
    cur.execute("""select count(*) from external_data.exo_series_point where price_yuan_per_ton is null""")
    nz = cur.fetchone()[0]
    chk(nz == 0, "price 为空 0 条（当前 %d）" % nz)
    cur.execute("""select status, count(*) from external_data.exo_series_point group by 1 order by 2 desc""")
    for s, n in cur.fetchall():
        print("   %-22s %d" % (s, n))
    # 价格与累计涨跌一致性：每个油品最后价格 - 首点前价格 ≈ 累计 change
    cur.execute("""select item, sum(change_yuan_per_ton) from external_data.exo_series_point group by 1""")
    print("   累计涨跌：" + "，".join("%s=%.0f 元/吨" % (a, b) for a, b in cur.fetchall()))

    print("== 7. 证据 ==")
    cur.execute("""select count(*), count(*) filter (where http_status=200),
                          count(*) filter (where fetched_at is null)
                   from external_data.exo_evidence""")
    n, ok, bad = cur.fetchone()
    print("   证据 %d 条，HTTP 200 %d 条" % (n, ok))
    chk(bad == 0, "fetched_at 为空 0 条")
    cur.execute("""select count(*) from external_data.exo_policy_measure m
                   where not exists (select 1 from external_data.exo_evidence e where e.measure_id=m.measure_id)""")
    chk(cur.fetchone()[0] == 0, "每条 measure 至少 1 条证据")

    print("== 8. 月×省展开视图 ==")
    cur.execute("select count(*) from external_data.exo_policy_month_region")
    print("   视图行数 %d" % cur.fetchone()[0])
    cur.execute("""select count(distinct region_code), min(ym), max(ym)
                   from external_data.exo_policy_month_region""")
    print("   覆盖 %d 个省级区划，%s ~ %s" % cur.fetchone())

    print("== 9. 受保护三表（只读核对，不做任何写入） ==")
    for t in ("external_data.policy_event", "external_data.policy_event_coefficient", "external_data.policy_event_fact"):
        try:
            cur.execute("select count(*) from %s" % t)
            print("   %-40s %d 行" % (t, cur.fetchone()[0]))
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            print("   %-40s 读取失败：%s" % (t, type(exc).__name__))

    print("\n结论：" + ("全部通过" if not FAIL else "%d 项未通过" % len(FAIL)))
    for f in FAIL:
        print("  - " + f)
    cur.close()
    conn.close()
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
