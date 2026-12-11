# -*- coding: utf-8 -*-
"""CHRONOS-016/017 多视界点预测交付（2026-12 起 h1/3/6/12，只读生成，不改服务）。

运行（forecast-engine 目录）：
  ../Scripts/python.exe -B experiments/2026-12-national-multifactor/backtests/stage2g_multihorizon_delivery.py

口径（与 stage2c/2f 一致，不新增模型）：
- 全国：N0=去年同月；B0/N1=单序列 LightGBM 递归多步；N2 仅沿用既有 h1 交付值。
- 省级：P1=每省独立 LightGBM 递归；P0=去年同月；A=滚动 12 月份额 × 全国推荐锚
  （h1 锚 B0、h3/6/12 锚 N0），省加总恒等于锚。
- 推荐组合：全国 h1=B0、h3/6/12=N0；省级 h1/3/6=P1（东北/受限省）与 A（其余），h12=P0；
  需要省加总=全国锚时用 A，东北三省与受限省回退 P1/P0 并标注。
- 训练只用 2026-11 及以前；递归步内只用已预测值，无未来信息。

产物（不覆盖既有 h1 交付文件）：
- CHRONOS-016/outputs/delivery_national_multihorizon_20261211.{csv,json}
- CHRONOS-017/outputs/delivery_province_multihorizon_20261211.{csv,json}
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402
import stage2c_groups_coord_sensitivity as sc  # noqa: E402

OUT16 = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
OUT17 = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
CUTOFF = "2026-11"
HORIZONS = (1, 3, 6, 12)
REGION = sc.REGION

N0_B0_JSON = OUT16 / "backtest_national_N0_B0_20261211.json"
B0_N1_N2_JSON = OUT16 / "backtest_national_B0_N1_N2_20261211.json"
P0_P1_JSON = OUT17 / "backtest_province_P0_P1_20261211.json"
COORD_JSON = OUT16 / "coordination_national_province_20261211.json"
H1_NATIONAL_CSV = OUT16 / "delivery_national_20261211.csv"

NATIONAL_META = {
    "N0": ("national-seasonal-naive-n0", "CHRONOS-016-N0"),
    "B0": ("national-lightgbm-b0-v1", "CHRONOS-016-B0"),
    "N1": ("national-lightgbm-b0-v1", "CHRONOS-016-N1"),
    "N2": ("national-lightgbm-n2-oil-v1", "CHRONOS-016-N2"),
}


def add_months(ym, n):
    year, month = map(int, ym.split("-"))
    year, month = divmod(year * 12 + month - 1 + n, 12)
    return "%04d-%02d" % (year, month + 1)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def national_wape(model, horizon):
    if model in ("N0", "B0"):
        payload = load_json(N0_B0_JSON)
        block = payload["metrics"]["by_series_horizon"]["total"][model]
    else:
        payload = load_json(B0_N1_N2_JSON)
        block = payload["metrics"]["by_series_horizon"]["total"][model]
    return block[str(horizon)]["wape_pct"]


def province_wape(model, horizon):
    if model == "A":
        payload = load_json(COORD_JSON)
        block = payload["metrics"]["coordination"]["A_share"]
    else:
        payload = load_json(P0_P1_JSON)
        block = payload["metrics"]["pooled_by_horizon"][model]
    return block[str(horizon)]["wape_pct"]


def national_rows():
    df, months, path = rb.load_national()
    values = [float(v) for v in df["total"]]
    origin = len(months) - 1
    extended = months + [add_months(months[-1], k) for k in range(1, max(HORIZONS) + 1)]
    model, train_rows = rb.fit_lgbm(values, origin, months, rb.NATIONAL_PARAMS)
    b0 = rb.predict_lgbm(model, values, origin, max(HORIZONS), extended)
    n0 = rb.predict_naive(values, origin, max(HORIZONS))

    h1 = pd.read_csv(H1_NATIONAL_CSV, encoding="utf-8-sig")
    n2_h1 = float(h1.loc[h1["model"] == "N2", "forecast_value"].iloc[0])
    n2_version = str(h1.loc[h1["model"] == "N2", "model_version"].iloc[0])

    anchors = {1: b0[0], 3: n0[2], 6: n0[5], 12: n0[11]}
    rows = []
    for h in HORIZONS:
        month = add_months(CUTOFF, h)
        entries = [
            ("N0", n0[h - 1], "seasonal_naive_y[t-12]",
             "季节朴素：无参数不确定性，误差来自年际波动；回测 WAPE h%d=%.2f%%"
             % (h, national_wape("N0", h))),
            ("B0", b0[h - 1],
             "lightgbm_direct_h1" if h == 1 else "lightgbm_recursive_%d_step" % h,
             ("直接一步预测；回测 WAPE h1=%.2f%%" % national_wape("B0", 1)) if h == 1 else
             ("递归 %d 步；回测 WAPE h%d=%.2f%%；误差随视界累积，不作承诺依据"
              % (h, h, national_wape("B0", h)))),
            ("N1", b0[h - 1], "same_as_b0_no_policy_event",
             "政策层评估窗无可用事件，值同 B0；政策效应未验证"),
        ]
        if h == 1:
            entries.append(("N2", n2_h1, "lightgbm_n1_oil_direct_h1",
                            "油价特征不稳定，h≥3 过冲；仅 h1 交付，不推荐"))
        for name, value, method, uncertainty in entries:
            version, experiment = NATIONAL_META[name]
            if name == "N2":
                version = n2_version
            rows.append({
                "scope": "national", "entity": "全国", "forecast_month": month,
                "horizon": h, "model": name, "model_version": version,
                "forecast_value": round(float(value), 0), "data_cutoff": CUTOFF,
                "experiment_id": experiment, "generation_method": method,
                "uncertainty": uncertainty,
            })
    for row in rows:
        for h in HORIZONS:
            row["backtest_wape_h%d" % h] = national_wape(row["model"], h)
    meta = {
        "run_id": None,  # main 填充
        "generated_at": None,
        "prediction_month": add_months(CUTOFF, 1),
        "prediction_months": {str(h): add_months(CUTOFF, h) for h in HORIZONS},
        "data_cutoff": CUTOFF,
        "data_file": "forecast-engine/data/retail_monthly.csv",
        "data_sha256": rb.sha256_of(path),
        "train_rows_at_cutoff": train_rows,
        "anchors_used_for_province": {str(h): round(float(anchors[h]), 0) for h in HORIZONS},
        "recommended_combination": {"1": "B0", "3": "N0", "6": "N0", "12": "N0"},
        "models_available_by_horizon": {
            "1": ["N0", "B0", "N1", "N2"], "3": ["N0", "B0", "N1"],
            "6": ["N0", "B0", "N1"], "12": ["N0", "B0", "N1"],
        },
    }
    return pd.DataFrame(rows), meta


def province_rows(national_meta):
    df, wide, months, path = rb.load_province()
    quality, _ = sc.load_quality()
    size_map = sc.assign_size({str(r["省份"]): float(r["月均销量"]) for _, r in quality.iterrows()})
    coord = load_json(COORD_JSON)["forecast_2026_12"]["per_province"]
    coord = {str(item["province"]): item for item in coord}
    anchors = national_meta["anchors_used_for_province"]
    origin = len(months) - 1
    extended = months + [add_months(months[-1], k) for k in range(1, max(HORIZONS) + 1)]

    rows = []
    for province in wide.columns:
        values = [float(v) for v in wide[province]]
        model, train_rows = rb.fit_lgbm(values, origin, months, rb.PROVINCE_PARAMS)
        p1 = rb.predict_lgbm(model, values, origin, max(HORIZONS), extended)
        p0 = rb.predict_naive(values, origin, max(HORIZONS))
        info = coord.get(province, {})
        share = float(info.get("share", 0.0))
        tier = str(info.get("tier") or ("受限" if province in rb.RESTRICTED else "可用"))
        region = REGION.get(province, "未分组")
        for h in HORIZONS:
            # h1 沿用既有交付 A 值（coord 已落盘整数），其余视界用同一份额 × N0 锚。
            a_value = float(info["pred_A"]) if h == 1 else share * float(anchors[str(h)])
            if tier == "受限":
                recommended = "P1" if h <= 6 else "P0"
                reason = "受限省：样本/波动不满足可用门槛，仅参考，不作业务承诺"
            elif region == "东北":
                recommended = "P1" if h <= 6 else "P0"
                reason = "东北三省 A 在 h1 比 P1 差 4.40pp（CI 2.17~5.80），回退 P1/P0"
            elif h == 12:
                recommended = "P0"
                reason = "h12 推荐 P0；A 的 h12 回测 WAPE 26.45% 略差于 P0 26.07%"
            else:
                recommended = "A"
                reason = "A 为分配层，锚定全国 %s；非精度升级" % ("B0" if h == 1 else "N0")
            values_by_model = {"A": a_value, "P1": p1[h - 1], "P0": p0[h - 1]}
            method = {
                "A": "share_last12_x_national_%s" % ("b0" if h == 1 else "n0"),
                "P1": "lightgbm_recursive_%d_step" % h,
                "P0": "seasonal_naive_y[t-12]",
            }[recommended]
            base = "回测 WAPE h%d=%.2f%%" % (h, province_wape(recommended, h))
            if recommended == "A":
                uncertainty = "份额×全国锚（%s）；%s；锚误差与份额漂移叠加" % (
                    "B0" if h == 1 else "N0", base)
            elif recommended == "P1":
                uncertainty = "P1 每省独立 LightGBM 递归；%s" % base
            else:
                uncertainty = "P0 去年同月；%s" % base
            row = {
                "scope": "province", "entity": province,
                "forecast_month": add_months(CUTOFF, h), "horizon": h,
                "model": recommended,
                "forecast_value": round(float(values_by_model[recommended]), 0),
                "allocation_A_value": round(float(a_value), 0),
                "independent_P1_value": round(float(p1[h - 1]), 0),
                "independent_P0_value": round(float(p0[h - 1]), 0),
                "share_last12": round(share, 6),
                "anchor_model": "B0" if h == 1 else "N0",
                "anchor_value": anchors[str(h)],
                "tier": tier, "region": region, "size_group": size_map.get(province, "未分组"),
                "data_cutoff": CUTOFF,
                "model_version": {
                    "A": "province-allocation-a-share12-national-%s-v1"
                         % ("b0" if h == 1 else "n0"),
                    "P1": "province-lightgbm-p1-v1",
                    "P0": "province-seasonal-naive-p0-v1",
                }[recommended],
                "experiment_id": {
                    "A": "CHRONOS-017-A", "P1": "CHRONOS-017-P1", "P0": "CHRONOS-017-P0",
                }[recommended],
                "generation_method": method,
                "uncertainty": uncertainty,
                "risk": reason,
                "train_rows_at_cutoff": train_rows,
            }
            for m in ("A", "P1", "P0"):
                for hh in HORIZONS:
                    row["%s_backtest_wape_h%d" % (m, hh)] = province_wape(m, hh)
            rows.append(row)
    frame = pd.DataFrame(rows).sort_values(["horizon", "forecast_value"], ascending=[True, False])
    meta = {
        "run_id": None,
        "generated_at": None,
        "prediction_month": add_months(CUTOFF, 1),
        "prediction_months": {str(h): add_months(CUTOFF, h) for h in HORIZONS},
        "data_cutoff": CUTOFF,
        "data_file": "forecast-engine/data/province_monthly_five_class.csv",
        "data_sha256": rb.sha256_of(path),
        "provinces": len(wide.columns),
        "recommended_combination": {
            "1": "A（东北/受限省 P1）", "3": "A（东北/受限省 P1）",
            "6": "A（东北/受限省 P1）", "12": "P0",
        },
        "allocation_note": "A 的省加总恒等于全国锚（h1 B0、h3/6/12 N0），属分配一致性；独立误差见回测。",
    }
    return frame, meta


def main():
    run_id = "bt-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")

    nat_frame, nat_meta = national_rows()
    nat_meta["run_id"] = run_id
    nat_meta["generated_at"] = generated_at
    nat_meta["git_commit"] = rb.git_commit()
    nat_frame = nat_frame.fillna("")
    nat_csv = OUT16 / "delivery_national_multihorizon_20261211.csv"
    nat_json = OUT16 / "delivery_national_multihorizon_20261211.json"
    nat_frame.to_csv(nat_csv, index=False, encoding="utf-8-sig")
    nat_meta["items"] = json.loads(nat_frame.to_json(orient="records"))
    nat_json.write_text(json.dumps(nat_meta, ensure_ascii=False, indent=2), encoding="utf-8")

    prov_frame, prov_meta = province_rows(nat_meta)
    prov_meta["run_id"] = run_id
    prov_meta["generated_at"] = generated_at
    prov_meta["git_commit"] = rb.git_commit()
    prov_csv = OUT17 / "delivery_province_multihorizon_20261211.csv"
    prov_json = OUT17 / "delivery_province_multihorizon_20261211.json"
    prov_frame.to_csv(prov_csv, index=False, encoding="utf-8-sig")
    prov_meta["items"] = json.loads(prov_frame.to_json(orient="records"))
    prov_json.write_text(json.dumps(prov_meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print("national:", nat_csv)
    print("province:", prov_csv)
    print("anchors:", nat_meta["anchors_used_for_province"])
    print("A sum:", round(float(prov_frame.loc[prov_frame.horizon == 1, "allocation_A_value"].sum()), 0))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
