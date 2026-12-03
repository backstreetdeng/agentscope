# -*- coding: utf-8 -*-
"""P1 落库：建两张系数表 + 写入实测系数 / unset 占位 / blocked 标记。

口径（用户 2026-11-23 明确）：
  - 只把实测过的写数值；
  - 未标定一律写 NULL 并标 usable='unset'，**禁止写 1.0**（1.0 会被读成「确认无影响」）；
  - 已判不可用的两条（2025-12 末班车、2025H2 省级降档）写 NULL，usable='no'，note 写原因。
  - public 三张受保护表只读校验行数，不写。

幂等：只清 own version 的行再插；不动其他 version。
用法：python share-files/tasks/CHRONOS-009/outputs/p1/load_p1.py
"""
from __future__ import annotations

import sys
from pathlib import Path

TASK = Path(__file__).resolve().parents[2]          # CHRONOS-009
COLLECT = TASK / "collect"
DDL = TASK / "outputs" / "002_exo_event_coefficient_ddl.sql"
VERSION = "p1-2026-11-23"

sys.path.insert(0, str(COLLECT))
from load_exo import connect  # noqa: E402

# 2026-11-23 已从 public 迁至 external_data（迁移仍卡索引改名，等 DBA）；两处都查，只读不写
PROTECTED = [
    ("public", "policy_event"),
    ("public", "policy_event_coefficient"),
    ("public", "policy_event_fact"),
    ("external_data", "policy_event"),
    ("external_data", "policy_event_coefficient"),
    ("external_data", "policy_event_fact"),
]


def table_exists(cur, schema, table):
    cur.execute("select to_regclass(%s)", (f"{schema}.{table}",))
    return cur.fetchone()[0] is not None


def snapshot_protected(cur):
    out = {}
    for schema, table in PROTECTED:
        if table_exists(cur, schema, table):
            cur.execute(f"select count(*) from {schema}.{table}")
            out[f"{schema}.{table}"] = cur.fetchone()[0]
        else:
            out[f"{schema}.{table}"] = None
    return out


# ---------------------------------------------------------------- 分组互斥元数据
# overlap_group = 作用人群 × 生效区间；policy_tier 决定组内优先级（mandatory > subsidy > guidance > market）
EVENT_META = {
    "cn_purchase_tax_nev_exempt_final_month_202512": ("grp_nev_tax_202512", "mandatory"),
    "cn_purchase_tax_nev_half_2026":                 ("grp_nev_tax_2026on", "mandatory"),
    "cn_tradein_scrappage_boost_202407":             ("grp_all_tradein_2024h2", "subsidy"),
    "prov_tradein_replace_cut_2025h2":               ("grp_prov_tradein_2025h2", "subsidy"),
    "cn_nev_subsidy_retreat_2014_2019":              ("grp_nev_subsidy_2014_2019", "subsidy"),
    "cn_tradein_2026":                               ("grp_nev_tax_2026on", "subsidy"),
    "class3_restriction":                            ("grp_city_restrict", "mandatory"),
    "oil_price_ndrc":                                ("grp_oil_continuous", "market"),
}

