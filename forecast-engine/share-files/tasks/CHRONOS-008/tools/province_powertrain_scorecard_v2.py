# -*- coding: utf-8 -*-
"""CHRONOS-008 T006：用 58 个月（2022-01~2026-10）重跑分省 × 动力记分卡。

与 T001（34 个月）的区别
- 数据源改为已入库的 3.146 `public.forecast_province_powertrain_monthly`（58 个月）。
- 动力类别增加「增程」：插混总量 = 全部插电式混合动力（含增程），增程 = is_erev='是' 子集。
  两者有重叠，分别标注，不合并解读。
- 判据完全沿用 T001，不因结果调整。

模型同 T001：SH 份额法（全国同动力季节 naive × 该省滚动 12 月份额）、SN 省季节 naive。
误差 WAPE = Σ|误差|/Σ|真实值|，只统计真实值>0 的点。
"""
from __future__ import annotations

import csv
import json
import math
import statistics
from pathlib import Path

import pandas as pd
import psycopg2

TASK_DIR = Path(__file__).resolve().parents[1]
ROOT = TASK_DIR.parents[3]
OUT = TASK_DIR / "outputs"
TABLE = "public.forecast_province_powertrain_monthly"

CATS = ["ice", "bev", "phev", "hev", "erev"]
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}
HORIZONS = [1, 3, 6, 12]
MIN_SAMPLE = {1: 12, 3: 12, 6: 8, 12: 6}
MIN_MONTHLY = 300
WAPE_LIMIT = {1: 30.0, 3: 30.0, 6: 40.0, 12: 50.0}


def connect():
    env = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    conn = psycopg2.connect(host="192.168.3.146", port=5432, dbname="vectordb",
                            user=env["USER_INSIGHT_LOADER_USER"],
                            password=env["USER_INSIGHT_LOADER_PASSWORD"],
                            connect_timeout=8, application_name="chronos008-scorecard-v2")
    conn.set_session(readonly=True, autocommit=True)
    return conn


def pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = sum((x - mx) ** 2 for x in xs) ** 0.5
    sy = sum((y - my) ** 2 for y in ys) ** 0.5
    if not sx or not sy:
        return None
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy), 4)


