# -*- coding: utf-8 -*-
"""端到端预测入口：L1(M2模型) -> L3(对账) -> L2(事件修正) -> 档案落库。
输出：outputs/forecast_{scenario}.csv + forecast_runs 档案 + 控制台摘要。
"""
import json
import os
import sys
from datetime import datetime

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import init_db  # noqa: E402
from events.adjust import apply_events, is_reviewed, load_events  # noqa: E402
from events.scenario_semantics import NO_VERIFIED_COEF_NOTE, SCENARIO_MODE_TEXT  # noqa: E402
from features.build_features import COLS, next_ym  # noqa: E402
from ingest.ingest import load_wide  # noqa: E402
from models.m2_lgbm_quantile import M2Quantile  # noqa: E402
from models.phev_share_fix import apply_phev_share_fix  # noqa: E402
from reconcile.reconcile import reconcile  # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
EVENTS_PATH = os.path.join(BASE, "data", "events.csv")
OUT_DIR = os.path.join(BASE, "outputs")
MODEL_VERSION = "M2LGBM-Q-v0.1"
# 三情景只由事件系数区分（mult_base/mult_bull/mult_bear），模型与对账完全共用：
#   base = 政策按基准系数落地；bull = 政策不落地（该事件系数为 1.0），是「政策假设」不是「乐观市场」；
#   bear = 政策按悲观系数落地。当前窗内只有新能源购置税减半一条政策在生效，
#   因此三情景实质是单政策敏感性，不构成三种独立的宏观判断。
SCENARIOS = ("base", "bull", "bear")
USE_M3_ENSEMBLE = False  # True: M2+M3(Chronos)等权集成（见eval/backtest.py对比）
DEFAULT_HORIZON_MONTHS = 12


def default_end_ym(df, months=DEFAULT_HORIZON_MONTHS):
    """数据截止月之后第 months 个月；截止 2026-10 时为 2027-10。"""
    ym = df.index[-1]
    for _ in range(months):
        ym = next_ym(ym)
    return ym


def forecast_window(fc, months=DEFAULT_HORIZON_MONTHS):
    """取预测期前 months 个月作为年度窗口；不足时报错，不静默截断。"""
    if len(fc) < months:
        raise ValueError("预测期只有 %d 个月，不足 %d 个月窗口" % (len(fc), months))
    window = fc.iloc[:months]
    return window, {"start": window.index[0], "end": window.index[-1],
                    "months": len(window)}


def horizon_months(df, end_ym):
    yms, ym = [], next_ym(df.index[-1])
    while ym <= end_ym:
        yms.append(ym)
        ym = next_ym(ym)
    return yms


def scenario_selftest():
    """合成 T1 事件自检：已知系数必须让三个情景分开。

    只验证 L2 事件层按 scenario 选择 mult_* 的链路，不训练、不写库、不落盘。
    没有这一步，T1 为空时三情景同值会掩盖「情景参数接错」这类静默失效。
    """
    months = ["2027-01", "2027-02"]
    columns = pd.MultiIndex.from_product([COLS, [0.1, 0.5, 0.9]])
    frame = pd.DataFrame(100.0, index=months, columns=columns)
    for q in (0.1, 0.5, 0.9):
        frame.loc[:, ("total", q)] = 400.0
    events = pd.DataFrame([{
        "event_id": "selftest_t1_known_multiplier",
        "date_start": months[0], "date_end": months[-1], "scope": "nev",
        "mult_base": 0.90, "mult_bull": 1.00, "mult_bear": 0.80,
        "evidence_tier": "T1", "policy_tier": "subsidy",
        "is_primary": "true", "overlap_group": "selftest",
    }])
    totals = {}
    for scenario in SCENARIOS:
        out, log = apply_events(frame.copy(), events, scenario, include_unreviewed=True)
        totals[scenario] = round(float(out[("total", 0.5)].sum()), 6)
        if log.empty:
            raise RuntimeError("合成 T1 自检失败：%s 情景未产生任何事件修正" % scenario)
    if not (totals["bull"] > totals["base"] > totals["bear"]):
        raise RuntimeError("合成 T1 自检失败：三情景未按已知系数分开 %r" % totals)
    return totals


def flatten(fc):
    out = pd.DataFrame(index=fc.index)
    for col in fc.columns.get_level_values(0).unique():
        for q, name in [(0.1, "p10"), (0.5, "p50"), (0.9, "p90")]:
            out["%s_%s" % (col, name)] = fc[(col, q)].round(0).astype(int)
    return out