# (event_id, scope, method) -> (is_primary, 为什么归这一组)
COEFF_META = {
    ("cn_purchase_tax_nev_exempt_final_month_202512", "nev_vs_ice", "adjacent_month_did"):
        (True, "人群=新能源购车者，区间=2025-12，口径=NEV 相对燃油；同组只有主口径与稳健性两条，主口径为代表。"),
    ("cn_purchase_tax_nev_exempt_final_month_202512", "nev_vs_ice", "adjacent_month_did_robust"):
        (False, "同事件同区间同口径，只换了基线年份，属组内稳健性重复度量，不代表本组。"),
    ("cn_purchase_tax_nev_half_2026", "nev_vs_total", "adjacent_month_did"):
        (True, "人群=新能源购车者，区间=2026-01..2027-12，口径=NEV 相对总量；与 2026 以旧换新同池，按强制性>补贴性排在前面。"),
    ("cn_purchase_tax_nev_half_2026", "nev_vs_total", "adjacent_month_did_robust"):
        (False, "同事件同区间同口径的稳健性重复度量（剔除 2022），组内不单独生效。"),
    ("cn_purchase_tax_nev_half_2026", "nev_vs_ice", "adjacent_month_did"):
        (False, "同事件同区间，只把对照换成燃油；因 2026 燃油序列断点已判 no，组内优先级最低。"),
    ("cn_tradein_scrappage_boost_202407", "total", "yoy_growth_break"):
        (True, "人群=全市场，区间=2024-08..11，口径=总量；总量是 NEV+燃油的加总，同组有分量口径时按 R2 让位。"),
    ("cn_tradein_scrappage_boost_202407", "nev", "yoy_growth_break"):
        (True, "同事件同区间，人群=新能源购车者，口径=NEV 分量；与燃油分量集合不重叠，可各打各的。"),
    ("cn_tradein_scrappage_boost_202407", "ice", "yoy_growth_break"):
        (True, "同事件同区间，人群=燃油车购车者，口径=燃油分量；与 NEV 分量集合不重叠。"),
    ("prov_tradein_replace_cut_2025h2", "total", "staggered_did_twfe"):
        (True, "人群=省域全市场，区间=2025-08..2026-10，口径=总量；判不可用，仅留档。"),
    ("prov_tradein_replace_cut_2025h2", "nev_share", "staggered_did_twfe"):
        (True, "同组同区间，但口径=NEV 份额（非水平量），与总量口径不同源，不参与水平量互斥。"),
    ("cn_nev_subsidy_retreat_2014_2019", "nev_level", "not_calibrated"):
        (True, "人群=新能源购车者，区间=2014-09..2019-12，口径=NEV 水平量；历史区间与现行政策无重叠，单独成组；本轮未标定。"),
    ("cn_tradein_2026", "total", "not_calibrated"):
        (True, "人群=全市场，区间=2026，口径=总量；主作用面与购置税减半同池（新能源到手价），按强制性>补贴性让位于减半。"),
    ("class3_restriction", "total", "not_calibrated"):
        (True, "人群=限购城市全市场，区间=长期，口径=总量；与其他组人群/区间均不重叠，单独成组；本轮未标定。"),
    ("oil_price_ndrc", "ice", "not_calibrated"):
        (True, "人群=燃油车购车者，区间=连续，口径=燃油水平量；非政策工具，按最低层级 market 参与互斥；本轮未标定。"),
}

MULT_SCOPE_NOTE = {
    "nev_level": "分量级代表口径（NEV 分量），与总量口径重叠时按 R2 优先。",
    "nev": "分量级代表口径（NEV 分量），与总量口径重叠时按 R2 优先。",
    "ice": "分量级代表口径（燃油分量），与 NEV 分量集合不重叠。",
    "total": "总量级口径（NEV+燃油加总），同组同月有分量口径时按 R2 让位。",
    "nev_share": "份额口径，不参与水平量缩放与水平量互斥。",
}


