# -*- coding: utf-8 -*-
"""P1 三情景接入 + 分组互斥解析（可回滚，不覆盖生产）。

结构沿用现存「事件 -> 生效区间 -> 乘数」：scope 决定打到哪些动力分量，effective_month 决定哪个月生效，
随后 total = 各分量之和（与 events/adjust.py 的恒等式一致）。

分组互斥（P1.1）：三个判定维度
    作用人群   -> overlap_group 的前半段（nev / all / ice / prov / city / oil）
    生效区间   -> effective_start..effective_end（系数）或 effective_month（乘数）
    影响口径   -> scope 对应的「受影响动力分量集合」，两个集合有交集即视为同口径
两条规则，按顺序执行：
    R1 政策性优先级：同组 + 同月（或窗口重叠）+ 口径重叠时， mandatory > subsidy > guidance > market 只取一条；
    R2 分量优先：同组 + 同月，total 是 nev/ice 分量的加总，分量口径存在时 total 让位（会计恒等，不是政策排序）。
同一优先级内部：is_primary=true 的代表口径优先，同为代表口径时按 event_id 字典序，保证结果确定。

数据来源：external_data.exo_event_coefficient / exo_event_multiplier（version = p1-2026-11-23）。
只有 forward_applicable=true 且 usable in ('yes','conditional') 的乘数进入计算；
blocked / unset 行不参与计算，只在 meta 里出现。

用法：
    python share-files/tasks/CHRONOS-009/outputs/p1/build_scenarios.py
    python share-files/tasks/CHRONOS-009/outputs/p1/build_scenarios.py --no-db
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import pandas as pd

TASK = Path(__file__).resolve().parents[2]          # CHRONOS-009
OUT = TASK / "outputs" / "p1"
ENGINE = TASK.parents[2]                            # forecast-engine
FC_DIR = ENGINE / "outputs"
COLLECT = TASK / "collect"

sys.path.insert(0, str(COLLECT))
sys.path.insert(0, str(ENGINE))

from events.coefficient_source import check_row, gate_dicts, load_config  # noqa: E402

VERSION = load_config()["active_version"]           # 当前生效版本由唯一配置给出

COMPONENTS = ["bev", "phev", "hev", "ice"]
QUANTILES = ["p10", "p50", "p90"]
SCENARIOS = ["base", "bull", "bear"]

# 组内优先级：数字越小越强
TIER_RANK = {"mandatory": 1, "subsidy": 2, "guidance": 3, "market": 4}

# 受影响动力分量集合 = 「影响口径」维度
SCOPE_COMPONENTS = {
    "all": [set(COMPONENTS)],
    "total": [set(COMPONENTS)],
    "nev": [{"bev", "phev"}],
    "nev_level": [{"bev", "phev"}],
    "nev_vs_total": [{"bev", "phev"}],
    "nev_vs_ice": [{"bev", "phev"}],
    "nev_minus_ice": [{"bev", "phev"}],
    "log_total": [set(COMPONENTS)],
    "log_nev": [{"bev", "phev"}],
    "log_ice": [{"ice"}],
    "bev": [{"bev"}],
    "phev": [{"phev"}],
    "hev": [{"hev"}],
    "ice": [{"ice"}],
    "nev_share": [],          # 份额口径，不是水平量，不参与水平量互斥
    "nevshare": [],
}

# 分量优先（R2）：0 = 分量级，1 = 总量级（total 是分量之和，必须让位）
GRANULARITY = {"total": 1, "log_total": 1, "all": 1}

# 逐行的「作用人群」由 scope 决定，避免同一组内不同 scope 被写成同一人群
POP_BY_SCOPE = {
    "total": "全市场购车者", "all": "全市场购车者", "log_total": "省域全市场",
    "nev": "新能源购车者", "nev_level": "新能源购车者", "nev_vs_total": "新能源购车者",
    "nev_vs_ice": "新能源购车者", "nev_minus_ice": "新能源购车者", "log_nev": "省域新能源",
    "ice": "燃油车购车者", "log_ice": "省域燃油",
    "bev": "纯电购车者", "phev": "插混购车者", "hev": "混动购车者",
    "nev_share": "省域全市场（份额）", "nevshare": "省域全市场（份额）",
}

MULT_COLS = ["event_id", "scope", "effective_month", "base", "bull", "bear",
             "usable", "provenance", "basis", "forward_applicable", "note", "version",
             "overlap_group", "policy_tier", "is_primary", "overlap_note"]

COEF_COLS = ["event_id", "scope", "method", "effective_start", "effective_end", "usable",
             "is_primary", "overlap_group", "policy_tier", "overlap_note", "version"]


def fetch_rows(table, cols):
    from load_exo import connect
    conn = connect()
    conn.set_session(readonly=True)
    cur = conn.cursor()
    # 取全部 version，由唯一真值源硬门按 active_version 过滤（不再用 SQL 预筛，避免绕过门）
    cur.execute("select %s from external_data.%s order by event_id, scope"
                % (",".join(cols), table))
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    cur.close()
    conn.close()
    return rows


def read_csv_rows(path):
    with Path(path).open("r", encoding="utf-8-sig", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def load_forecast(scenario):
    df = pd.read_csv(FC_DIR / f"forecast_{scenario}.csv", index_col=0)
    df.index = df.index.astype(str)
    return df.astype(float)


def _sets(scope):
    return [s for s in SCOPE_COMPONENTS.get(scope, []) if s]


def _overlaps(a, b):
    return any(sa & sb for sa in _sets(a) for sb in _sets(b))


def _rank(r):
    """组内排序键：政策层级 -> 分量优先 -> 代表口径 -> event_id。"""
    return (TIER_RANK.get(r.get("policy_tier") or "", 9),
            GRANULARITY.get(r["scope"], 0),
            0 if str(r.get("is_primary")).lower() in ("true", "1", "yes") else 1,
            r["event_id"])


def _ym_range(start, end):
    if not start:
        return []
    y, m = int(str(start)[:4]), int(str(start)[5:7])
    ey, em = (int(str(end)[:4]), int(str(end)[5:7])) if end else (y, m)
    out = []
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def resolve_coefficients(rows):
    """系数层：按窗口重叠 + 口径重叠判互斥，产出 生效 / 被互斥 / 被跳过。"""
    applied, excluded, skipped = [], [], []
    alive = []
    for r in rows:
        if r["usable"] in ("no", "unset") or r.get("point_est") is None:
            skipped.append(dict(r, decision="skipped",
                                reason="usable=%s 或点估计为空：未进入可用集合" % r["usable"]))
        else:
            alive.append(r)

    alive.sort(key=_rank)
    chosen = []
    for r in alive:
        my_months = set(_ym_range(r.get("effective_start"), r.get("effective_end")))
        clashes = [c for c in chosen
                   if c.get("overlap_group") == r.get("overlap_group")
                   and set(_ym_range(c.get("effective_start"), c.get("effective_end"))) & my_months
                   and _overlaps(c["scope"], r["scope"])]
        if clashes:
            c = clashes[0]
            if c["event_id"] == r["event_id"] and c["scope"] == r["scope"]:
                rule = "同层级非代表口径（稳健性/替代对照）"
            elif TIER_RANK.get(c.get("policy_tier"), 9) < TIER_RANK.get(r.get("policy_tier"), 9):
                rule = "R1 政策层级"
            elif GRANULARITY.get(c["scope"], 0) < GRANULARITY.get(r["scope"], 0):
                rule = "R2 分量优先"
            else:
                rule = "同层级非代表口径"
            excluded.append(dict(r, decision="excluded", suppressed_by=c["event_id"],
                                 suppressed_by_scope=";".join(
                                     sorted({x["scope"] for x in clashes})),
                                 reason="%s：同组(%s)、窗口重叠，口径与 %s 重叠"
                                        % (rule, r.get("overlap_group"),
                                           "、".join(sorted({x["scope"] for x in clashes})))))
        else:
            chosen.append(r)
            applied.append(dict(r, decision="applied", reason="组内无同级或更高优先级的口径冲突"))
    return applied, excluded, skipped


def resolve_multipliers(rows, window_months):
    """乘数层：本版真正进入预测计算的乘数解析。"""
    applied, excluded, skipped = [], [], []
    alive = []
    for r in rows:
        ym = str(r.get("effective_month") or "").strip()
        if r["usable"] not in ("yes", "conditional") or r.get("base") is None:
            skipped.append(dict(r, decision="skipped",
                                reason="usable=%s 且数值为空：判不可用/未标定，禁止当 1.0 使用" % r["usable"]))
        elif not str(r.get("forward_applicable")).lower() in ("true", "1", "yes"):
            skipped.append(dict(r, decision="skipped",
                                reason="非前瞻：生效月 %s 属历史/边界月，不进入预测" % (ym or "（空）")))
        elif not _sets(r["scope"]):
            skipped.append(dict(r, decision="skipped", reason="份额口径，不参与水平量缩放"))
        elif ym not in window_months:
            skipped.append(dict(r, decision="skipped", reason="生效月份 %s 不在预测窗口内" % ym))
        else:
            alive.append(r)

    alive.sort(key=lambda r: (r["effective_month"],) + _rank(r))
    chosen = {}
    for r in alive:
        key = (r.get("overlap_group"), r["effective_month"])
        clash = None
        for c in chosen.get(key, []):
            if _overlaps(c["scope"], r["scope"]):
                clash = c
                break
        if clash:
            rule = ("R1 政策层级" if TIER_RANK.get(clash.get("policy_tier"), 9) < TIER_RANK.get(r.get("policy_tier"), 9)
                    else "R2 分量优先")
            excluded.append(dict(r, decision="excluded", suppressed_by=clash["event_id"],
                                 suppressed_by_scope=clash["scope"],
                                 reason="%s：同组(%s)、同月 %s、口径重叠（%s 压制 %s）"
                                        % (rule, r.get("overlap_group"), r["effective_month"],
                                           clash["scope"], r["scope"])))
        else:
            chosen.setdefault(key, []).append(r)
            applied.append(dict(r, decision="applied",
                                reason="同组同月无更高优先级的口径冲突"))
    return applied, excluded, skipped


def apply(forecast, rows, scenario):
    out = forecast.copy()
    detail = []
    for r in rows:
        comps = sorted({c for s in _sets(r["scope"]) for c in s})
        ym = str(r["effective_month"]).strip()
        factor = float(r[scenario])
        for c in comps:
            for q in QUANTILES:
                col = f"{c}_{q}"
                before = float(out.loc[ym, col])
                out.loc[ym, col] = before * factor
                detail.append(dict(event_id=r["event_id"], scope=r["scope"], powertrain=c,
                                   effective_month=ym, quantile=q, factor=factor,
                                   before=round(before, 2), after=round(before * factor, 2),
                                   usable=r["usable"], provenance=r["provenance"],
                                   overlap_group=r.get("overlap_group"), version=VERSION))
    for ym in out.index:
        for q in QUANTILES:
            out.loc[ym, f"total_{q}"] = sum(out.loc[ym, f"{c}_{q}"] for c in COMPONENTS)
    return out.round(2), detail


def write_group_table(coef_rows):
    """分组结果表：14 条系数逐条给人群/区间/口径/分组/优先级/判定。"""
    path = OUT / "overlap_groups.csv"
    cols = ["event_id", "scope", "caliber", "population", "window", "overlap_group",
            "policy_tier", "is_primary", "decision", "suppressed_by", "overlap_note"]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in coef_rows:
            start = str(r.get("effective_start") or "")[:10]
            end = str(r.get("effective_end") or "")[:10]
            win = "%s..%s" % (start, end) if end else ("%s 起" % start if start else "")
            cal = "/".join(sorted({c for s in _sets(r["scope"]) for c in s})) or "份额"
            w.writerow(dict(event_id=r["event_id"], scope=r["scope"], caliber=cal,
                            population=POP_BY_SCOPE.get(r["scope"], ""), window=win,
                            overlap_group=r.get("overlap_group"), policy_tier=r.get("policy_tier"),
                            is_primary=r.get("is_primary"), decision=r["decision"],
                            suppressed_by=r.get("suppressed_by", ""),
                            overlap_note=r.get("overlap_note") or ""))
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-db", action="store_true", help="不连库，读本目录快照 CSV")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)

    if args.no_db:
        coef_raw = read_csv_rows(OUT / "coefficient_snapshot.csv")
        mult_raw = read_csv_rows(OUT / "multiplier_snapshot.csv")
        for r in mult_raw:
            for k in ("base", "bull", "bear"):
                r[k] = float(r[k]) if r[k] not in ("", None) else None
        # 旧快照无 version 列：离线快照只含单一版本，按当前生效版本补齐后才过硬门
        for r in coef_raw:
            if not r.get("version"):
                r["version"] = VERSION
        print("注意：离线快照缺 version 列时按 active_version=%s 补齐（仅 --no-db）" % VERSION)
    else:
        coef_raw = fetch_rows("exo_event_coefficient", COEF_COLS +
                              ["event_name", "point_est", "ci_low", "ci_high"])
        mult_raw = fetch_rows("exo_event_multiplier", MULT_COLS)

    with (OUT / "multiplier_snapshot.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=MULT_COLS, extrasaction="ignore")
        w.writeheader()
        for r in mult_raw:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in MULT_COLS})
    with (OUT / "coefficient_snapshot.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COEF_COLS, extrasaction="ignore")
        w.writeheader()
        for r in coef_raw:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in COEF_COLS})

    # ---- 唯一真值源硬门：version == 当前生效版本 且 usable in (yes,conditional)，
    #      通过后才进入分组互斥（R1/R2 一行未改）
    coef_rows, coef_gate_skp = gate_dicts(coef_raw, "external_data.exo_event_coefficient", VERSION)
    mult_rows, mult_gate_skp = gate_dicts(mult_raw, "external_data.exo_event_multiplier", VERSION)
    print("硬门：系数 %d/%d 通过、乘数 %d/%d 通过（active_version=%s）"
          % (len(coef_rows), len(coef_raw), len(mult_rows), len(mult_raw), VERSION))

    # ---- 系数层：14 条逐条判定（硬门拦下的行也留档，不被悄悄丢掉）
    c_app, c_exc, c_skp = resolve_coefficients(coef_rows)
    c_gate = [dict(r, decision="gate_skipped", gate_reason=check_row(r, VERSION)[1])
              for r in coef_raw if not check_row(r, VERSION)[0]]
    write_group_table(c_app + c_exc + c_skp + c_gate)
    print("系数层：生效 %d / 被互斥 %d / 被跳过 %d / 硬门拦截 %d（共 %d）"
          % (len(c_app), len(c_exc), len(c_skp), len(c_gate), len(coef_raw)))

    # ---- 乘数层：本版前瞻计算
    window_months = set(load_forecast("base").index)
    m_app, m_exc, m_skp = resolve_multipliers(mult_rows, window_months)
    print("乘数层：进入计算 %d / 被互斥 %d / 被跳过 %d（共 %d）"
          % (len(m_app), len(m_exc), len(m_skp), len(mult_rows)))

    summary = []
    for sc in SCENARIOS:
        before = load_forecast(sc)
        after, detail = apply(before, m_app, sc)
        after.to_csv(OUT / f"scenario_forecast_{sc}.csv", encoding="utf-8-sig")
        with (OUT / f"changelog_{sc}.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["event_id", "scope", "powertrain", "effective_month",
                                              "quantile", "factor", "before", "after", "usable",
                                              "provenance", "overlap_group", "version"])
            w.writeheader()
            w.writerows(detail)
        y2027 = [m for m in after.index if m.startswith("2027-")]
        summary.append(dict(
            scenario=sc,
            months_applied=";".join(sorted({d["effective_month"] for d in detail})),
            nev_p50_before=round(before.loc[y2027, "bev_p50"].sum() + before.loc[y2027, "phev_p50"].sum(), 0),
            nev_p50_after=round(after.loc[y2027, "bev_p50"].sum() + after.loc[y2027, "phev_p50"].sum(), 0),
            total_p50_before=round(before.loc[y2027, "total_p50"].sum(), 0),
            total_p50_after=round(after.loc[y2027, "total_p50"].sum(), 0),
            missed_outside_window=len({str(r["effective_month"]).strip() for r in mult_raw
                                       if str(r.get("forward_applicable")).lower() in ("true", "1", "yes")
                                       and str(r["effective_month"] or "").strip()
                                       and str(r["effective_month"]).strip() not in window_months}),
        ))

    with (OUT / "scenario_summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0]))
        w.writeheader()
        w.writerows(summary)

    def brief(rows, extra=()):
        return [{**{k: (str(r.get(k)) if r.get(k) is not None else None) for k in
                    ("event_id", "scope", "effective_month", "overlap_group", "policy_tier",
                     "is_primary", "usable", "provenance", "effective_start", "effective_end") + tuple(extra)},
                 "reason": r.get("reason", ""),
                 **({"suppressed_by": r["suppressed_by"]} if r.get("suppressed_by") else {}),
                 **({"suppressed_by_scope": r["suppressed_by_scope"]}
                    if r.get("suppressed_by_scope") else {})}
                for r in rows]

    meta = dict(
        version=VERSION,
        generated_for="forecast window %s..%s" % (min(window_months), max(window_months)),
        rules=[
            "R1 政策层级：同组 + 同月(或窗口重叠) + 口径重叠，mandatory > subsidy > guidance > market 只取一条",
            "R2 分量优先：同组同月，total 是 nev/ice 分量之和，分量口径存在时 total 让位（会计恒等）",
            "同层级内：is_primary=true 优先，再按 event_id 字典序，保证确定性",
            "口径重叠 = 受影响动力分量集合有交集；份额类口径不参与水平量互斥",
        ],
        coefficient=dict(applied=brief(c_app), excluded=brief(c_exc), skipped=brief(c_skp)),
        multiplier=dict(applied=brief(m_app), excluded=brief(m_exc), skipped=brief(m_skp)),
        gate=dict(
            active_version=VERSION,
            rules=["version == active_version", "usable in (yes,conditional)"],
            coefficient=dict(table="external_data.exo_event_coefficient",
                             total=len(coef_raw), skipped=coef_gate_skp),
            multiplier=dict(table="external_data.exo_event_multiplier",
                            total=len(mult_raw), skipped=mult_gate_skp),
        ),
    )
    (OUT / "exclusion_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n2027 年合计（p50，辆）：")
    for r in summary:
        print("  %-4s NEV %10.0f -> %10.0f (%+.2f%%)   total %10.0f -> %10.0f (%+.2f%%)"
              % (r["scenario"], r["nev_p50_before"], r["nev_p50_after"],
                 (r["nev_p50_after"] / r["nev_p50_before"] - 1) * 100,
                 r["total_p50_before"], r["total_p50_after"],
                 (r["total_p50_after"] / r["total_p50_before"] - 1) * 100))
    print("\n产物目录：", OUT)


if __name__ == "__main__":
    main()
