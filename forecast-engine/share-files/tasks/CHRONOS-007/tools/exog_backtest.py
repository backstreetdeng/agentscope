# -*- coding: utf-8 -*-
"""CHRONOS-007 T009：「有外因 vs 无外因」回测开关（只读，不改生产模型）。

做两件事
- 同一套滚动起点、同一套口径，跑两版：无外因（季节 naive）vs 有外因（基线 × 政策台账系数）。
- 只回答 h=6 / h=12 的 WAPE 是否下降，并单列「受事件影响的起点」子集，避免全样本稀释。

两种模式
- strict（默认结论口径）：只使用 review_status=reviewed 的事件。若一条都没有，两版数字必须完全一致，
  输出「当前无可用外因，基线不变」。
- include-unreviewed（仅机制自检，不作结论）：把 unreviewed 的系数也乘进去，用来证明开关确实生效、
  并观察上界量级。md 中单独标注「不作结论」。

基线：全国月度 M2（近 6 月均值 × 全历史同月序占比，与 T002 全国层同一模型）。
不用 12 月季节 naive，因为它在 h=6 与 h=12 上评估的是同一组 (目标月, 去年同期) 对，
两个视界数字必然相同，无法回答「h=6/12 是否下降」。
分动力 4 类（ice/bev/phev/hev，phev 含增程）；total = 四类之和。
系数叠加规则：目标月命中的事件系数连乘；不引入任何新系数。
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
from pathlib import Path

TASK_DIR = Path(__file__).resolve().parents[1]
DATA = TASK_DIR.parents[2] / "data" / "retail_monthly.csv"
DEFAULT_LEDGER = TASK_DIR / "data" / "policy_ledger.csv"
OUT = TASK_DIR / "outputs"
CATS = ["ice", "bev", "phev", "hev"]
LABEL = {"total": "总量", "ice": "传统燃料", "bev": "纯电", "phev": "插混(含增程)", "hev": "常规混动"}
HORIZONS = [6, 12]


def load_ledger(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    events = []
    for r in rows:
        scope = r["scope_powertrain"]
        if scope in ("全动力", "all"):
            cats = set(CATS)
        elif scope in ("新能源", "nev") or "新能源" in scope:
            cats = {"bev", "phev"}
        elif scope in ("纯电", "bev") or "纯电" in scope:
            cats = {"bev"}
        elif scope in ("燃油", "ice") or "燃油" in scope:
            cats = {"ice"}
        else:
            raise ValueError(f"未知 scope_powertrain: {scope} ({r['event_id']})")
        events.append(dict(
            event_id=r["event_id"],
            start=r["effective_start"][:7], end=r["effective_end"][:7],
            cats=cats, mult=float(r["mult_base"]), status=r["review_status"],
            url=r["evidence_url"],
        ))
    return events


def select(events, mode):
    if mode == "strict":
        return [e for e in events if e["status"] == "reviewed"]
    return events


def mult_of(events, month, cat):
    p, hit = 1.0, 0
    for e in events:
        if e["start"] <= month <= e["end"] and cat in e["cats"]:
            p *= e["mult"]
            hit += 1
    return p, hit


def pred_m2(series, months, i, target_month, level_len=6):
    level = statistics.mean(series[i - level_len + 1:i + 1])
    overall = statistics.mean(series[0:i + 1])
    same = [series[k] for k in range(0, i + 1) if months[k][5:7] == target_month]
    if not same or not overall or overall <= 0:
        return level
    return level * statistics.mean(same) / overall


def run(series, months, events):
    """返回每个 h 的总体与受影响子集 WAPE。"""
    res = {}
    for h in HORIZONS:
        b_abs = b_act = e_abs = 0.0
        ab_abs = ab_act = ae_abs = 0.0
        n = n_aff = 0
        for i in range(0, len(months) - h):
            j = i + h
            if i - 5 < 0:
                continue
            actual = float(series[j])
            if not (actual > 0):
                continue
            base = pred_m2(series, months, i, months[j][5:7])
            p, hit = mult_of(events, months[j], "SELF")
            pred = base * p
            n += 1
            b_act += actual
            e_abs += abs(pred - actual)
            b_abs += abs(base - actual)
            if hit:
                n_aff += 1
                ab_act += actual
                ab_abs += abs(base - actual)
                ae_abs += abs(pred - actual)
        res[h] = dict(
            n_eff=n, n_affected=n_aff,
            wape_base=round(100 * b_abs / b_act, 2) if b_act else None,
            wape_exog=round(100 * e_abs / b_act, 2) if b_act else None,
            wape_base_affected=round(100 * ab_abs / ab_act, 2) if ab_act else None,
            wape_exog_affected=round(100 * ae_abs / ab_act, 2) if ab_act else None,
        )
    return res


def delta(a, b):
    if a is None or b is None:
        return None
    return round(a - b, 2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    parser.add_argument("--mode", default="both", choices=["strict", "include-unreviewed", "both"])
    args = parser.parse_args()

    rows = []
    with DATA.open(encoding="utf-8-sig", newline="") as handle:
        for r in csv.DictReader(handle):
            rows.append(r)
    months = [r["ym"] for r in rows]
    series = {c: [float(r[c]) for r in rows] for c in CATS}
    # total 用四类之和，保证基线与真实值同口径
    series["total"] = [sum(series[c][k] for c in CATS) for k in range(len(months))]

    events = load_ledger(Path(args.ledger))
    reviewed = [e for e in events if e["status"] == "reviewed"]
    modes = ["strict", "include-unreviewed"] if args.mode == "both" else [args.mode]

    out_rows = []
    summary_modes = {}
    for mode in modes:
        active = select(events, mode)
        summary_modes[mode] = {"events_used": [e["event_id"] for e in active], "by_powertrain": {}}
        for pt in ["total"] + CATS:
            evs = active if pt != "total" else active
            if pt == "total":
                # total 的系数按动力分别作用后加总；这里对每种动力各跑一次再合成
                block = {}
                for h in HORIZONS:
                    b_abs = b_act = e_abs = 0.0
                    ab_abs = ab_act = ae_abs = 0.0
                    n = n_aff = 0
                    for i in range(0, len(months) - h):
                        j = i + h
                        if i - 5 < 0:
                            continue
                        actual = series["total"][j]
                        if not (actual > 0):
                            continue
                        base = 0.0
                        pred = 0.0
                        hit = 0
                        for c in CATS:
                            cb = pred_m2(series[c], months, i, months[j][5:7])
                            p, hh = mult_of(evs, months[j], c)
                            base += cb
                            pred += cb * p
                            hit += hh
                        n += 1
                        b_act += actual
                        b_abs += abs(base - actual)
                        e_abs += abs(pred - actual)
                        if hit:
                            n_aff += 1
                            ab_act += actual
                            ab_abs += abs(base - actual)
                            ae_abs += abs(pred - actual)
                    block[h] = dict(
                        n_eff=n, n_affected=n_aff,
                        wape_base=round(100 * b_abs / b_act, 2) if b_act else None,
                        wape_exog=round(100 * e_abs / b_act, 2) if b_act else None,
                        wape_base_affected=round(100 * ab_abs / ab_act, 2) if ab_act else None,
                        wape_exog_affected=round(100 * ae_abs / ab_act, 2) if ab_act else None,
                    )
                res = block
            else:
                # 单类：把该类的系数视作作用在 "SELF" 上
                single = []
                for e in evs:
                    ee = dict(e)
                    ee["cats"] = {"SELF"} if pt in e["cats"] else set()
                    single.append(ee)
                res = run(series[pt], months, single)
            summary_modes[mode]["by_powertrain"][LABEL[pt]] = {
                f"h{h}": res[h] for h in HORIZONS}
            for h in HORIZONS:
                out_rows.append(dict(
                    mode=mode, powertrain=pt, horizon=h,
                    n_eff=res[h]["n_eff"], n_affected=res[h]["n_affected"],
                    wape_base=res[h]["wape_base"], wape_exog=res[h]["wape_exog"],
                    delta_pp=delta(res[h]["wape_exog"], res[h]["wape_base"]),
                    n_affected_eff=res[h]["n_affected"],
                    wape_base_affected=res[h]["wape_base_affected"],
                    wape_exog_affected=res[h]["wape_exog_affected"],
                    delta_affected_pp=delta(res[h]["wape_exog_affected"],
                                            res[h]["wape_base_affected"]),
                ))

    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "exog_backtest.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(out_rows[0].keys()))
        writer.writeheader()
        writer.writerows(out_rows)

    summary = dict(
        data=str(DATA.name), span=[months[0], months[-1]], months=len(months),
        ledger=str(Path(args.ledger).name),
        events_total=len(events), events_reviewed=len(reviewed),
        reviewed_ids=[e["event_id"] for e in reviewed],
        modes=summary_modes,
        baseline="全国月度 M2（近6月水平 × 全历史同月序占比）；total=四类之和；系数连乘，不引入新系数",
    )
    (OUT / "exog_backtest_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- md ----------
    def pct(v):
        return "—" if v is None else f"{v:.2f}%"

    def dpp(v):
        return "—" if v is None else f"{v:+.2f}pp"

    strict = summary_modes.get("strict", {"by_powertrain": {}})
    lines = [
        "# 有外因 vs 无外因 回测（CHRONOS-007 T009）", "",
        f"数据：`{DATA.name}`，{months[0]}~{months[-1]} 共 {len(months)} 个月。",
        "基线：全国月度 M2（近 6 月均值 × 全历史同月序占比）；有外因 = 基线 × 目标月命中事件系数（连乘）。",
        f"台账事件 {len(events)} 条，其中 **reviewed {len(reviewed)} 条**"
        f"{'：' + '、'.join(e['event_id'] for e in reviewed) if reviewed else ''}。", "",
    ]
    if not reviewed:
        lines += [
            "## 结论（严格口径）", "",
            "**当前无可用外因，基线不变。** 台账里 0 条事件通过评审（`review_status=reviewed`），",
            "严格模式不使用任何系数，两版 WAPE 逐格相同，Δ=0.00pp。", "",
        ]
    else:
        lines += ["## 结论（严格口径）", "", "使用已评审事件，见下表。", ""]
    lines += ["## 严格模式：无外因 vs 有外因（h=6 / h=12）", "",
              "| 动力 | h | 有效起点 | 受影响起点 | WAPE 无外因 | WAPE 有外因 | Δ |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for pt in ["total"] + CATS:
        for h in HORIZONS:
            a = strict["by_powertrain"].get(LABEL[pt], {}).get(f"h{h}", {})
            lines.append(f"| {LABEL[pt]} | {h} | {a.get('n_eff', '—')} | {a.get('n_affected', '—')} | "
                         f"{pct(a.get('wape_base'))} | {pct(a.get('wape_exog'))} | "
                         f"{dpp(delta(a.get('wape_exog'), a.get('wape_base')))} |")
    lines += [""]
    if "include-unreviewed" in summary_modes:
        sens = summary_modes["include-unreviewed"]
        lines += ["## 机制自检：把 unreviewed 系数也乘进去（**不作结论**）", "",
                  "仅用于证明开关生效并观察上界量级；这些系数没有实证依据，不得引用为本项目结论。", "",
                  "| 动力 | h | 受影响起点 | WAPE 无外因 | WAPE 有外因 | Δ | 受影响起点 WAPE 无→有 |",
                  "|---|---:|---:|---:|---:|---:|---:|"]
        for pt in ["total"] + CATS:
            for h in HORIZONS:
                a = sens["by_powertrain"].get(LABEL[pt], {}).get(f"h{h}", {})
                lines.append(
                    f"| {LABEL[pt]} | {h} | {a.get('n_affected', '—')} | {pct(a.get('wape_base'))} | "
                    f"{pct(a.get('wape_exog'))} | {dpp(delta(a.get('wape_exog'), a.get('wape_base')))} | "
                    f"{pct(a.get('wape_base_affected'))} → {pct(a.get('wape_exog_affected'))} |")
        lines += ["", "**注意**：事件窗口只到 2027-12，数据止于 2026-10，实际命中的目标月仅 "
                  "2026-01~2026-10；受影响起点 h=6 为 10 个、h=12 为 10 个，全样本 WAPE 会被稀释，"
                  "判断应看「受影响起点」列。", ""]
    lines += ["## 口径与局限", "",
              "- 基线固定为全国 M2，不涉及分省份额模型；外因开关尚未接入生产路径。",
              "- 未用 12 月季节 naive：它在 h=6 与 h=12 上评估同一组 (目标月, 去年同期) 对，两视界必然同值。",
              "- 系数连乘是为了让多条政策可叠加；同一政策分段生效时按分行事件处理。",
              "- `total` = 四类之和（与官方全国序列相差的燃料电池未计入，量级约 6 辆/月）。",
              "- 事件窗口外的起点系数恒为 1，因此严格模式在无评审事件时两版必然相同。", ""]
    (OUT / "exog_backtest.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(dict(events=len(events), reviewed=len(reviewed),
                          strict=summary_modes.get("strict", {})), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