# ---------------------------------------------------------------- 系数行
# key: event_id, scope, method
COEFF_ROWS = [
    # ---- 实测：2024-07-25 报废更新补贴翻倍
    dict(event_id="cn_tradein_scrappage_boost_202407",
         event_name="2024-07-25 报废更新补贴翻倍（NEV 1万->2万 / 燃油 0.7->1.5万）",
         scope="total", effective_start="2024-08-01", effective_end="2024-11-30",
         window_text="2024-08..2024-11 vs 2024-03..06", control_text="前后对比（同比增速差）",
         method="yoy_growth_break", n_obs=8, point_est=0.1777,
         ci_low=0.0958, ci_high=0.3001, usable="yes",
         usability_note="唯一可用系数；归因不排他（同期省级置换细则 + 价格战）。"),
    dict(event_id="cn_tradein_scrappage_boost_202407",
         event_name="同上（NEV 分量）", scope="nev",
         effective_start="2024-08-01", effective_end="2024-11-30",
         window_text="2024-08..2024-11 vs 2024-03..06", control_text="前后对比（同比增速差）",
         method="yoy_growth_break", n_obs=8, point_est=0.1655,
         ci_low=0.0878, ci_high=0.2759, usable="yes",
         usability_note="分动力口径，用于 NEV 分量。"),
    dict(event_id="cn_tradein_scrappage_boost_202407",
         event_name="同上（燃油分量）", scope="ice",
         effective_start="2024-08-01", effective_end="2024-11-30",
         window_text="2024-08..2024-11 vs 2024-03..06", control_text="前后对比（同比增速差）",
         method="yoy_growth_break", n_obs=8, point_est=0.1278,
         ci_low=0.0342, ci_high=0.2286, usable="yes",
         usability_note="燃油档位补贴更低，响应弱于 NEV，方向一致。"),

    # ---- 实测：2026-01 购置税减半
    dict(event_id="cn_purchase_tax_nev_half_2026",
         event_name="2026-01 起新能源购置税减半（5%，上限 1.5 万）",
         scope="nev_vs_total", effective_start="2026-01-01", effective_end="2027-12-31",
         window_text="2025-12/2026-01 相邻月", control_text="2022-2025 同月相邻月差（对照=总量）",
         method="adjacent_month_did", n_obs=5, point_est=-0.2100,
         ci_low=-0.4010, ci_high=-0.0190, usable="conditional",
         usability_note="只在 2026-01 边界月可测；扣掉末班车透支镜像后净效应约 -0.114（乘数 0.89），2 月起测不到。"),
    dict(event_id="cn_purchase_tax_nev_half_2026",
         event_name="同上（剔除 2022 基线年）", scope="nev_vs_total",
         effective_start="2026-01-01", effective_end="2027-12-31",
         window_text="2025-12/2026-01 相邻月", control_text="2023-2025 同月相邻月差（对照=总量）",
         method="adjacent_month_did_robust", n_obs=4, point_est=-0.2694,
         ci_low=-0.3289, ci_high=-0.2098, usable="conditional",
         usability_note="稳健性：剔除 2022 后更负、CI 更窄。"),
    dict(event_id="cn_purchase_tax_nev_half_2026",
         event_name="同上（对照=燃油，仅参考）", scope="nev_vs_ice",
         effective_start="2026-01-01", effective_end="2027-12-31",
         window_text="2025-12/2026-01 相邻月", control_text="2022-2025 同月相邻月差（对照=燃油）",
         method="adjacent_month_did", n_obs=5, point_est=-0.5111,
         ci_low=-0.7000, ci_high=-0.3200, usable="no",
         usability_note="2026 年燃油序列 3 月起同比 -40%，疑口径变化，该系数高估政策效应，不采用。"),

    # ---- 判不可用：2025-12 末班车
    dict(event_id="cn_purchase_tax_nev_exempt_final_month_202512",
         event_name="2025-12 新能源购置税免征最后一个月",
         scope="nev_vs_ice", effective_start="2025-12-01", effective_end="2025-12-31",
         window_text="2025-11/2025-12 相邻月", control_text="2022-2024 同月相邻月差（对照=燃油）",
         method="adjacent_month_did", n_obs=4, point_est=0.0958,
         ci_low=-0.0027, ci_high=0.1945, usable="no",
         usability_note="CI 跨 0；换 2019-2024 基线后点估计归零（-0.002），对基线选择敏感，不接入模型。"),
    dict(event_id="cn_purchase_tax_nev_exempt_final_month_202512",
         event_name="同上（基线 2019-2024）", scope="nev_vs_ice",
         effective_start="2025-12-01", effective_end="2025-12-31",
         window_text="2025-11/2025-12 相邻月", control_text="2019-2024 同月相邻月差",
         method="adjacent_month_did_robust", n_obs=7, point_est=-0.0020,
         ci_low=-0.1120, ci_high=0.1080, usable="no",
         usability_note="稳健性：换基线年份后点估计≈0，说明结论不成立。"),

    # ---- 判不可用：2025H2 省级降档/暂停
    dict(event_id="prov_tradein_replace_cut_2025h2",
         event_name="2025H2 省级置换补贴降档/暂停",
         scope="total", effective_start="2025-08-01", effective_end="2026-10-31",
         window_text="2024-07..2026-10 省月面板", control_text="16 个 never-treated 省",
         method="staggered_did_twfe", n_obs=868, point_est=-0.0415,
         ci_low=-0.0868, ci_high=0.0040, usable="no",
         usability_note="事件研究 leads 在 -35pp~+63pp 间跳动，平行趋势不成立；且停补时点是资金耗尽的内生结果。"),
    dict(event_id="prov_tradein_replace_cut_2025h2",
         event_name="同上（NEV 份额）",
         scope="nev_share", effective_start="2025-08-01", effective_end="2026-10-31",
         window_text="2024-07..2026-10 省月面板", control_text="16 个 never-treated 省",
         method="staggered_did_twfe", n_obs=868, point_est=-0.0103,
         ci_low=-0.0268, ci_high=0.0063, usable="no",
         usability_note="效应不显著，且同组预趋势不平，不接入。"),

    # ---- unset：未标定，写空值
    dict(event_id="cn_nev_subsidy_retreat_2014_2019",
         event_name="2014-2019 新能源补贴与购置税免征（历次退坡）",
         scope="nev_level", effective_start="2014-09-01", effective_end="2019-12-31",
         method="not_calibrated", n_obs=None, point_est=None, ci_low=None, ci_high=None,
         usable="unset", usability_note="历史样本与现行口径不可比，本轮未标定；不得用 1.0 占位。"),
    dict(event_id="cn_tradein_2026",
         event_name="2026 年汽车以旧换新（8%/上限 1.5 万）",
         scope="total", effective_start="2026-01-01", effective_end="2026-12-31",
         method="not_calibrated", n_obs=None, point_est=None, ci_low=None, ci_high=None,
         usable="unset", usability_note="省级细则未落地，仅有全国文本，本轮未标定。"),
    dict(event_id="class3_restriction",
         event_name="类3 限购/牌照/路权（京沪广深杭津等）",
         scope="total", effective_start="2011-01-01", effective_end=None,
         method="not_calibrated", n_obs=None, point_est=None, ci_low=None, ci_high=None,
         usable="unset", usability_note="本轮未标定；样本清单见 analysis/transmission.md S11-S16。"),
    dict(event_id="oil_price_ndrc",
         event_name="发改委成品油调价（连续变量）",
         scope="ice", effective_start="2013-03-27", effective_end=None,
         method="not_calibrated", n_obs=None, point_est=None, ci_low=None, ci_high=None,
         usable="unset", usability_note="连续变量，需月度油价变动序列与交互项，本轮未标定。"),
]