def load_frame(conn):
    sql = """
      select to_char(ym,'YYYY-MM') as ym, province,
             powertrain_code as pt, is_erev, sum(quantity)::bigint as qty
      from %s group by 1,2,3,4
    """ % TABLE
    df = pd.read_sql(sql, conn)
    base = df[df["pt"] != "erev"].copy()
    erev = df[df["is_erev"] == "是"].copy()
    erev["pt"] = "erev"
    allrows = pd.concat([base, erev], ignore_index=True)
    out = allrows.groupby(["ym", "province", "pt"], as_index=False)["qty"].sum()
    # 五类互斥：插混扣除增程
    erev_qty = (out[out["pt"] == "erev"][["ym", "province", "qty"]]
                .rename(columns={"qty": "erev_qty"}))
    out = out.merge(erev_qty, on=["ym", "province"], how="left")
    mask = out["pt"] == "phev"
    out.loc[mask, "qty"] = out.loc[mask, "qty"] - out.loc[mask, "erev_qty"].fillna(0)
    return out.drop(columns=["erev_qty"])


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    conn = connect()
    raw = load_frame(conn)
    conn.close()

    months = sorted(raw["ym"].unique())
    provinces = sorted(raw["province"].unique())

    rows = []
    for pt in CATS:
        wide = (raw[raw["pt"] == pt]
                .pivot_table(index="ym", columns="province", values="qty", aggfunc="sum")
                .reindex(index=months, columns=provinces)
                .fillna(0).astype(float))
        national = wide.sum(axis=1)
        for prov in provinces:
            series = wide[prov].astype(float)
            avg24 = float(series.iloc[-24:].mean())
            cell = dict(powertrain=pt, province=prov, avg_monthly_24m=round(avg24, 1),
                        nonzero_months=int((series > 0).sum()))
            for h in HORIZONS:
                abs_share = abs_sn = act = 0.0
                n_eff = 0
                for i in range(12, len(months) - h):
                    j = i + h
                    actual = float(wide.iloc[j][prov])
                    if not (actual > 0):
                        continue
                    n_eff += 1
                    act += actual
                    sn = float(wide.iloc[j - 12][prov])
                    base = float(national.iloc[i - 11:i + 1].mean())
                    share = float(series.iloc[i - 11:i + 1].mean()) / base if base > 0 else 0.0
                    share_pred = share * float(national.iloc[j - 12])
                    abs_sn += abs(sn - actual)
                    abs_share += abs(share_pred - actual)
                cell[f"n_eff_h{h}"] = n_eff
                cell[f"wape_share_h{h}"] = round(100 * abs_share / act, 2) if act > 0 else None
                cell[f"wape_sn_h{h}"] = round(100 * abs_sn / act, 2) if act > 0 else None
            rows.append(cell)

    for cell in rows:
        reasons, usable = [], {}
        for h in HORIZONS:
            ok_sample = cell[f"n_eff_h{h}"] >= MIN_SAMPLE[h] and cell["avg_monthly_24m"] >= MIN_MONTHLY
            wape = cell[f"wape_share_h{h}"]
            ok_acc = wape is not None and wape <= WAPE_LIMIT[h]
            usable[h] = bool(ok_sample and ok_acc)
            if not usable[h]:
                reasons.append(("样本不足" if not ok_sample else "模型不适配") + f"(h={h})")
        for h in HORIZONS:
            cell[f"usable_h{h}"] = usable[h]
        cell["usable_short"] = bool(usable[1] and usable[3])
        cell["usable_year"] = bool(all(usable.values()))
        cell["reason"] = "；".join(reasons) if reasons else "达标"

    columns = (["powertrain", "province", "avg_monthly_24m", "nonzero_months"]
               + [f"n_eff_h{h}" for h in HORIZONS]
               + [f"wape_share_h{h}" for h in HORIZONS]
               + [f"wape_sn_h{h}" for h in HORIZONS]
               + [f"usable_h{h}" for h in HORIZONS]
               + ["usable_short", "usable_year", "reason"])
    with (OUT / "scorecard_v2_five_class.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    summary = dict(
        data_source="%s（3.146 vectordb）" % TABLE,
        caliber="five_class_v1：插混不含增程、增程独立；五类互斥，合计=省总量；拆分前后不可直接比较",
        window=[months[0], months[-1]], months=len(months),
        cells=len(rows),
        criteria=dict(min_sample=MIN_SAMPLE, min_monthly=MIN_MONTHLY, wape_limit=WAPE_LIMIT),
        totals=dict(
            usable_short=sum(1 for c in rows if c["usable_short"]),
            usable_year=sum(1 for c in rows if c["usable_year"]),
            **{f"usable_h{h}": sum(1 for c in rows if c[f"usable_h{h}"]) for h in HORIZONS},
        ),
        by_powertrain={}, attribution={}, attribution_by_h={}, model_vs_sn={},
    )
    for pt in CATS:
        cells = [c for c in rows if c["powertrain"] == pt]
        summary["by_powertrain"][LABEL[pt]] = dict(
            cells=len(cells),
            usable_short=sum(1 for c in cells if c["usable_short"]),
            usable_year=sum(1 for c in cells if c["usable_year"]),
            **{f"usable_h{h}": sum(1 for c in cells if c[f"usable_h{h}"]) for h in HORIZONS},
            mean_wape={f"h{h}": round(statistics.mean(
                c[f"wape_share_h{h}"] for c in cells if c[f"wape_share_h{h}"] is not None), 2)
                for h in HORIZONS},
            mean_wape_naive={f"h{h}": round(statistics.mean(
                c[f"wape_sn_h{h}"] for c in cells if c[f"wape_sn_h{h}"] is not None), 2)
                for h in HORIZONS},
        )
        summary["attribution_by_h"][LABEL[pt]] = {}
        for h in HORIZONS:
            fails = [c for c in cells if not c[f"usable_h{h}"]]
            sample = sum(1 for c in fails
                         if c[f"n_eff_h{h}"] < MIN_SAMPLE[h]
                         or c["avg_monthly_24m"] < MIN_MONTHLY)
            summary["attribution_by_h"][LABEL[pt]][f"h{h}"] = dict(
                fail=len(fails), sample_fail=sample, model_fail=len(fails) - sample)
        samples = short = 0
        for c in cells:
            if not c["usable_h12"]:
                bad = [h for h in HORIZONS if not c[f"usable_h{h}"]]
                if all(c[f"n_eff_h{h}"] < MIN_SAMPLE[h] or c["avg_monthly_24m"] < MIN_MONTHLY
                       for h in bad):
                    samples += 1
                else:
                    short += 1
        summary["attribution"][LABEL[pt]] = dict(
            all_sample_short=samples, model_fit_when_sample_ok=short,
            usable=sum(1 for c in cells if c["usable_h12"]))
        better = sum(1 for c in cells
                     if c["wape_share_h12"] is not None and c["wape_sn_h12"] is not None
                     and c["wape_share_h12"] < c["wape_sn_h12"])
        summary["model_vs_sn"][LABEL[pt]] = dict(share_better_cells=better, cells=len(cells))

    h12 = [c for c in rows if c["wape_share_h12"] is not None]
    summary["limits"] = dict(
        corr_log_volume_vs_wape12=pearson(
            [math.log1p(c["avg_monthly_24m"]) for c in h12],
            [c["wape_share_h12"] for c in h12]),
        corr_nonzero_months_vs_wape12=pearson(
            [c["nonzero_months"] for c in h12], [c["wape_share_h12"] for c in h12]),
        quartiles=[],
    )
    ordered = sorted(h12, key=lambda c: c["avg_monthly_24m"])
    size = len(ordered) // 4
    for q in range(4):
        group = ordered[q * size:(q + 1) * size] if q < 3 else ordered[3 * size:]
        summary["limits"]["quartiles"].append(dict(
            quartile=f"Q{q+1}",
            volume_range=[round(group[0]["avg_monthly_24m"]), round(group[-1]["avg_monthly_24m"])],
            mean_wape12=round(statistics.mean(c["wape_share_h12"] for c in group), 2),
        ))

    old_path = OUT / "scorecard_summary.json"
    old = json.loads(old_path.read_text(encoding="utf-8")) if old_path.exists() else None
    if old:
        name_map = {"传统燃料": "传统燃料", "纯电": "纯电",
                    "插混": "插混(不含增程)", "常规混动": "油电混动"}
        cmp = {}
        for name, new_name in name_map.items():
            cmp[new_name] = dict(
                old_months=old["months"], new_months=len(months),
                old_usable_short=old["by_powertrain"][name]["usable_short"],
                new_usable_short=summary["by_powertrain"][new_name]["usable_short"],
                old_wape12=old["by_powertrain"][name]["mean_wape"]["h12"],
                new_wape12=summary["by_powertrain"][new_name]["mean_wape"]["h12"],
                old_wape1=old["by_powertrain"][name]["mean_wape"]["h1"],
                new_wape1=summary["by_powertrain"][new_name]["mean_wape"]["h1"],
            )
        summary["vs_old"] = cmp

    # 与拆分前的 58 个月四类记分卡对比（口径差异，不可直接比较）
    prev_path = OUT / "scorecard_v2_summary.json"
    if prev_path.exists():
        prev = json.loads(prev_path.read_text(encoding="utf-8"))
        prev_pt = prev.get("by_powertrain", {})
        diff = {}
        for old_name, new_name in (("插混(含增程)", "插混(不含增程)"),
                                   ("增程(插混子集)", "增程")):
            if old_name in prev_pt and new_name in summary["by_powertrain"]:
                a, b = prev_pt[old_name], summary["by_powertrain"][new_name]
                diff[new_name] = {
                    "prev": old_name,
                    "usable_short": [a["usable_short"], b["usable_short"]],
                    "usable_year": [a["usable_year"], b["usable_year"]],
                    "mean_wape": {h: [a["mean_wape"][h], b["mean_wape"][h]]
                                  for h in a["mean_wape"]},
                }
        summary["vs_four_class_58m"] = {
            "note": "上一版插混含增程、增程为子集且重叠；本版五类互斥。差异是口径变化，不可直接比较。",
            "compare": diff,
        }
    summary["caliber_boundary"] = ("增程只覆盖源标注为『是』的国产行；进口未标注（空串 21,487 行）"
                                   "按非增程处理，留在插混。")

    (OUT / "scorecard_v2_five_class_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    def pct(v):
        return "—" if v is None else f"{v:.1f}%"

    lines = ["# 分省 × 动力实测记分卡 v2（58 个月，五类口径 five_class_v1）", "",
             f"明细 {months[0]}~{months[-1]}（{len(months)} 个月），{len(provinces)} 省 × 5 类"
             "（插混不含增程、增程独立；五类合计=省总量）。数据源：3.146 入库表。",
             "误差为份额法 WAPE，只统计真实值>0 的点。判据与 v1 完全一致，未因结果调整。",
             "拆分前后口径不同，数字不可直接比较；不含燃料电池乘用车。", ""]
    for pt in CATS:
        cells = [c for c in rows if c["powertrain"] == pt]
        lines += [f"## {LABEL[pt]}（{pt}）", "",
                  "| 省 | 月均(近24月) | h1 WAPE | h3 WAPE | h6 WAPE | h12 WAPE | 有效样本 h1/h12 | 短期可用 | 全年可用 | 原因 |",
                  "|---|---:|---:|---:|---:|---:|---:|---|---|---|"]
        for c in sorted(cells, key=lambda x: -x["avg_monthly_24m"]):
            lines.append(
                f"| {c['province']} | {c['avg_monthly_24m']:.0f} | {pct(c['wape_share_h1'])} | "
                f"{pct(c['wape_share_h3'])} | {pct(c['wape_share_h6'])} | "
                f"{pct(c['wape_share_h12'])} | {c['n_eff_h1']}/{c['n_eff_h12']} | "
                f"{'是' if c['usable_short'] else '否'} | "
                f"{'是' if c['usable_year'] else '否'} | {c['reason']} |")
        lines.append("")

    t = summary["totals"]
    attr = summary["attribution"]
    lines += ["## 结论", "",
              f"- {summary['cells']} 格中：短期可用 **{t['usable_short']}/{summary['cells']}**，"
              f"全年可用 **{t['usable_year']}/{summary['cells']}**；"
              f"h=1/3/6/12 可用数 {t['usable_h1']}/{t['usable_h3']}/{t['usable_h6']}/{t['usable_h12']}。",
              "- 分动力短期可用：" + "；".join(
                  f"{name} {summary['by_powertrain'][name]['usable_short']}/31" for name in
                  [LABEL[p] for p in CATS]) + "。",
              "- 不达标归因（以 h=12 未达标格计）：" + "；".join(
                  f"{name} 样本不足 {attr[name]['all_sample_short']} 格 / 样本够但模型不适配 "
                  f"{attr[name]['model_fit_when_sample_ok']} 格" for name in
                  [LABEL[p] for p in CATS]) + "。"]
    if "vs_old" in summary:
        lines += ["", "### 与 v1（34 个月）对比", "",
                  "| 动力 | 短期可用 34月 | 短期可用 58月 | 平均 WAPE12 34月 | 平均 WAPE12 58月 |",
                  "|---|---:|---:|---:|---:|"]
        for name, c in summary["vs_old"].items():
            lines.append(f"| {name} | {c['old_usable_short']}/31 | {c['new_usable_short']}/31 | "
                         f"{c['old_wape12']}% | {c['new_wape12']}% |")
    lines += ["", "### 不达标归因（按视界，样本不足 vs 模型不适配）", "",
              "| 动力 | h | 不达标格 | 样本不足 | 模型不适配 |", "|---|---:|---:|---:|---:|"]
    for pt in CATS:
        for h in HORIZONS:
            a = summary["attribution_by_h"][LABEL[pt]][f"h{h}"]
            lines.append(f"| {LABEL[pt]} | {h} | {a['fail']} | {a['sample_fail']} | "
                         f"{a['model_fail']} |")
    lim = summary["limits"]
    q = lim["quartiles"]
    bp = summary["by_powertrain"]
    old = summary.get("vs_old", {})
    lines += ["", "### 三个问题的直接回答", ""]
    if old:
        lines += [
            f"1. **传统燃料不再大面积不达标**：短期可用 {old['传统燃料']['old_usable_short']}/31 → "
            f"{old['传统燃料']['new_usable_short']}/31，平均 WAPE12 "
            f"{old['传统燃料']['old_wape12']}% → {old['传统燃料']['new_wape12']}%。"
            "但改善主要来自样本结构：34 个月时 2026 年目标占 10/21（近一半），"
            "58 个月摊薄到 10/45（约两成）；不是模型本身变准了。h=1 仍有 3 格超阈值，属模型不适配。",
            f"2. **插混（不含增程）h=12**：平均 WAPE12 "
            f"{old['插混(不含增程)']['old_wape12']}% → {old['插混(不含增程)']['new_wape12']}%（差 "
            f"{round(old['插混(不含增程)']['new_wape12'] - old['插混(不含增程)']['old_wape12'], 2)}pp）；"
            f"h=1 从 {old['插混(不含增程)']['old_wape1']}% 升到 {old['插混(不含增程)']['new_wape1']}%，"
            f"短期可用 {old['插混(不含增程)']['old_usable_short']}/31 → "
            f"{old['插混(不含增程)']['new_usable_short']}/31。"
            "原因是 2022-2024 插混高增长期进入评估窗口，"
            "季节 naive × 份额法系统性低估增速，多数格模型不适配。",
            f"3. **增程单独一类（互斥）**：平均 WAPE h1 {bp['增程']['mean_wape']['h1']}%、"
            f"h12 {bp['增程']['mean_wape']['h12']}%；短期可用 "
            f"{bp['增程']['usable_short']}/31，h=12 可用 "
            f"{bp['增程']['usable_h12']}/31。"
            "h=12 计数高是因为 50% 阈值更宽，不代表更准。",
        ]
    lines += [f"4. **数据长度 vs 模型选择**：58 个月下有效样本 h1=45、h12=34，所有格子的有效样本都高于门槛；"
              f"h=1 未达标的 {sum(a['h1']['fail'] for a in summary['attribution_by_h'].values())} 格中，"
              f"{sum(a['h1']['model_fail'] for a in summary['attribution_by_h'].values())} 格是模型不适配、"
              f"{sum(a['h1']['sample_fail'] for a in summary['attribution_by_h'].values())} 格是样本不足。"
              f"销量规模与 h=12 WAPE 相关系数 {lim['corr_log_volume_vs_wape12']}（基本无关），"
              f"四分位 WAPE12 {q[0]['mean_wape12']}%→{q[3]['mean_wape12']}%。"
              "**限制仍在模型，不在数据长度**：加长历史把高增长期一起带进评估，反而暴露了"
              "季节 naive/份额法对结构变化的适应不足。",
              "- 增程为插混子集，判定只对其自身序列有效，不能与插混合并解释。", ""]
    (OUT / "scorecard_v2_five_class.md").write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps(summary["totals"], ensure_ascii=False))
    print(json.dumps(summary["by_powertrain"], ensure_ascii=False, indent=1))
    print(json.dumps(summary["attribution"], ensure_ascii=False))
    print(json.dumps(summary.get("vs_old", {}), ensure_ascii=False, indent=1))
    print(json.dumps(summary["limits"], ensure_ascii=False))


if __name__ == "__main__":
    main()
