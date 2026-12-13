# -*- coding: utf-8 -*-
"""stage6j：车系名归一（含插混/增程变体归并）+ N4 全国×月×四类加权价格重算。

只读：data/insurance_model_energy_monthly_202201_202611.csv、public.terminal_price_4d_landing、
      D:\\...\\xl16888_full_energy_tagged.csv（旧权重对照）。
产物（016 outputs）：
  insurance_series_alias_20261213.csv        归并规则与映射明细
  insurance_weight_coverage_20261213.csv     逐月覆盖率（全样本 / 乘用车口径）
  n4_insurance_weight_20261213.{csv,json,md} 新旧权重并列加权指导价/成交价/优惠率
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6j_n4_insurance_weights.py
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPT = Path(__file__).resolve()
FE = SCRIPT.parents[3]
ROOT = FE.parent
OUT = FE / "share-files" / "tasks" / "CHRONOS-016" / "outputs"
WEIGHTS = FE / "data" / "insurance_model_energy_monthly_202201_202611.csv"
XL = Path(r"D:\work\2026\02_核心业务_智能体项目\11_外部采集信息\05_销量\零售销量\xl16888_full_energy_tagged.csv")
MONTHS = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
CLASS_LABEL = {"ice": "燃油", "bev": "纯电", "phev_erev": "插混含增程", "hev": "混动HEV"}

sys.path.insert(0, str(ROOT))
from tools.miit_tools import _load_env  # noqa: E402

import psycopg2  # noqa: E402

NOISE_TAIL = ["4S店", "最高", "最低", "报价", "促销", "特价", "优惠"]
PAREN = re.compile(r"\((进口|国产|合资|平行进口)\)$")
ENERGY_SUFFIX = [
    ("插电式混合动力", "phev_erev"), ("插电式混动", "phev_erev"), ("插电混动", "phev_erev"),
    ("增程式", "phev_erev"), ("增程", "phev_erev"), ("C-DM", "phev_erev"), ("Hi4", "phev_erev"),
    ("PHEV", "phev_erev"), ("DMI", "phev_erev"), ("DM-I", "phev_erev"), ("EM-P", "phev_erev"),
    ("DM", "phev_erev"), ("EREV", "phev_erev"), ("EMI", "phev_erev"),
    ("纯电动", "bev"), ("纯电", "bev"), ("EV", "bev"),
    ("HEV", "hev"), ("双擎", "hev"), ("混动", "hev"), ("智擎", "hev"), ("雷神", "hev"),
    ("新能源", None),
]
NON_PV_TRIM = ["货箱", "长箱", "平箱", "标箱", "厢式", "仓栅", "栏板", "载货", "轻卡",
               "微卡", "皮卡", "轻客", "客车", "中巴", "高顶", "露营车", "营运版",
               "工程车", "冷藏车", "双排", "单排"]


def norm(name: str) -> str:
    s = unicodedata.normalize("NFKC", str(name)).strip()
    return s.replace(" ", "").replace("　", "").upper()


def clean(name: str) -> str:
    s = norm(name)
    changed = True
    while changed:
        changed = False
        for tail in NOISE_TAIL:
            if s.endswith(tail) and len(s) > len(tail):
                s = s[: -len(tail)]
                changed = True
        m = PAREN.search(s)
        if m and len(s) > len(m.group(0)):
            s = s[: m.start()]
            changed = True
    return s


def split_energy(name: str) -> tuple[str, str | None]:
    s = clean(name)
    cls = None
    changed = True
    while changed:
        changed = False
        for suf, c in ENERGY_SUFFIX:
            if s.endswith(suf) and len(s) - len(suf) >= 2:
                s = s[: -len(suf)]
                cls = cls or c
                changed = True
                break
    return s, cls


def connect():
    cfg = _load_env()
    conn = psycopg2.connect(host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
                            port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
                            dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
                            user=cfg.get("NEW_CAR_PG_USER", ""),
                            password=cfg.get("NEW_CAR_PG_PASSWORD", ""), connect_timeout=8)
    conn.autocommit = True
    return conn


def wavg(values, weights):
    v = np.asarray(values, dtype=float)
    w = np.asarray(weights, dtype=float)
    m = np.isfinite(v) & (w > 0)
    return float((v[m] * w[m]).sum() / w[m].sum()) if m.any() else None


def main() -> int:
    w = pd.read_csv(WEIGHTS, encoding="utf-8-sig")
    model_cls = w.groupby(["month", "model", "class4"])["qty"].sum()
    model_all = w.groupby(["month", "model"])["qty"].sum()

    models = sorted(w["model"].dropna().astype(str).unique())
    idx_clean: dict[str, list[str]] = {}
    for m in models:
        idx_clean.setdefault(clean(m), []).append(m)
    idx_norm: dict[str, list[str]] = {}
    for m in models:
        idx_norm.setdefault(norm(m), []).append(m)

    conn = connect()
    with conn.cursor() as cur:
        cur.execute("set statement_timeout='300s'")
        cur.execute("""select month, series, trim, city, guide_price_wan, deal_price_wan,
                              coalesce(energy_est,'缺失')
                       from public.terminal_price_4d_landing
                       where month between '2026-07' and '2026-11'""")
        rows = cur.fetchall()
    conn.close()
    df = pd.DataFrame(rows, columns=["month", "series", "trim", "city", "guide", "deal", "energy_est"])
    df[["guide", "deal"]] = df[["guide", "deal"]].apply(pd.to_numeric, errors="coerce")
    df = df[(df["guide"] > 0) & (df["deal"] > 0)].copy()
    df["non_pv"] = df["trim"].fillna("").astype(str).str.contains("|".join(NON_PV_TRIM), na=False)

    def match(series: str) -> tuple[str, str, str | None, str]:
        n = norm(series)
        if n in idx_norm:
            return idx_norm[n][0], "exact", None, ""
        c = clean(series)
        if c in idx_clean:
            return idx_clean[c][0], "exact_clean", None, ""
        base, cls = split_energy(series)
        if base and base in idx_clean:
            return idx_clean[base][0], "variant_base", cls, "energy_suffix"
        if base and base in idx_norm:
            return idx_norm[base][0], "variant_base_norm", cls, "energy_suffix"
        if len(base) >= 3:
            suf = {names[0] for key, names in idx_clean.items()
                   if len(key) >= 3 and key.endswith(base) and len(key) > len(base)}
            if len(suf) == 1:
                return suf.pop(), "brand_suffix", cls, "brand_prefix"
            pre = [names[0] for key, names in idx_clean.items()
                   if len(key) >= 3 and base.startswith(key)]
            if pre:
                return max(pre, key=len), "base_prefix", cls, "prefix_strip"
            rev = {names[0] for key, names in idx_clean.items()
                   if len(base) >= 3 and key.startswith(base)}
            if len(rev) == 1:
                return rev.pop(), "base_prefix_reverse", cls, "reverse_prefix"
        return "", "no_match", cls, ""

    series_list = sorted(df["series"].dropna().astype(str).unique())
    cache = {s: match(s) for s in series_list}
    alias = pd.DataFrame([{"series": s, "model": v[0], "match_method": v[1],
                           "energy_suffix_class": v[2], "rule": v[3]} for s, v in cache.items()])
    alias["series_rows_202607_11"] = alias["series"].map(df.groupby("series")["guide"].size())
    alias["series_non_pv_rows"] = alias["series"].map(
        df[df["non_pv"]].groupby("series")["guide"].size()).fillna(0).astype(int)
    alias = alias.sort_values("series_rows_202607_11", ascending=False)
    alias.to_csv(OUT / "insurance_series_alias_20261213.csv", index=False, encoding="utf-8-sig")

    df = df.merge(alias[["series", "model", "match_method", "energy_suffix_class"]],
                  on="series", how="left")

    # 车系 → (车型, 类)：显式后缀优先；否则用该车型当月主导类
    dom = (w.groupby(["month", "model", "class4"])["qty"].sum().reset_index()
           .sort_values("qty", ascending=False).groupby(["month", "model"]).head(1)
           .set_index(["month", "model"])["class4"].to_dict())
    df["cls_used"] = [c if c else dom.get((m, mo), None)
                      for m, mo, c in zip(df["month"], df["model"], df["energy_suffix_class"])]
    df["cls_used"] = df["cls_used"].fillna("unmatched")
    df["w_ins"] = [model_cls.get((m, mo, c), np.nan) if (mo and c in CLASS_LABEL) else np.nan
                   for m, mo, c in zip(df["month"], df["model"], df["cls_used"])]

    cov = []
    for m in MONTHS:
        g = df[df["month"] == m]
        gv = g[~g["non_pv"]]
        cov.append({
            "month": m,
            "rows": int(len(g)), "rows_non_pv": int(g["non_pv"].sum()), "rows_pv": int(len(gv)),
            "matched_rows": int((g["model"] != "").sum()),
            "weighted_rows": int(g["w_ins"].fillna(0).gt(0).sum()),
            "match_pct_all": round(100 * (g["model"] != "").mean(), 2),
            "weight_cov_pct_all": round(100 * g["w_ins"].fillna(0).gt(0).mean(), 2),
            "weight_cov_pct_pv": round(100 * gv["w_ins"].fillna(0).gt(0).mean(), 2),
            "series": int(g["series"].nunique()),
            "weighted_series": int(g[g["w_ins"].fillna(0) > 0]["series"].nunique()),
        })
    cov_df = pd.DataFrame(cov)
    cov_df.to_csv(OUT / "insurance_weight_coverage_20261213.csv", index=False, encoding="utf-8-sig")
    pooled = {
        "rows": int(cov_df["rows"].sum()), "rows_pv": int(cov_df["rows_pv"].sum()),
        "weighted_rows": int(cov_df["weighted_rows"].sum()),
        "pooled_all_pct": round(100 * cov_df["weighted_rows"].sum() / cov_df["rows"].sum(), 2),
    }

    matched = df[df["model"] != ""]
    conf_rows = matched[(matched["energy_suffix_class"].isin(["bev", "phev_erev", "hev"])) &
                        matched["w_ins"].isna()]
    conflict = int(len(conf_rows))
    conflict_pct = round(100 * conflict / max(1, len(matched)), 2)
    conflict_e = int(((matched["energy_est"] == "新能源") & (matched["cls_used"] == "ice")).sum())
    conflict_e_pct = round(100 * conflict_e / max(1, len(matched)), 2)

    # 归并前后对照：旧规则（不做能源后缀剥离/品牌前后缀）
    def match_old(series: str) -> str:
        n = norm(series)
        if n in idx_norm:
            return idx_norm[n][0]
        c = clean(series)
        if c in idx_clean:
            return idx_clean[c][0]
        if len(c) >= 3:
            pre = [names[0] for key, names in idx_clean.items()
                   if len(key) >= 3 and c.startswith(key)]
            if pre:
                return max(pre, key=len)
            rev = {names[0] for key, names in idx_clean.items()
                   if len(c) >= 3 and key.startswith(c)}
            if len(rev) == 1:
                return rev.pop()
        return ""

    old_map = {s: match_old(s) for s in series_list}
    before_after = []
    for m in MONTHS:
        g = df[df["month"] == m].copy()
        g["model_old"] = g["series"].map(old_map)
        g["cls_old"] = [dom.get((mm, mo)) if mo else None
                        for mm, mo in zip(g["month"], g["model_old"])]
        g["w_old"] = [model_cls.get((mm, mo, c), np.nan) if (mo and c) else np.nan
                      for mm, mo, c in zip(g["month"], g["model_old"], g["cls_old"])]
        gp = g[~g["non_pv"]]
        before_after.append({
            "month": m,
            "old_match_pct": round(100 * (g["model_old"] != "").mean(), 2),
            "new_match_pct": round(100 * (g["model"] != "").mean(), 2),
            "old_cov_all_pct": round(100 * g["w_old"].fillna(0).gt(0).mean(), 2),
            "new_cov_all_pct": round(100 * g["w_ins"].fillna(0).gt(0).mean(), 2),
            "old_cov_pv_pct": round(100 * gp["w_old"].fillna(0).gt(0).mean(), 2),
            "new_cov_pv_pct": round(100 * gp["w_ins"].fillna(0).gt(0).mean(), 2),
        })

    # ---------- 上险权重：车型×类 价格（行均值）→ 类加权 ----------
    mp = (matched.groupby(["month", "model", "cls_used"], as_index=False)
          .agg(guide=("guide", "mean"), deal=("deal", "mean"), rows=("guide", "size")))
    mp["disc"] = 1 - mp["deal"] / mp["guide"]
    mp["w_ins"] = [model_cls.get((m, mo, c), np.nan) for m, mo, c in
                   zip(mp["month"], mp["model"], mp["cls_used"])]
    mp = mp[mp["w_ins"].fillna(0) > 0]

    by_class = []
    for m in MONTHS:
        for cls in CLASS_LABEL:
            g = mp[(mp["month"] == m) & (mp["cls_used"] == cls)]
            if len(g) == 0:
                continue
            by_class.append({
                "month": m, "class": cls, "class_label": CLASS_LABEL[cls],
                "models": int(len(g)),
                "guide_ins_w": round(wavg(g["guide"], g["w_ins"]), 3),
                "deal_ins_w": round(wavg(g["deal"], g["w_ins"]), 3),
                "disc_ins_w": round(wavg(g["disc"], g["w_ins"]), 4),
                "weight_mass_10k": round(float(g["w_ins"].sum()) / 1e4, 2),
            })
    biz = pd.DataFrame(by_class)
    biz.to_csv(OUT / "n4_insurance_weight_20261213.csv", index=False, encoding="utf-8-sig")

    # ---------- xl 权重：车型×月 价格 → 全国加权与同模型对比 ----------
    xl = pd.read_csv(XL, encoding="utf-8-sig")
    xl["销量"] = pd.to_numeric(xl["销量"], errors="coerce").fillna(0)
    w_xl = xl.groupby(["月份", "车型"])["销量"].sum()
    xmap = pd.read_csv(OUT / "series_model_norm_20261214.csv")[["series", "xl_model"]]
    df = df.merge(xmap, on="series", how="left")
    xm = df[df["xl_model"].notna()].groupby(["month", "xl_model"], as_index=False).agg(
        guide=("guide", "mean"), deal=("deal", "mean"))
    xm["w_xl"] = [w_xl.get((m, x), np.nan) for m, x in zip(xm["month"], xm["xl_model"])]
    xm = xm[xm["w_xl"].fillna(0) > 0]
    xm["disc"] = 1 - xm["deal"] / xm["guide"]

    arm = []
    for m in MONTHS:
        gi = mp[mp["month"] == m]
        gx = xm[xm["month"] == m]
        arm.append({
            "month": m,
            "ins_models": int(len(gi)), "ins_guide_w": round(wavg(gi["guide"], gi["w_ins"]), 3) if len(gi) else None,
            "ins_deal_w": round(wavg(gi["deal"], gi["w_ins"]), 3) if len(gi) else None,
            "ins_disc_w": round(wavg(gi["disc"], gi["w_ins"]), 4) if len(gi) else None,
            "ins_mass_10k": round(float(gi["w_ins"].sum()) / 1e4, 2) if len(gi) else None,
            "xl_models": int(len(gx)), "xl_guide_w": round(wavg(gx["guide"], gx["w_xl"]), 3) if len(gx) else None,
            "xl_deal_w": round(wavg(gx["deal"], gx["w_xl"]), 3) if len(gx) else None,
            "xl_disc_w": round(wavg(gx["disc"], gx["w_xl"]), 4) if len(gx) else None,
            "xl_mass_10k": round(float(gx["w_xl"].sum()) / 1e4, 2) if len(gx) else None,
            "guide_delta_pct": (round(100 * (wavg(gi["guide"], gi["w_ins"]) /
                                             wavg(gx["guide"], gx["w_xl"]) - 1), 2)
                                if len(gi) and len(gx) else None),
        })

    # 车型级权重对照（同车型名、同月），用于判断差异性质
    common = mp.merge(xm, left_on=["month", "model"], right_on=["month", "xl_model"],
                      suffixes=("_ins", "_xl"))
    model_cmp = []
    for m in MONTHS:
        g = common[common["month"] == m]
        if len(g) == 0:
            continue
        model_cmp.append({
            "month": m, "common_models": int(len(g)),
            "w_median_ratio": round(float((g["w_ins"] / g["w_xl"]).median()), 3),
            "w_corr": round(float(np.corrcoef(g["w_ins"], g["w_xl"])[0, 1]), 3) if len(g) > 2 else None,
            "outlier_models_gt10x": int((g["w_ins"] / g["w_xl"] > 10).sum() +
                                        (g["w_xl"] / g["w_ins"] > 10).sum()),
            "delta_excl_outlier_pct": (
                round(100 * (wavg(g.loc[(g["w_ins"] / g["w_xl"] < 10) & (g["w_xl"] / g["w_ins"] < 10), "guide_ins"],
                                   g.loc[(g["w_ins"] / g["w_xl"] < 10) & (g["w_xl"] / g["w_ins"] < 10), "w_ins"]) /
                           wavg(g.loc[(g["w_ins"] / g["w_xl"] < 10) & (g["w_xl"] / g["w_ins"] < 10), "guide_xl"],
                                g.loc[(g["w_ins"] / g["w_xl"] < 10) & (g["w_xl"] / g["w_ins"] < 10), "w_xl"]) - 1), 2)
                if len(g) else None),
        })

    outliers = common.reindex((common["w_xl"] - common["w_ins"]).abs().sort_values(ascending=False).index).head(8)
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "scope": {"months": MONTHS, "geography": "全国（车系行均值→车型×类均值→按销量加权）",
                  "weight_primary": "上险 data/insurance_model_energy_monthly_202201_202611.csv",
                  "weight_reference": "xl16888_full_energy_tagged.csv（旧 N4 权重，2026-10 截止）"},
        "definition": {
            "guide_weighted": "车型×类 月均指导价，按该 (月,车型,类) 上险销量加权",
            "deal_weighted": "同上，成交价",
            "discount_rate": "1 − 成交/指导（车型×类均值后加权）",
            "variant_merge": "整名→去噪→剥离插混/增程/纯电/HEV 后缀回基名→品牌前后缀；显式后缀决定类",
            "non_pv": "trim 含货箱/长箱/平箱/轻客/客车/露营车/营运版等判非乘用车，不进乘用车口径分母",
            "dedupe": "同一 (月,车型,类) 只计一次权重，避免「途岳/途岳4S店」重复加权",
        },
        "coverage": cov,
        "coverage_pooled": pooled,
        "energy_conflict_pct": conflict_pct,
        "energy_conflict_definition": "车系名带新能源后缀、但命中车型该月无该类销量的行 / 已匹配行",
        "energy_conflict_est_pct": conflict_e_pct,
        "energy_conflict_est_definition": "终端 energy_est=新能源、但命中车型取类为燃油 的行 / 已匹配行（与旧 4.71% 同定义）",
        "before_after": before_after,
        "by_class_insurance": by_class,
        "arm_compare": arm,
        "model_weight_compare": model_cmp,
        "outlier_models": outliers[["month", "model", "w_ins", "w_xl", "guide_ins"]].to_dict(orient="records"),
        "limitations": [
            "终端价表只采 23~39 城（2026-11 为 28 城），加权价仅代表被采车系子集",
            "上险无省/市/款型，只能全国+车系级；2026-12 无权重",
            "非乘用车（皮卡/轻客/微卡）无上险权重，按 trim 关键字剔除并单独计数",
            "xl 对照为旧口径（2026-10 截止），AMG/M 等衍生车系在 xl 中被赋全系销量，权重不可比",
        ],
    }
    (OUT / "n4_insurance_weight_20261213.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    md = ["# N4 全国×月×四类加权价格：上险权重（新）vs xl16888（旧，2026-07~11）", "",
          "- 只读重算；单位万元；优惠率 = 1 − 成交/指导；同一 (月,车型,类) 权重只计一次。",
          "- 上险权重由 `data/insurance_model_energy_monthly_202201_202611.csv` 提供（2022-01~2026-11）。", "",
          "## 覆盖率（终端行）", "",
          "| 月 | 行数 | 非乘用车行 | 匹配行 | 有权重行 | 全样本覆盖 | 乘用车口径覆盖 |",
          "|---|---:|---:|---:|---:|---:|---:|"]
    for r in cov:
        md.append("| %s | %d | %d | %d | %d | %.1f%% | %.1f%% |" % (
            r["month"], r["rows"], r["rows_non_pv"], r["matched_rows"], r["weighted_rows"],
            r["weight_cov_pct_all"], r["weight_cov_pct_pv"]))
    md += ["", "合并 5 个月：全样本 %.2f%%；能源冲突（后缀无对应类）%.2f%%，energy_est 冲突 %.2f%%。"
           % (pooled["pooled_all_pct"], conflict_pct, conflict_e_pct), "",
           "## 归并前后对照", "",
           "| 月 | 旧匹配率 | 新匹配率 | 旧覆盖(全) | 新覆盖(全) | 旧覆盖(乘用车) | 新覆盖(乘用车) |",
           "|---|---:|---:|---:|---:|---:|---:|"]
    for r in before_after:
        md.append("| %s | %.2f%% | %.2f%% | %.2f%% | %.2f%% | %.2f%% | %.2f%% |" % (
            r["month"], r["old_match_pct"], r["new_match_pct"], r["old_cov_all_pct"],
            r["new_cov_all_pct"], r["old_cov_pv_pct"], r["new_cov_pv_pct"]))
    md += ["", "## 上险权重：加权指导价 / 成交价 / 优惠率", "",
           "| 月 | 类 | 车型数 | 指导价 | 成交价 | 优惠率 | 权重(万辆) |",
           "|---|---|---:|---:|---:|---:|---:|"]
    for r in by_class:
        md.append("| %s | %s | %d | %.2f | %.2f | %.2f%% | %.1f |" % (
            r["month"], r["class_label"], r["models"], r["guide_ins_w"], r["deal_ins_w"],
            100 * r["disc_ins_w"], r["weight_mass_10k"]))
    md += ["", "## 权重源对照（全国加权指导价）", "",
           "| 月 | 上险(车型) | 上险加权 | xl(车型) | xl 加权 | 差 |", "|---|---:|---:|---:|---:|---:|"]
    for r in arm:
        md.append("| %s | %d | %s | %d | %s | %s |" % (
            r["month"], r["ins_models"],
            "—" if r["ins_guide_w"] is None else "%.2f" % r["ins_guide_w"],
            r["xl_models"],
            "—" if r["xl_guide_w"] is None else "%.2f" % r["xl_guide_w"],
            "—" if r["guide_delta_pct"] is None else "%.2f%%" % r["guide_delta_pct"]))
    md += ["", "## 车型级权重对照（判断差异性质）", "",
           "| 月 | 共同车型 | 权重中位比 | 相关 | >10 倍离群 | 剔除离群后价差 |",
           "|---|---:|---:|---:|---:|---:|"]
    for r in model_cmp:
        md.append("| %s | %d | %.3f | %s | %d | %s |" % (
            r["month"], r["common_models"], r["w_median_ratio"],
            "—" if r["w_corr"] is None else "%.3f" % r["w_corr"],
            r["outlier_models_gt10x"],
            "—" if r["delta_excl_outlier_pct"] is None else "%.2f%%" % r["delta_excl_outlier_pct"]))
    md += ["", "## 边界", ""] + ["- %s" % x for x in payload["limitations"]]
    (OUT / "n4_insurance_weight_20261213.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print(cov_df.to_string(index=False))
    print("pooled", pooled, "conflict_pct", conflict_pct)
    print(biz.to_string(index=False))
    print(pd.DataFrame(arm).to_string(index=False))
    print(pd.DataFrame(model_cmp).to_string(index=False))
    print("alias methods:", alias["match_method"].value_counts().to_dict())
    return 0


if __name__ == "__main__":
    sys.exit(main())