# ---------------------------------------------------------------- 乘数行
S_2025 = 0.5985          # 2025-11 NEV 份额，用于 NEV->总量折算
NET = 0.89               # 减半净效应乘数（-11%）
NET_BEAR, NET_BULL = 0.80, 1.00
JAN, JAN_BEAR, JAN_BULL = 0.8106, 0.6700, 0.9810   # 实测边界月（含透支镜像）


def months(start, end):
    import datetime as dt
    y, m = int(start[:4]), int(start[5:7])
    ey, em = int(end[:4]), int(end[5:7])
    out = []
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def mult_rows():
    rows = []

    def add(event, scope, ym, base, bull, bear, usable, prov, basis, fwd, note):
        rows.append(dict(event_id=event, scope=scope, effective_month=ym, base=base, bull=bull,
                         bear=bear, usable=usable, provenance=prov, basis=basis,
                         forward_applicable=fwd, note=note))

    # 减半：2026-01 实测边界月
    add("cn_purchase_tax_nev_half_2026", "nev_level", "2026-01", JAN, JAN_BULL, JAN_BEAR,
        "conditional", "calibrated", "adjacent_month_did", False,
        "观测的边界月效应，含末班车透支镜像；纯政策口径约 0.89")
    add("cn_purchase_tax_nev_half_2026", "total", "2026-01",
        round(1 + S_2025 * (JAN - 1), 4), round(1 + S_2025 * (JAN_BULL - 1), 4),
        round(1 + S_2025 * (JAN_BEAR - 1), 4), "conditional", "derived", "nev_to_total", False,
        "总量 = 1 + s*(NEV-1)，s=0.5985")
    add("cn_purchase_tax_nev_half_2026", "nev_share", "2026-01",
        round(JAN / (1 + S_2025 * (JAN - 1)), 4), round(JAN_BULL / (1 + S_2025 * (JAN_BULL - 1)), 4),
        round(JAN_BEAR / (1 + S_2025 * (JAN_BEAR - 1)), 4), "conditional", "derived", "nev_over_total", False,
        "份额乘数 = NEV 乘数 / 总量乘数")

    # 减半：2026-11 起前瞻（预测窗口）
    for ym in months("2026-11", "2027-12"):
        add("cn_purchase_tax_nev_half_2026", "nev_level", ym, NET, NET_BULL, NET_BEAR,
            "conditional", "derived", "net_effect_after_pullforward", True,
            "净效应 -11%（-18.9% 加回 +10.1% 末班车镜像）；持续性未实测，按弱先验")
        add("cn_purchase_tax_nev_half_2026", "total", ym,
            round(1 + S_2025 * (NET - 1), 4), round(1 + S_2025 * (NET_BULL - 1), 4),
            round(1 + S_2025 * (NET_BEAR - 1), 4), "conditional", "derived", "nev_to_total", True,
            "总量 = 1 + s*(NEV-1)，s=0.5985")
        add("cn_purchase_tax_nev_half_2026", "nev_share", ym,
            round(NET / (1 + S_2025 * (NET - 1)), 4),
            round(NET_BULL / (1 + S_2025 * (NET_BULL - 1)), 4),
            round(NET_BEAR / (1 + S_2025 * (NET_BEAR - 1)), 4),
            "conditional", "derived", "nev_over_total", True, "份额乘数 = NEV 乘数 / 总量乘数")

    # 报废翻倍：历史窗口（回测用，不前瞻）
    tail = dict(tradein="cn_tradein_scrappage_boost_202407")
    for ym in months("2024-08", "2024-11"):
        add(tail["tradein"], "total", ym, round(2.718281828 ** 0.1777, 4),
            round(2.718281828 ** 0.3001, 4), round(2.718281828 ** 0.0958, 4),
            "yes", "calibrated", "yoy_growth_break", False, "实测；历史窗口，仅回测")
        add(tail["tradein"], "nev", ym, round(2.718281828 ** 0.1655, 4),
            round(2.718281828 ** 0.2759, 4), round(2.718281828 ** 0.0878, 4),
            "yes", "calibrated", "yoy_growth_break", False, "实测；历史窗口，仅回测")
        add(tail["tradein"], "ice", ym, round(2.718281828 ** 0.1278, 4),
            round(2.718281828 ** 0.2286, 4), round(2.718281828 ** 0.0342, 4),
            "yes", "calibrated", "yoy_growth_break", False, "实测；历史窗口，仅回测")

    # 两条判不可用：落 NULL + 原因
    add("cn_purchase_tax_nev_exempt_final_month_202512", "nev_level", None, None, None, None,
        "no", "blocked", None, False,
        "2025-12 末班车：+10.1% 但 CI 跨 0，换基线年份点估计归零，不接入")
    add("prov_tradein_replace_cut_2025h2", "total", None, None, None, None,
        "no", "blocked", None, False,
        "2025H2 省级降档/暂停：事件研究预趋势不平，时点内生，不接入")
    return rows


