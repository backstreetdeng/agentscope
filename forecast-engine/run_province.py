# -*- coding: utf-8 -*-
"""分省预测入口：读取 outputs/forecast_{scenario}.csv（全国P50），
份额法下钻到31省，输出 outputs/province_forecast_{scenario}.csv。
两层保证：分省加总==全国（总量）；省内五类和==省总量（结构）。

开关 FORECAST_PROVINCE_ROUTING 默认开启，动力结构走 CHRONOS-008 五类路由
（燃油/纯电/插混(不含增程)/增程/油电混动：份额/绝对量按动力 × 视界选择），
并输出 province_forecast_{scenario}.meta.json 说明所用模型、窗口与数据月数；
显式设 0/false/off/no 才回退旧路径（四类口径、静态结构），此时不产生额外文件、
结果与接入前逐字节一致。
"""
import json
import os
import shutil
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ingest.ingest import load_wide  # noqa: E402
from ingest.ingest_province import load_province_wide  # noqa: E402
from province.routing import MODEL_VERSION, ROUTING_ENV, routing_enabled  # noqa: E402
from province.share_method import forecast_provinces, share_history  # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "outputs")
PTS4 = ["bev", "phev", "hev", "ice"]          # 旧路径（四类，插混含增程）
PTS5 = ["ice", "bev", "phev", "hev", "erev"]  # 五类，插混不含增程


def province_structure(window=12):
    """各省动力结构（近window月均值，归一化到和=1）。"""
    prov_total = load_province_wide("total")
    struct = pd.DataFrame(index=prov_total.columns)
    for pt in PTS4:
        prov_pt = load_province_wide(pt)
        struct[pt] = prov_pt.tail(window).mean() / prov_total.tail(window).mean()
    return struct.div(struct.sum(axis=1), axis=0)


def _archive_previous(meta_path, csv_path):
    """上一版产物不是当前版本时，复制到 outputs/archive/<旧版本>/ 保留并存。"""
    if not os.path.exists(meta_path):
        return
    try:
        with open(meta_path, encoding="utf-8") as stream:
            old = json.load(stream)
    except (OSError, ValueError):
        return
    old_version = old.get("model_version") or "legacy"
    if old_version == MODEL_VERSION:
        return
    folder = os.path.join(OUT, "archive", old_version)
    os.makedirs(folder, exist_ok=True)
    for src, name in ((csv_path, os.path.basename(csv_path)),
                      (meta_path, os.path.basename(meta_path))):
        dst = os.path.join(folder, name)
        if not os.path.exists(dst) and os.path.exists(src):
            shutil.copy2(src, dst)


def run(scenario="base"):
    fc = pd.read_csv(os.path.join(OUT, "forecast_%s.csv" % scenario), index_col=0)
    nat_fc = fc[["total_p50"]].rename(columns={"total_p50": "total"})

    nat_hist = load_wide()["total"]
    sh = share_history(load_province_wide("total"), nat_hist)
    result = forecast_provinces(nat_fc, sh)  # ym, province, total

    out_path = os.path.join(OUT, "province_forecast_%s.csv" % scenario)
    meta_path = os.path.join(OUT, "province_forecast_%s.meta.json" % scenario)

    meta = None
    if routing_enabled():
        from province.routing import apply_routing
        _archive_previous(meta_path, out_path)
        result, meta = apply_routing(result, fc, scenario)
        # 五类和 == 省总量（逐行）
        row_diff = (result[PTS5].sum(axis=1) - result["total"]).abs().max()
    else:
        struct = province_structure()
        for pt in PTS4:
            result[pt] = [t * struct.loc[p, pt]
                          for t, p in zip(result["total"], result["province"])]
        result = result[["ym", "province", "total"] + PTS4]
        row_diff = (result[PTS4].sum(axis=1) - result["total"]).abs().max()

    # 校验：分省加总 == 全国
    chk = result.groupby("ym")["total"].sum()
    ok = (chk - nat_fc["total"]).abs().max() < 1.0
    result.to_csv(out_path, index=False, encoding="utf-8-sig")
    if meta is not None:
        with open(meta_path, "w", encoding="utf-8") as stream:
            json.dump(meta, stream, ensure_ascii=False, indent=2)
    else:
        if os.path.exists(meta_path):
            os.remove(meta_path)  # 开关关闭时不保留上次路由运行的元数据，避免误导

    months = sorted(result["ym"].unique())[:12]
    window = result[result["ym"].isin(months)]
    top = window.groupby("province")["total"].sum().sort_values(ascending=False).head(5)
    print("[%s] %s~%s分省预测 -> %s (加总恒等: %s, 省内结构恒等: %.3f)" % (
        scenario, months[0], months[-1], out_path, ok, row_diff))
    if meta is None:
        print("  模型=静态结构(近12月均值，四类，插混含增程)")
    else:
        print("  模型=分省×五类路由(%s) 窗口=%d/%d月 明细=%s~%s(%d个月) 归位缩放=%.3f~%.3f" % (
            meta["model_version"],
            meta["window_rule"]["default_months"], meta["window_rule"]["short_months"],
            meta["history_span"][0], meta["history_span"][1], meta["history_months"],
            meta["reconcile"]["scale_min"], meta["reconcile"]["scale_max"]))
        short = meta["erev_handling"]["sample_insufficient"]
        print("  增程独立成类；样本不足/参考值：%s" % (
            "、".join("%s(近24月均 %.1f)" % (x["province"], x["avg_monthly_24m"])
                      for x in short) or "无"))
    for p, v in top.items():
        print("  %s: %.1f万辆" % (p, v / 1e4))
    return result


if __name__ == "__main__":
    if "--routing" in sys.argv:
        os.environ[ROUTING_ENV] = "1"
    for s in ["base", "bull", "bear"]:
        run(s)
