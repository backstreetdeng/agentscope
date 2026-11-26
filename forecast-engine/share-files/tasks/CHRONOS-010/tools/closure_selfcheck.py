# -*- coding: utf-8 -*-
"""CHRONOS-010 收口 T1：生产链只读自检 + 620 格现状总账。

只读：不写 forecast-engine/outputs 下任何生产产物，不改环境变量（进程内临时测试后恢复），
不改路由开关，不覆盖既有文件。新产物统一写 CHRONOS-010/outputs/closure_*。

自检项：
  1. 路由开关默认值（未设置/空值 → 开；0/false/off/no → 关）
  2. meta 字段完整性（model_version / 窗口 / switch 值 / 锚 / 口径）
  3. 五类恒等式（逐行五类和==省总量；分省加总==全国 total_p50）
  4. 生产链可复现（用落盘全国 P50 在内存重跑 apply_routing，与落盘 CSV 逐格比对）
  5. 接口输出与生产逐格对齐（12 格，含 h12 四格参考值与增程样本不足格；含 HTTP 实测）

总账：620 格按「动力 × 视界」给出 可用 / 参考 / 不可用。
  可用   = 过全部判据（样本 >=300、n_eff 达标、WAPE 达标）
  参考   = 样本达标但 WAPE 超门槛（可看不可承诺）
  不可用 = 样本不足（近 24 月 <300）或有效样本不足（n_eff < 门槛）
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
FE = TASK_DIR.parents[2]
TOOLS_008 = TASK_DIR.parent / "CHRONOS-008" / "tools"
sys.path.insert(0, str(FE))
sys.path.insert(0, str(TOOLS_008))

from province_powertrain_share_break import MIN_MONTHLY, MIN_SAMPLE, WAPE_LIMIT  # noqa: E402

from ingest.ingest import load_wide  # noqa: E402
from ingest.ingest_province import load_province_wide  # noqa: E402
from province import routing  # noqa: E402
from province.share_method import forecast_provinces, share_history  # noqa: E402

OUT = TASK_DIR / "outputs"
PTS = ["ice", "bev", "phev", "hev", "erev"]
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}
H = [1, 3, 6, 12]

CHECKS = []


def check(name, ok, expected, actual):
    CHECKS.append({"check": name, "pass": bool(ok),
                   "expected": expected, "actual": actual})
    return ok


def check_switch():
    key = routing.ROUTING_ENV
    saved = os.environ.get(key)
    try:
        os.environ.pop(key, None)
        default_on = routing.routing_enabled()
        out = {"unset": default_on}
        for value, want in (("", True), ("1", True), ("true", True),
                            ("0", False), ("false", False), ("off", False), ("no", False)):
            os.environ[key] = value
            got = routing.routing_enabled()
            out[value or "<empty>"] = got
            check("开关取值 %r" % (value or "<empty>"), got == want, want, got)
        check("开关默认（未设置）", default_on is True, True, default_on)
    finally:
        if saved is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = saved
    return out


def check_meta(meta, fc):
    required = ["scenario", "model_version", "caliber", "caliber_note", "switch",
                "switch_env_value", "generated_at", "data_cutoff", "history_span",
                "history_months", "horizon_span", "route", "window_rule",
                "national_anchor", "erev_handling", "reconcile", "cells"]
    missing = [k for k in required if k not in meta]
    check("meta 必需字段齐全", not missing, "无缺失", "缺失 %s" % missing if missing else "无缺失")
    check("meta.model_version", meta.get("model_version") == "routing-v2-five-class",
          "routing-v2-five-class", meta.get("model_version"))
    check("meta.caliber", meta.get("caliber") == "five_class_v1", "five_class_v1",
          meta.get("caliber"))
    check("meta.switch 含开关名与默认", routing.ROUTING_ENV in str(meta.get("switch")),
          "含 %s 且说明默认开启" % routing.ROUTING_ENV, meta.get("switch"))
    check("meta.switch_env_value 为空（默认路径）", meta.get("switch_env_value", "") == "",
          "", meta.get("switch_env_value"))
    check("meta.history_months", meta.get("history_months") == 58, 58,
          meta.get("history_months"))
    check("meta.history_span 到数据截止", meta.get("history_span", [None, None])[-1]
          == meta.get("data_cutoff"), meta.get("data_cutoff"), meta.get("history_span"))
    wr = meta.get("window_rule", {})
    check("窗口默认 58 / 短窗 24", wr.get("default_months") == 58
          and wr.get("short_months") == 24, "58/24",
          "%s/%s" % (wr.get("default_months"), wr.get("short_months")))
    check("窗口短窗适用范围", "h12" in str(wr.get("short_applies")), "h12 且 ice/小省",
          wr.get("short_applies"))
    check("小省阈值 2%", wr.get("small_province_threshold") == 0.02, 0.02,
          wr.get("small_province_threshold"))
    route = meta.get("route", {})
    check("meta.route 覆盖五类", set(route) == set(PTS), sorted(PTS), sorted(route))

    # cells 与 CSV 实际覆盖一致：每个 (pt,h) 的省数合计 31
    bad = []
    for pt in PTS:
        for h in H:
            provs = sum(c["provinces"] for c in meta.get("cells", [])
                        if c["powertrain"] == pt and int(c["horizon"]) == h)
            if provs != 31:
                bad.append("%s@h%d=%d" % (pt, h, provs))
    check("meta.cells 每格覆盖 31 省", not bad, "五类×四视界各 31 省", bad or "全部 31")
    # 窗口与生产规则一致
    wrong = []
    for c in meta.get("cells", []):
        pt, h = c["powertrain"], int(c["horizon"])
        allowed = {routing.window_of(pt, h, False), routing.window_of(pt, h, True)}
        if c["window_months"] not in allowed:
            wrong.append("%s@h%d=%s" % (pt, h, c["window_months"]))
    check("meta.cells 窗口符合生产规则", not wrong, "58，或 h12 的 ice/小省为 24", wrong or "一致")
    return {"required": required, "missing": missing,
            "cells": len(meta.get("cells", []))}


def check_identity(fc):
    body = fc[PTS].sum(axis=1) - fc["total"]
    max_row = float(body.abs().max())
    check("五类和 == 省总量（逐行）", max_row <= 0.5, "<=0.5 辆", "%.3f" % max_row)

    nat = pd.read_csv(FE / "outputs" / "forecast_base.csv", index_col=0)
    sums = fc.groupby("ym")["total"].sum()
    target = nat["total_p50"].reindex(sums.index)
    max_nat = float((sums - target).abs().max())
    check("分省加总 == 全国 total_p50", max_nat <= 1.0, "<=1.0 辆", "%.3f" % max_nat)

    # 五类逐月加总 == 省总量加总
    pt_sum = fc.groupby("ym")[PTS].sum().sum(axis=1)
    max_pt = float((pt_sum - sums).abs().max())
    check("五类分省加总 == 省总量加总", max_pt <= 1.0, "<=1.0 辆", "%.3f" % max_pt)
    return {"row_max_diff": round(max_row, 3), "national_max_diff": round(max_nat, 3),
            "pt_sum_max_diff": round(max_pt, 3)}


def check_reproducible(fc, meta):
    """用落盘全国 P50 在内存重跑生产路由，与落盘 CSV 逐格比对（只读）。"""
    nat = pd.read_csv(FE / "outputs" / "forecast_base.csv", index_col=0)
    nat_fc = nat[["total_p50"]].rename(columns={"total_p50": "total"})
    sh = share_history(load_province_wide("total"), load_wide()["total"])
    base = forecast_provinces(nat_fc, sh)
    again, _ = routing.apply_routing(base, nat, "base")
    saved = fc.copy()
    again = again[["ym", "province", "total"] + PTS]
    merged = saved.merge(again, on=["ym", "province"], suffixes=("_saved", "_rerun"))
    check("重跑行数一致", len(merged) == len(saved) == len(again),
          "%d" % len(saved), "%d" % len(merged))
    max_diff = float(max((merged["%s_saved" % c] - merged["%s_rerun" % c]).abs().max()
                         for c in ["total"] + PTS))
    check("生产路由可复现（内存重跑 vs 落盘）", max_diff <= 0.5, "<=0.5 辆",
          "%.3f" % max_diff)
    return round(max_diff, 3)


def check_api(fc, avail):
    from api.province_forecast import Handler

    cells = [("纯电", "bev", "吉林", 12), ("插混", "phev", "上海", 12),
             ("插混", "phev", "江西", 12), ("插混", "phev", "海南", 12),
             ("增程", "erev", "西藏", 1), ("传统燃料", "ice", "上海", 1),
             ("传统燃料", "ice", "云南", 12), ("纯电", "bev", "广东", 3),
             ("插混", "phev", "浙江", 6), ("增程", "erev", "广东", 3),
             ("油电混动", "hev", "江苏", 12), ("纯电", "bev", "北京", 1)]
    months = sorted(fc["ym"].unique())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    rows = []
    try:
        for label, pt, prov, h in cells:
            target_ym = months[h - 1]
            csv_point = float(fc[(fc["province"] == prov) & (fc["ym"] == target_ym)]
                              .iloc[0][pt])
            url = "http://127.0.0.1:%d/province/forecast?%s" % (port, urllib.parse.urlencode(
                {"province": prov, "powertrain": pt, "horizon": h}))
            with urllib.request.urlopen(url, timeout=10) as resp:
                api = json.loads(resp.read().decode("utf-8"))
            point = float(api["prediction"]["point"])
            row = avail[(avail["powertrain"] == pt) & (avail["province"] == prov)].iloc[0]
            api_wape = (api["caliber"]["backtest_check"] or {}).get("value")
            api_status = api["caliber"]["status"]
            rows.append({
                "powertrain": label, "province": prov, "horizon": h,
                "target_ym": target_ym, "api_point": point, "csv_point": round(csv_point, 1),
                "diff": round(abs(point - csv_point), 2),
                "api_status": api_status,
                "ref_flag": bool(api["caliber"]["reference_value"]),
                "api_wape": api_wape,
                "csv_wape": round(float(row["wape_h%d" % h]), 2),
                "wape_diff": (round(abs(api_wape - float(row["wape_h%d" % h])), 3)
                              if api_wape is not None else None),
            })
    finally:
        srv.shutdown()
        srv.server_close()
    max_point = max(r["diff"] for r in rows)
    max_wape = max((r["wape_diff"] or 0.0) for r in rows)
    check("接口逐格取值对齐（12 格）", max_point <= 0.11, "<=0.11 辆", "%.2f" % max_point)
    check("接口回测数值对齐", max_wape <= 0.01, "<=0.01pp", "%.3f" % max_wape)
    refs = [r for r in rows if r["ref_flag"]]
    check("抽查含参考值格", len(refs) >= 4, ">=4", "%d" % len(refs))
    return rows


def build_ledger(avail):
    """620 格三态总账 + 逐格 CSV。"""
    ledger = []
    for _, r in avail.iterrows():
        for h in H:
            ok = bool(r["usable_h%d" % h])
            ne = int(r["n_eff_h%d" % h])
            sample_ok = bool(r["sample_ok"])
            if ok:
                state, reason = "可用", ""
            elif (not sample_ok) or ne < MIN_SAMPLE[h]:
                state = "不可用"
                reason = ("样本不足（近24月均 %.1f < %.0f）" % (r["avg_monthly_24m"], MIN_MONTHLY)
                          if not sample_ok else "有效样本 %d < %d" % (ne, MIN_SAMPLE[h]))
            else:
                state, reason = "参考", "WAPE %.2f%% > %.0f%%" % (
                    r["wape_h%d" % h], WAPE_LIMIT[h])
            ledger.append({
                "powertrain": r["powertrain"], "powertrain_label": r["powertrain_label"],
                "province": r["province"], "horizon": h,
                "avg_monthly_24m": r["avg_monthly_24m"], "sample_ok": sample_ok,
                "n_eff": ne, "wape": r["wape_h%d" % h],
                "wape_limit": WAPE_LIMIT[h], "state": state, "reason": reason,
            })
    df = pd.DataFrame(ledger)
    order = {p: i for i, p in enumerate(PTS)}
    df["_o"] = df["powertrain"].map(order)
    df = df.sort_values(["_o", "horizon", "province"]).drop(columns="_o")
    df.to_csv(OUT / "closure_ledger_620.csv", index=False, encoding="utf-8-sig")

    matrix = {}
    for pt in PTS:
        matrix[pt] = {}
        for h in H:
            sub = df[(df["powertrain"] == pt) & (df["horizon"] == h)]
            matrix[pt][h] = {s: int((sub["state"] == s).sum())
                             for s in ("可用", "参考", "不可用")}
            assert sum(matrix[pt][h].values()) == 31
    totals = {s: int((df["state"] == s).sum()) for s in ("可用", "参考", "不可用")}
    assert sum(totals.values()) == 620
    return df, matrix, totals


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    meta = json.loads((FE / "outputs" / "province_forecast_base.meta.json")
                      .read_text(encoding="utf-8"))
    fc = pd.read_csv(FE / "outputs" / "province_forecast_base.csv")
    avail = pd.read_csv(OUT / "availability_production_five_class.csv")

    switch = check_switch()
    meta_info = check_meta(meta, fc)
    ident = check_identity(fc)
    repro = check_reproducible(fc, meta)
    api_rows = check_api(fc, avail)
    df, matrix, totals = build_ledger(avail)

    passed = sum(1 for c in CHECKS if c["pass"])
    result = {"checks": CHECKS, "passed": passed, "total": len(CHECKS),
              "switch": switch, "meta": meta_info, "identity": ident,
              "repro_max_diff": repro, "api_cells": api_rows,
              "ledger": {"matrix": matrix, "totals": totals}}
    (OUT / "closure_selfcheck.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    L = ["# CHRONOS-010 收口 T1：生产链自检与 620 格总账", "",
         "只读核对：未改生产默认、未动路由开关、未覆盖任何既有产物。", "",
         "## 一、自检结论：%d/%d 项通过" % (passed, len(CHECKS)), "",
         "| 检查项 | 结果 | 期望 | 实测 |", "|---|---|---|---|"]
    for c in CHECKS:
        L.append("| %s | %s | %s | %s |" % (
            c["check"], "通过" if c["pass"] else "**不通过**",
            c["expected"], c["actual"]))
    L += ["", "## 二、路由开关默认值", "",
          "`FORECAST_PROVINCE_ROUTING` 未设置时启用（%s）；空值/1/true 启用，"
          "0/false/off/no 关闭。当前进程环境值：`%s`。" % (
              switch["unset"], meta.get("switch_env_value", "")), "",
          "## 三、meta 关键字段", "",
          "- model_version=`%s`；caliber=`%s`；history=%s 个月（%s~%s）；"
          "horizon=%s~%s；cells=%d 条窗口分组。" % (
              meta["model_version"], meta["caliber"], meta["history_months"],
              meta["history_span"][0], meta["history_span"][1],
              meta["horizon_span"][0], meta["horizon_span"][1], meta_info["cells"]),
          "- 窗口：默认 %d 月，ice@h12 与小省@h12 用 %d 月（小省阈值 %.0f%%）。" % (
              meta["window_rule"]["default_months"], meta["window_rule"]["short_months"],
              100 * meta["window_rule"]["small_province_threshold"]),
          "- 锚：%s" % meta["national_anchor"], "",
          "## 四、恒等式与可复现", "",
          "- 逐行五类和 vs 省总量：最大偏差 %.3f 辆。" % ident["row_max_diff"],
          "- 分省加总 vs 全国 total_p50：最大偏差 %.3f 辆。" % ident["national_max_diff"],
          "- 五类分省加总 vs 省总量加总：最大偏差 %.3f 辆。" % ident["pt_sum_max_diff"],
          "- 用落盘全国 P50 在内存重跑生产路由，与落盘 CSV 最大偏差 **%.3f 辆**。" % repro, "",
          "## 五、接口逐格对齐（HTTP 实测 %d 格）" % len(api_rows), "",
          "| 动力 | 省份 | h | 目标月 | 接口点位 | 生产 CSV | 差值 | 接口状态 | 接口WAPE | CSV WAPE |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for r in api_rows:
        L.append("| %s | %s | %d | %s | %.1f | %.1f | %.2f | %s | %s | %.2f |" % (
            r["powertrain"], r["province"], r["horizon"], r["target_ym"],
            r["api_point"], r["csv_point"], r["diff"], r["api_status"],
            "—" if r["api_wape"] is None else "%.2f" % r["api_wape"], r["csv_wape"]))
    L += ["", "## 六、620 格总账（按动力 × 视界）", "",
          "口径：可用=过全部判据；参考=样本达标但 WAPE 超门槛；"
          "不可用=样本不足（近24月均 <300 辆）或有效样本不足（n_eff < 12/12/8/6）。", "",
          "| 动力 | 视界 | 可用 | 参考 | 不可用 | 合计 |", "|---|---|---|---|---|---|"]
    for pt in PTS:
        for h in H:
            m = matrix[pt][h]
            L.append("| %s | h=%d | %d | %d | %d | %d |" % (
                LABEL[pt], h, m["可用"], m["参考"], m["不可用"], sum(m.values())))
    L += ["| **合计** | — | **%d** | **%d** | **%d** | **620** |" % (
        totals["可用"], totals["参考"], totals["不可用"]), "",
        "## 七、成品清单", "",
        "- `closure_ledger_620.csv`：620 格逐格三态（含原因）。",
        "- `closure_selfcheck.json`：全部检查项与接口抽查原始值。", ""]
    (OUT / "closure_selfcheck.md").write_text("\n".join(L), encoding="utf-8")

    print("checks=%d/%d repro=%.3f api_max=%.2f" % (
        passed, len(CHECKS), repro, max(r["diff"] for r in api_rows)))
    print("ledger 可用=%d 参考=%d 不可用=%d" % (
        totals["可用"], totals["参考"], totals["不可用"]))
    for c in CHECKS:
        if not c["pass"]:
            print("FAIL:", c["check"], c["expected"], "->", c["actual"])


if __name__ == "__main__":
    main()