COEFF_COLS = ["event_id", "event_name", "scope", "effective_start", "effective_end", "window_text",
              "control_text", "method", "n_obs", "point_est", "ci_low", "ci_high", "usable",
              "usability_note", "overlap_group", "policy_tier", "is_primary", "overlap_note"]
MULT_COLS = ["event_id", "scope", "effective_month", "base", "bull", "bear", "usable",
             "provenance", "basis", "forward_applicable", "note",
             "overlap_group", "policy_tier", "is_primary", "overlap_note"]


def main():
    conn = connect()
    conn.autocommit = False
    cur = conn.cursor()

    before = snapshot_protected(cur)
    print("protected before:", before)

    cur.execute(DDL.read_text(encoding="utf-8"))
    conn.commit()
    print("DDL executed ->", "external_data.exo_event_coefficient, external_data.exo_event_multiplier")

    cur.execute("delete from external_data.exo_event_coefficient where version=%s", (VERSION,))
    cur.execute("delete from external_data.exo_event_multiplier where version=%s", (VERSION,))

    for r in COEFF_ROWS:
        grp, tier = EVENT_META[r["event_id"]]
        primary, onote = COEFF_META[(r["event_id"], r["scope"], r["method"])]
        cur.execute(
            "insert into external_data.exo_event_coefficient "
            "(event_id,event_name,scope,effective_start,effective_end,window_text,control_text,"
            " method,n_obs,point_est,ci_low,ci_high,usable,usability_note,"
            " overlap_group,policy_tier,is_primary,overlap_note,version) "
            "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (r["event_id"], r.get("event_name"), r["scope"], r.get("effective_start"),
             r.get("effective_end"), r.get("window_text"), r.get("control_text"), r["method"],
             r.get("n_obs"), r.get("point_est"), r.get("ci_low"), r.get("ci_high"),
             r["usable"], r.get("usability_note"),
             grp, tier, primary, onote, VERSION))

    for r in mult_rows():
        grp, tier = EVENT_META[r["event_id"]]
        cur.execute(
            "insert into external_data.exo_event_multiplier "
            "(event_id,scope,effective_month,base,bull,bear,usable,provenance,basis,"
            " forward_applicable,note,overlap_group,policy_tier,is_primary,overlap_note,version) "
            "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (r["event_id"], r["scope"], r["effective_month"], r["base"], r["bull"], r["bear"],
             r["usable"], r["provenance"], r["basis"], r["forward_applicable"], r["note"],
             grp, tier, r["scope"] != "nev_share", MULT_SCOPE_NOTE[r["scope"]], VERSION))

    conn.commit()

    after = snapshot_protected(cur)
    cur.execute("select usable, count(*) from external_data.exo_event_coefficient "
                "where version=%s group by 1 order by 1", (VERSION,))
    c = cur.fetchall()
    cur.execute("select usable, provenance, count(*) from external_data.exo_event_multiplier "
                "where version=%s group by 1,2 order by 1,2", (VERSION,))
    m = cur.fetchall()
    cur.execute("select count(*) from external_data.exo_event_multiplier "
                "where version=%s and base is null", (VERSION,))
    nulls = cur.fetchone()[0]
    cur.execute("select overlap_group, policy_tier, count(*) from external_data.exo_event_coefficient "
                "where version=%s group by 1,2 order by 1", (VERSION,))
    g = cur.fetchall()
    cur.close()
    conn.close()

    print("\ncoefficient rows:", c)
    print("multiplier rows:", m)
    print("multiplier rows with NULL base (must equal blocked+unset):", nulls)
    print("overlap groups:", g)
    print("protected after :", after)
    print("protected unchanged:", before == after)


if __name__ == "__main__":
    main()