def save_runs(conn, fc, log, scenario, data_cutoff):
    now = datetime.now().isoformat(timespec="seconds")
    run_id = "%s_%s_%s" % (MODEL_VERSION, scenario,
                           now.replace(":", "").replace("-", ""))
    log_rec = log.to_dict("records") if log is not None and len(log) else []
    rows = []
    for ym in fc.index:
        chain = [r for r in log_rec if r["ym"] == ym]
        for c in COLS:
            rows.append((run_id, MODEL_VERSION, data_cutoff, ym, c, scenario,
                         float(fc.loc[ym, (c, 0.1)]), float(fc.loc[ym, (c, 0.5)]),
                         float(fc.loc[ym, (c, 0.9)]),
                         json.dumps(chain, ensure_ascii=False), now))
    conn.executemany(
        "INSERT OR REPLACE INTO forecast_runs(run_id,model_version,data_cutoff,ym,"
        "powertrain,scenario,p10,p50,p90,assumptions,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    return run_id


def run_pipeline(scenario="base", events_override=None, end_ym=None, save=True):
    assert scenario in SCENARIOS, "scenario 必须是 %s" % str(SCENARIOS)
    df = load_wide()
    if end_ym is None:
        end_ym = default_end_ym(df)
    horizon = horizon_months(df, end_ym)
    if not horizon:
        raise ValueError("预测期末 %s 不晚于数据截止 %s" % (end_ym, df.index[-1]))
    fc = M2Quantile().fit(df).predict(df, horizon)
    if USE_M3_ENSEMBLE:
        from eval.backtest import m3_forecast_frame
        from models.m3_chronos import M3Chronos
        fc3 = m3_forecast_frame(M3Chronos(), df, horizon)
        fc = (fc + fc3) / 2.0
    fc, _ = reconcile(fc)
    # 影子方案：全国插混份额修复（开关默认关闭，关闭时 fc 原样返回，逐格一致）
    fc = apply_phev_share_fix(fc, df)
    events = events_override if events_override is not None else load_events(EVENTS_PATH)
    fc, log = apply_events(fc, events, scenario, include_unreviewed=events_override is not None)

    if save:
        os.makedirs(OUT_DIR, exist_ok=True)
        flatten(fc).to_csv(os.path.join(OUT_DIR, "forecast_%s.csv" % scenario),
                           encoding="utf-8-sig")
        conn = init_db()
        save_runs(conn, fc, log, scenario, df.index[-1])
        conn.commit()
        conn.close()
    return fc, log, df.index[-1]


def summarize(fc, scenario):
    window, year_range = forecast_window(fc)
    total = window[("total", 0.5)].sum()
    nev = window[("bev", 0.5)].sum() + window[("phev", 0.5)].sum()
    pen = 100 * nev / total
    lo = window[("total", 0.1)].sum()
    hi = window[("total", 0.9)].sum()
    print("[%s情景] %s~%s（%d个月）零售预测" % (
        scenario, year_range["start"], year_range["end"], year_range["months"]))
    print("  总量 P50 = %.0f 辆 (P10-P90: %.0f ~ %.0f)" % (total, lo, hi))
    print("  NEV渗透率 P50 = %.1f%%" % pen)
    parts = "  ".join("%s=%.0f万" % (c, window[(c, 0.5)].sum() / 1e4)
                      for c in ["bev", "phev", "hev", "ice"])
    print("  分动力: " + parts)
    return {"target_year": int(year_range["end"][:4]), "year_range": year_range,
            "total": total, "lo": lo, "hi": hi, "nev_pen": pen}


def main():
    print("数据截止: %s" % load_wide().index[-1])
    totals = scenario_selftest()
    print("合成 T1 自检：三情景已分开（P50 合计 base=%.0f / bull=%.0f / bear=%.0f）"
          % (totals["base"], totals["bull"], totals["bear"]))
    verified = int(is_reviewed(load_events(EVENTS_PATH)).sum())
    if verified == 0:
        print("情景说明: %s（%s）" % (NO_VERIFIED_COEF_NOTE, SCENARIO_MODE_TEXT))
    for s in SCENARIOS:
        fc, log, cutoff = run_pipeline(s)
        summarize(fc, s)
        print("  事件修正条目: %d (已存预测档案可审计)" % len(log))
        print()
    # 省层必须跟随国家层重跑；有 T1 系数时三情景产物相同即报错，避免下游继续展示同一组数。
    # 无 T1 系数时三情景同值是政策敏感性工具的预期状态，只提示不报错。
    from run_province import assert_scenarios_distinct, run as run_province_scenario, scenario_digests

    for s in SCENARIOS:
        run_province_scenario(s)
    try:
        digests = assert_scenarios_distinct()
    except RuntimeError:
        if verified:
            raise
        print("  提示：无经核验(T1)政策系数，三情景省层产物相同属预期，不视为故障。")
        digests = scenario_digests()
    for s in SCENARIOS:
        print("  省层 sha256[%s] = %s" % (s, digests[s]))
    print("输出: outputs/forecast_{base,bull,bear}.csv + outputs/province_forecast_{base,bull,bear}.csv")


if __name__ == "__main__":
    main()
