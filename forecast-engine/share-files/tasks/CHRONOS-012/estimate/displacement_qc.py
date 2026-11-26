# -*- coding: utf-8 -*-
"""CHRONOS-012 · 分排量抓取质量核对

检查项：
  C1 月份连续性（2005-02~2022-02 应 205 个月无缺）
  C2 分排量覆盖度（分排量合计 / 乘用车总计，按年）
  C3 年内累计自洽（累计(m) 应等于 1..m 月本月之和）
  C4 与项目分月总销量对账（口径不同，只看量级/相关/方向）
  C5 ≤1.6L 份额合理性（分母 = 分排量合计）

产出：
  outputs/displacement_qc_report.md
  outputs/displacement_missing_ledger.csv
"""
from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
TASK = HERE.parent
DATA = TASK / "data"
OUT = TASK / "outputs"
PROJ = Path(r"e:\AI\data\envs\helloagent\myproject\forecast-engine\data")


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def main():
    rows = list(csv.DictReader(open(DATA / "displacement_monthly.csv", encoding="utf-8-sig")))
    shares = list(csv.DictReader(open(OUT / "displacement_share_monthly.csv", encoding="utf-8-sig")))
    by_month: dict[str, dict] = defaultdict(dict)
    for r in rows:
        by_month[r["ym"]][r["dim_label"]] = r
    sh = {r["ym"]: r for r in shares}

    months = sorted(by_month)
    expected = [f"{y}-{m:02d}" for y in range(2005, 2023) for m in range(1, 13)
                if f"{y}-{m:02d}" <= "2022-02" and not (y == 2005 and m == 1)]
    missing = [m for m in expected if m not in by_month]
    extra = [m for m in months if m > "2022-02"]

    # C2 覆盖度（按年）
    cov = defaultdict(list)
    for ym in months:
        r = sh.get(ym)
        if r and f(r.get("disp_coverage")):
            cov[ym[:4]].append(f(r["disp_coverage"]))

    # C3 年内累计自洽
    c3 = []
    for ym in months:
        t = by_month[ym].get("乘用车总计", {})
        mtd, ytd = f(t.get("sales_mtd")), f(t.get("sales_ytd"))
        if mtd is None or ytd is None:
            continue
        y, m = ym.split("-")
        if m == "01":
            cum = mtd
        else:
            prev_ytd = f(by_month.get(f"{y}-{int(m)-1:02d}", {}).get("乘用车总计", {}).get("sales_ytd"))
            if prev_ytd is None:
                continue
            cum = prev_ytd + mtd
        c3.append((ym, ytd, cum, (ytd - cum) / cum if cum else None))

    # C5 份额
    share = [(r["ym"], f(r["share_le16"])) for r in shares if f(r.get("share_le16")) is not None]

    # C4 与项目零售总量对账
    recon = None
    proj_path = PROJ / "retail_monthly.csv"
    if proj_path.exists():
        proj = {r["ym"]: f(r["total"]) for r in csv.DictReader(open(proj_path, encoding="utf-8-sig"))}
        pairs = []
        for ym in months:
            cars = f(sh.get(ym, {}).get("cars_total"))
            p = proj.get(ym)
            if cars and p:
                pairs.append((ym, cars, p))
        if pairs:
            a = np.array([x[1] for x in pairs], float)
            b = np.array([x[2] for x in pairs], float)
            # 水平口径不可比（批发 vs 零售、乘用车 vs 全市场），再看同比相关性——
            # 若月份对齐无误，同比序列应高度相关。
            ca = {x[0]: x[1] for x in pairs}
            cb = {x[0]: x[2] for x in pairs}
            ya, yb = {}, {}
            for ym in ca:
                y, m = ym.split("-")
                p = f"{int(y)-1}-{m}"
                if p in ca and ca[p] and cb.get(p):
                    ya[ym] = (ca[ym] / ca[p] - 1) * 100
                    yb[ym] = (cb[ym] / cb[p] - 1) * 100
            ks = [k for k in ya if k in yb]
            yoy_corr = float(np.corrcoef([ya[k] for k in ks], [yb[k] for k in ks])[0, 1]) if ks else None
            recon = (pairs, float(np.corrcoef(a, b)[0, 1]), float(np.mean(a / b)),
                     min(x[0][:4] for x in pairs), max(x[0][:4] for x in pairs), yoy_corr, len(ks))

    # 台账
    ledger = []
    for m in expected:
        if m not in by_month:
            ledger.append({"ym": m, "check": "C1", "status": "missing", "detail": "页面 404，未采到"})
    for ym in months:
        r = sh.get(ym)
        if not r or f(r.get("disp_coverage")) is None:
            ledger.append({"ym": ym, "check": "C2", "status": "warn", "detail": "分排量合计缺失"})
        elif not (70 <= f(r["disp_coverage"]) <= 102):
            ledger.append({"ym": ym, "check": "C2", "status": "warn",
                           "detail": f"覆盖度异常 {f(r['disp_coverage']):.1f}%"})
    for ym, _a, _b, dev in [x for x in c3 if x[3] is not None and abs(x[3]) > 0.01]:
        ledger.append({"ym": ym, "check": "C3", "status": "warn", "detail": f"累计自洽偏离 {dev*100:.1f}%"})
    for ym, v in [x for x in share if not (30 <= x[1] <= 90)]:
        ledger.append({"ym": ym, "check": "C5", "status": "warn", "detail": f"≤1.6L 份额异常 {v:.1f}%"})
    with (OUT / "displacement_missing_ledger.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["ym", "check", "status", "detail"])
        w.writeheader()
        w.writerows(sorted(ledger, key=lambda r: (r["check"], r["ym"])))

    c3_dev = np.array([abs(x[3]) for x in c3 if x[3] is not None]) if c3 else np.array([0.0])
    sv = np.array([x[1] for x in share]) if share else np.array([0.0])

    lines = [
        "# 分排量抓取质量核对",
        "",
        f"- 长表：`data/displacement_monthly.csv`（{len(rows)} 行，{len(by_month)} 个月）",
        f"- 份额表：`outputs/displacement_share_monthly.csv`（{len(shares)} 行）",
        f"- 台账：`outputs/displacement_missing_ledger.csv`（{len(ledger)} 条）",
        "",
        "## C1 月份连续性",
        f"- 应有 {len(expected)} 个月（2005-02~2022-02），实得 {len(expected) - len(missing)} 个，缺 {len(missing)} 个",
        f"- 缺失：{missing if missing else '无'}",
        f"- 范围外多余月份：{extra if extra else '无'}",
        "",
        "## C2 分排量覆盖度（分排量合计 ÷ 乘用车总计，销售本月）",
        "",
        "| 年份 | 月数 | 均值 | 最小 | 最大 |",
        "|---|---|---|---|---|",
    ]
    for y in sorted(cov):
        v = cov[y]
        lines.append(f"| {y} | {len(v)} | {sum(v)/len(v):.2f}% | {min(v):.2f}% | {max(v):.2f}% |")
    lines += [
        "",
        "**怎么读这张表**：分排量各档只统计「有发动机排量」的车，纯电动没有排量、进口/CKD 也不进这张表，"
        "所以覆盖度天然 <100%，且随新能源占比上升而下降（2021 起降到 85% 左右）。"
        "这不是抓取错误，而是口径事实——正因如此，份额的分母必须用「分排量合计」而不是「乘用车总计」，"
        "否则水平会被逐年变化的新能源占比稀释，和结构位移混在一起。",
        "",
        "## C3 年内累计自洽（累计 vs 逐月本月之和）",
        f"- 样本 {len(c3)} 个月；平均绝对偏离 {c3_dev.mean()*100:.4f}%；最大 {c3_dev.max()*100:.4f}%",
        f"- 偏离 >1% 的月份数：{int((c3_dev > 0.01).sum())}",
        "",
        "## C4 与项目分月总销量对账（口径不同，只做量级核验）",
    ]
    if recon:
        pairs, corr, ratio, y0, y1, yoy_corr, nyoy = recon
        lines += [
            f"- 重叠区间 {y0}~{y1}，{len(pairs)} 个月",
            f"- 水平相关系数 {corr:.4f}；中汽协乘用车批发 ÷ 项目总量的平均比值 {ratio:.4f}",
            f"- **同比相关系数 {yoy_corr:.4f}**（{nyoy} 个月）",
            "- 说明：中汽协为**批发**（企业上报），项目 `retail_monthly.csv` 为**零售**；且中汽协为乘用车、项目为更宽口径。"
            "水平不要求等值，同比高度相关即说明月份对齐无误。",
        ]
    else:
        lines.append("- 未找到可比对的项目文件")
    lines += [
        "",
        "## C5 ≤1.6L 份额合理性（分母 = 分排量合计）",
        f"- 样本 {len(share)} 个月；区间 [{sv.min():.1f}%, {sv.max():.1f}%]，均值 {sv.mean():.1f}%",
        f"- 越界（<30% 或 >90%）月份数：{int(((sv < 30) | (sv > 90)).sum())}",
        "",
        "## 结论",
        "- 采集合规：只访问公开静态页面，未登录、未绕过鉴权、未使用付费源。",
        "- 已知缺口：2022-03~2022-12 无免费源，未插值。",
        "- 口径：批发、全国合计、乘用车、不分省；分排量表不含纯电动（无排量）与进口/CKD。",
    ]
    (OUT / "displacement_qc_report.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
