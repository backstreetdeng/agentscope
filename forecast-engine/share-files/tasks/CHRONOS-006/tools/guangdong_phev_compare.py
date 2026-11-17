# -*- coding: utf-8 -*-
"""CHRONOS-006 T002：广东插混 1/3/6/12 月回测对比（只出数字，不拍板）。

对比：省级季节基线(M1)、M2×份额（全国预测锚）、份额法（全国实际锚）、
Chronos-2、SARIMAX。统一 12 个滚动起点，每起点 12 个月。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parents[4]
PROJECT = BASE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(PROJECT))

from integrations import chronos2_forecast as chronos  # noqa: E402
from integrations.chronos2_data import ALL_PROVINCES, read_workbook  # noqa: E402
from ingest.ingest import load_wide  # noqa: E402
from models.m2_lgbm_quantile import M2Quantile  # noqa: E402
from reconcile.reconcile import reconcile  # noqa: E402

PROVINCE = "广东"
ENERGY = "插电式混合动力"
HORIZONS = (1, 3, 6, 12)
ORIGINS = 12
OUT = Path(__file__).resolve().parents[1] / "outputs" / "guangdong_phev_compare.json"


def block(rows):
    if not rows:
        return None
    errors = sum(abs(float(row["p50"]) - float(row["actual"])) for row in rows)
    actual_sum = sum(abs(float(row["actual"])) for row in rows)
    positive = [abs(float(row["p50"]) - float(row["actual"])) / float(row["actual"])
                for row in rows if float(row["actual"]) > 0]
    out = {"observations": len(rows),
           "wape_pct": round(100.0 * errors / actual_sum, 2) if actual_sum else None,
           "mape_pct": round(100.0 * float(np.mean(positive)), 2) if positive else None,
           "mape_eligible": len(positive)}
    if all("p10" in row and "p90" in row for row in rows):
        hits = sum(bool(float(row["p10"]) <= float(row["actual"]) <= float(row["p90"])) for row in rows)
        out["coverage_pct"] = round(100.0 * hits / len(rows), 1)
    return out


def summarize(records):
    return {"by_horizon": {str(h): block([r for r in records if r["horizon"] == h])
                           for h in HORIZONS},
            "overall": block(records)}


def origin_index(length):
    return list(range(length - ORIGINS - 12 + 1, length - 12 + 1))


def m1_records(history):
    values = [value for _, value in history]
    rows = []
    for i in origin_index(len(values)):
        for j in range(12):
            rows.append({"origin": history[i - 1][0], "horizon": j + 1,
                         "actual": values[i + j], "p50": values[i + j - 12]})
    return rows


def share_rows(history, national, use_forecast):
    values = [value for _, value in history]
    source = national["phev"]
    rows_share, rows_m2 = [], []
    targets_all = list(national.index)
    for i in origin_index(len(values)):
        share = float(np.mean([values[k] / source.iloc[k]
                               for k in range(i - 12, i) if source.iloc[k] > 0]))
        targets = targets_all[i:i + 12]
        if use_forecast:
            train = national.iloc[:i]
            fc = M2Quantile().fit(train).predict(train, targets)
            fc, _ = reconcile(fc)
        for j, ym in enumerate(targets):
            if use_forecast:
                row = {"origin": history[i - 1][0], "horizon": j + 1,
                       "actual": values[i + j],
                       "p10": share * float(fc.loc[ym, ("phev", 0.1)]),
                       "p50": share * float(fc.loc[ym, ("phev", 0.5)]),
                       "p90": share * float(fc.loc[ym, ("phev", 0.9)])}
                rows_m2.append(row)
            else:
                rows_share.append({"origin": history[i - 1][0], "horizon": j + 1,
                                   "actual": values[i + j],
                                   "p50": share * float(source.loc[ym])})
    return rows_m2 if use_forecast else rows_share


def sarimax_backtest():
    deps = PROJECT / "runtime" / "sarimax-deps"
    if not (deps / "statsmodels").is_dir():
        return {"status": "unavailable", "error": "runtime/sarimax-deps 未安装"}
    env = os.environ.copy()
    env["PYTHONPATH"] = str(deps) + os.pathsep + str(PROJECT)
    for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
        env[key] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [sys.executable, "-B", str(PROJECT / "scripts" / "sarimax_worker.py")],
        input=json.dumps({"operation": "backtest", "province": PROVINCE, "energy": ENERGY},
                         ensure_ascii=False),
        capture_output=True, text=True, encoding="utf-8", env=env,
        cwd=str(PROJECT), timeout=900, check=False)
    try:
        response = json.loads(completed.stdout)
    except (ValueError, TypeError):
        return {"status": "failed", "error": "SARIMAX 子进程未返回 JSON"}
    if completed.returncode or not response.get("ok"):
        return {"status": "failed", "error": str(response.get("error"))[:300]}
    return {"status": "ok", "backtest": response["result"]["backtest"]}


def main():
    workbook = read_workbook()
    history = workbook.series(PROVINCE, ENERGY)
    national = load_wide()
    national_phev = workbook.series(ALL_PROVINCES, ENERGY)
    report = {
        "protocol": {
            "province": PROVINCE, "energy": ENERGY,
            "series_start": history[0][0], "series_months": len(history),
            "origins": ORIGINS, "horizon_months": 12, "horizons": list(HORIZONS),
            "source": "PROVINCE_WORKBOOK_V1", "source_sha256": workbook.source_hash,
            "data_cutoff": history[-1][0],
        },
        "models": {},
    }

    m1 = m1_records(history)
    report["models"]["M1 省级季节基线"] = {"status": "ok", **summarize(m1),
                                             "note": "无预测区间，不参与覆盖率比较"}

    m2_rows = share_rows(history, national, use_forecast=True)
    report["models"]["M2×份额（全国预测锚）"] = {
        "status": "ok", **summarize(m2_rows),
        "note": "全国 M2 PHEV 分位数 × 起点前 12 月广东份额均值"}

    share_rows_actual = share_rows(history, national, use_forecast=False)
    report["models"]["份额法（全国实际锚）"] = {
        "status": "ok", **summarize(share_rows_actual),
        "note": "用全国 PHEV 实际值作锚，仅作上限参考，不可直接上线"}

    result = chronos.calculate(workbook, {"operation": "backtest",
                                          "province": PROVINCE, "energy": ENERGY},
                               chronos.model())
    report["models"]["Chronos-2（零样本）"] = {"status": "ok",
                                              **summarize(result["backtest"]["records"]),
                                              "note": "本地权重零样本，12 起点×12 月"}

    sarimax = sarimax_backtest()
    if sarimax["status"] == "ok":
        report["models"]["SARIMAX(0,1,1)(0,1,1,12)"] = {
            "status": "ok", **summarize(sarimax["backtest"]["records"]),
            "note": "每个起点仅用起点前数据拟合"}
    else:
        report["models"]["SARIMAX(0,1,1)(0,1,1,12)"] = sarimax

    report["share_stats"] = {
        "last_12m_share_pct": round(100.0 * float(np.mean(
            [history[-12:][k][1] / national_phev[-12:][k][1]
             for k in range(12) if national_phev[-12:][k][1]])), 2),
        "national_series_months": len(national_phev),
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2,
                              default=lambda value: value.item() if hasattr(value, "item") else str(value)),
                   encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2,
                     default=lambda value: value.item() if hasattr(value, "item") else str(value)))
    print("输出：%s" % OUT)
    return report


if __name__ == "__main__":
    main()
