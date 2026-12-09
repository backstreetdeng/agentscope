# -*- coding: utf-8 -*-
"""分省预测入口：读取 outputs/forecast_{scenario}.csv（全国P50），
份额法下钻到31省，输出 outputs/province_forecast_{scenario}.csv。
两层保证：分省加总==全国（总量）；省内四类和==省总量（结构）；任一层不成立即报错，
不落盘、不静默通过。三情景产物 SHA256 相同：有经核验(T1)政策系数时直接报错（情景未生效）；
无 T1 系数时属政策敏感性工具的预期状态（三情景同值），只提示不报错，与 run_forecast.py 一致。

口径（2026-12-04）：四类 ice/bev/phev(含增程)/hev，与全国 M2 一致。
开关 FORECAST_PROVINCE_ROUTING 默认开启，动力结构走 CHRONOS-008 四类路由
（燃油/纯电/插混(含增程)/油电混动：份额/绝对量按动力 × 视界选择），
并输出 province_forecast_{scenario}.meta.json 说明所用模型、窗口与数据月数；
显式设 0/false/off/no 才回退旧路径（静态结构近 12 月均值），此时不产生额外文件。
"""
import hashlib
import json
import os
import shutil
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from events.adjust import is_reviewed, load_events  # noqa: E402
from ingest.ingest import load_wide  # noqa: E402
from ingest.ingest_province import load_province_wide  # noqa: E402
from province.routing import MODEL_VERSION, ROUTING_ENV, routing_enabled  # noqa: E402
from province.share_method import forecast_provinces, share_history  # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "outputs")
EVENTS_PATH = os.path.join(BASE, "data", "events.csv")
PTS4 = ["ice", "bev", "phev", "hev"]          # 四类，插混含增程（全国与省层一致）
SCENARIOS = ("base", "bull", "bear")
IDENTITY_TOLERANCE = 1.0  # 辆；浮点求和允许的尾差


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


def province_path(scenario):
    return os.path.join(OUT, "province_forecast_%s.csv" % scenario)


def scenario_digests():
    """返回三情景省层产物的 SHA256；缺文件直接报错。"""
    digests = {}
    for scenario in SCENARIOS:
        path = province_path(scenario)
        if not os.path.exists(path):
            raise RuntimeError("缺少省层情景产物：%s（请先跑该情景）" % path)
        with open(path, "rb") as stream:
            digests[scenario] = hashlib.sha256(stream.read()).hexdigest()
    return digests


def assert_scenarios_distinct():
    """三情景省层产物必须互不相同；相同说明系数/情景未生效，拒绝静默通过。"""
    digests = scenario_digests()
    if len(set(digests.values())) != len(SCENARIOS):
        groups = {}
        for scenario, digest in digests.items():
            groups.setdefault(digest, []).append(scenario)
        duplicates = "；".join(
            "%s 相同（sha256=%s）" % ("/".join(items), digest[:12])
            for digest, items in groups.items() if len(items) > 1
        )
        raise RuntimeError("三情景省层产物内容完全相同，情景未生效：%s" % duplicates)
    return digests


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
        # 四类和 == 省总量（逐行）
        row_diff = (result[PTS4].sum(axis=1) - result["total"]).abs().max()
    else:
        struct = province_structure()
        for pt in PTS4:
            result[pt] = [t * struct.loc[p, pt]
                          for t, p in zip(result["total"], result["province"])]
        result = result[["ym", "province", "total"] + PTS4]
        row_diff = (result[PTS4].sum(axis=1) - result["total"]).abs().max()

    # 校验：分省加总 == 全国；省内结构 == 省总量。任一层不成立即报错，不落盘。
    chk = result.groupby("ym")["total"].sum()
    ok = (chk - nat_fc["total"]).abs().max() < IDENTITY_TOLERANCE
    if not ok:
        diff = float((chk - nat_fc["total"]).abs().max())
        raise RuntimeError(
            "[%s] 分省加总与全国不一致（最大差 %.4f 辆），拒绝写入 %s"
            % (scenario, diff, out_path)
        )
    if float(row_diff) > IDENTITY_TOLERANCE:
        raise RuntimeError(
            "[%s] 省内动力结构之和与省总量不一致（最大差 %.4f 辆），拒绝写入 %s"
            % (scenario, float(row_diff), out_path)
        )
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
        print("  模型=分省×四类路由(%s) 窗口=%d/%d月 明细=%s~%s(%d个月) 归位缩放=%.3f~%.3f" % (
            meta["model_version"],
            meta["window_rule"]["default_months"], meta["window_rule"]["short_months"],
            meta["history_span"][0], meta["history_span"][1], meta["history_months"],
            meta["reconcile"]["scale_min"], meta["reconcile"]["scale_max"]))
    for p, v in top.items():
        print("  %s: %.1f万辆" % (p, v / 1e4))
    return result


def main():
    for scenario in SCENARIOS:
        run(scenario)
    try:
        digests = assert_scenarios_distinct()
    except RuntimeError:
        # 与 run_forecast.py 同语义：有 T1 系数仍相同才是故障；无 T1 时三情景同值属预期。
        events = load_events(EVENTS_PATH) if os.path.exists(EVENTS_PATH) else None
        verified = int(is_reviewed(events).sum()) if events is not None else 0
        if verified:
            raise
        print("  提示：无经核验(T1)政策系数，三情景省层产物相同属预期，不视为故障。")
        digests = scenario_digests()
    for scenario in SCENARIOS:
        print("sha256[%s] = %s" % (scenario, digests[scenario]))
    return digests


if __name__ == "__main__":
    if "--routing" in sys.argv:
        os.environ[ROUTING_ENV] = "1"
    main()
