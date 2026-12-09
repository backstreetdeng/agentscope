# -*- coding: utf-8 -*-
"""分省分动力预测的统一对外入口（省 × 动力 × 视界）。

调用方式：
  1) Python：from province.forecast_service import forecast_cell
             forecast_cell("上海", "phev", 12)
  2) CLI   ：python -m province.forecast_service --province 上海 --powertrain phev --horizon 12
  3) HTTP  ：python api/province_forecast.py --port 8808
             GET /province/forecast?province=上海&powertrain=phev&horizon=12

输出字段：预测量 point、区间 interval、口径说明 caliber（模型/版本、训练窗口、
样本是否满足判据、回测误差、是否属参考值）。数据全部读自既有产物，不重跑模型：
  产出预测  forecast-engine/outputs/province_forecast_{scenario}.csv(+.meta.json)
  可用性    CHRONOS-010/outputs/availability_production_four_class.csv
  区间带    CHRONOS-010/outputs/interval_bands_four_class.json

口径（2026-12-04）：四类 ice/bev/phev(含增程)/hev，与全国 M2 一致；
不再提供 erev 独立查询（增程并入插混）。
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import pandas as pd

FE = Path(__file__).resolve().parents[1]
OUT = FE / "outputs"
TASK_OUT = FE / "share-files" / "tasks" / "CHRONOS-010" / "outputs"

PTS = ["ice", "bev", "phev", "hev"]
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(含增程)",
         "hev": "油电混动"}
ALIAS = {"ice": "ice", "燃油": "ice", "传统燃料": "ice", "燃油车": "ice",
         "bev": "bev", "纯电": "bev", "纯电动": "bev", "bev纯电": "bev",
         "phev": "phev", "插混": "phev", "插电混动": "phev", "插混(含增程)": "phev",
         "插电式混合动力": "phev",
         "hev": "hev", "油电混动": "hev", "混动": "hev", "hev混动": "hev",
         "普通混动": "hev"}

EVAL_H = [1, 3, 6, 12]
WAPE_LIMIT = {1: 30.0, 3: 30.0, 6: 40.0, 12: 50.0}
MIN_SAMPLE = {1: 12, 3: 12, 6: 8, 12: 6}
MIN_MONTHLY = 300.0


class ForecastError(ValueError):
    """入参不合法（省不存在 / 动力无法识别 / 视界超范围）。"""


def normalize_powertrain(value: str) -> str:
    key = str(value).strip()
    if key in PTS:
        return key
    if key in ALIAS:
        return ALIAS[key]
    low = key.lower()
    if low in ALIAS:
        return ALIAS[low]
    raise ForecastError(
        "无法识别的动力类型：%s（可用：%s；当前为四类口径，"
        "增程已并入插混(含增程)，不再单独提供）" % (value, "、".join(PTS)))


@lru_cache(maxsize=4)
def _state(scenario: str):
    stem = OUT / ("province_forecast_%s" % scenario)
    meta_path, csv_path = Path(str(stem) + ".meta.json"), Path(str(stem) + ".csv")
    if not csv_path.exists():
        raise ForecastError("缺少场景 %s 的预测产物：%s" % (scenario, csv_path))
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    fc = pd.read_csv(csv_path)
    # 四类口径（four_class_v2）：生产 M2 P50 锚 + h12 F_C 混合锚，对外四类清单
    avail = pd.read_csv(TASK_OUT / "availability_production_four_class.csv")
    bands = json.loads(
        (TASK_OUT / "interval_bands_four_class.json").read_text(encoding="utf-8"))["bands"]
    return meta, fc, avail, bands


def _provinces(fc) -> list:
    return sorted(fc["province"].unique())


def _cell_meta(meta, pt, horizon):
    for c in meta.get("cells", []):
        if c["powertrain"] == pt and int(c["horizon"]) == horizon:
            return c
    return None


def forecast_cell(province: str, powertrain: str, horizon: int,
                  scenario: str = "base") -> dict:
    """省 × 动力 × 视界 → 预测量 + 区间 + 口径说明。"""
    pt = normalize_powertrain(powertrain)
    province = str(province).strip()
    try:
        h = int(horizon)
    except (TypeError, ValueError):
        raise ForecastError("视界必须是整数：%s" % horizon)
    if not 1 <= h <= 12:
        raise ForecastError("视界取值 1~12（月），收到 %s" % horizon)

    meta, fc, avail, bands = _state(scenario)
    months = sorted(fc["ym"].unique())
    if h > len(months):
        raise ForecastError("场景 %s 仅提供 %d 个月视界" % (scenario, len(months)))
    target_ym = months[h - 1]

    sub = fc[(fc["province"] == province) & (fc["ym"] == target_ym)]
    if sub.empty:
        raise ForecastError("省份不存在：%s（可用：%s）" % (
            province, "、".join(_provinces(fc))))
    point = float(sub.iloc[0][pt])

    band = bands.get(pt, {}).get(str(h))
    if band:
        low = max(0.0, point * (1.0 + band["q10"]))
        high = max(low, point * (1.0 + band["q90"]))
        interval = {"low": round(low, 1), "high": round(high, 1),
                    "level": "P10-P90",
                    "method": "生产路由逐起点回测相对误差分位（按动力×视界池化）",
                    "n": band["n"]}
    else:
        interval = None

    row = avail[(avail["powertrain"] == pt) & (avail["province"] == province)]
    row = row.iloc[0] if not row.empty else None

    sample = {"avg_monthly_24m": (round(float(row["avg_monthly_24m"]), 1)
                                  if row is not None else None),
              "min_monthly": MIN_MONTHLY,
              "meets": bool(row["sample_ok"]) if row is not None else None,
              "n_eff": None, "min_n_eff": None}
    backtest = None
    reference_error_pct = None
    status, reference, reason = "未知", True, "缺少该格的可用性记录"

    if row is not None:
        annual_ok = bool(row["usable_annual"]) if pd.notna(row["usable_annual"]) else None
        if not bool(row["sample_ok"]):
            status, reference = "参考值", True
            reason = "近 24 月月均 %.1f 辆 < %.0f，样本不足" % (
                float(row["avg_monthly_24m"]), MIN_MONTHLY)
        elif h in EVAL_H:
            n_eff = int(row["n_eff_h%d" % h])
            wape = float(row["wape_h%d" % h])
            sample["n_eff"], sample["min_n_eff"] = n_eff, MIN_SAMPLE[h]
            sample["meets"] = bool(row["sample_ok"]) and n_eff >= MIN_SAMPLE[h]
            backtest = {"metric": "WAPE", "value": round(wape, 2),
                        "threshold": WAPE_LIMIT[h],
                        "meets": wape <= WAPE_LIMIT[h],
                        "n_eff": n_eff}
            reference_error_pct = round(wape, 2)
            if bool(row["usable_h%d" % h]):
                status, reference = "可用", False
                reason = None
            else:
                status, reference = "参考值", True
                if n_eff < MIN_SAMPLE[h]:
                    reason = "有效样本 %d < %d" % (n_eff, MIN_SAMPLE[h])
                else:
                    reason = "逐月 h=%d WAPE %.2f%% > %.0f%%" % (
                        h, wape, WAPE_LIMIT[h])
        else:
            status, reference = "参考值", True
            reason = "h=%d 未纳入判据（仅 1/3/6/12 有判据）" % h
        # 对外文案统一（不改判定）：有回测误差的参考格都用同一句，避免逐省特例
        if reference and reference_error_pct is not None:
            reason = ("该格历史回测误差 %.2f%%，超出判据阈值，仅供方向参考，不作承诺"
                      % reference_error_pct)
        annual = {"usable": annual_ok,
                  "wape_pct": (round(float(row["wape_annual"]), 2)
                               if pd.notna(row["wape_annual"]) else None)}
        monthly_h12 = {"usable": bool(row["usable_h12"]),
                       "wape_pct": (round(float(row["wape_h12"]), 2)
                                    if pd.notna(row["wape_h12"]) else None)}
    else:
        annual = monthly_h12 = None

    cell = _cell_meta(meta, pt, h)
    caliber = {
        "model_version": meta.get("model_version"),
        "caliber": meta.get("caliber"),
        "caliber_note": meta.get("caliber_note"),
        "route": (cell or {}).get("model"),
        "training_window": {
            "months": (cell or {}).get("window_months", meta.get("history_months")),
            "span": (cell or {}).get("window_span", meta.get("history_span")),
            "data_cutoff": meta.get("data_cutoff"),
        },
        "anchor": meta.get("national_anchor"),
        "criteria": {"wape_limit_pct": WAPE_LIMIT.get(h),
                     "min_n_eff": MIN_SAMPLE.get(h),
                     "min_monthly_24m": MIN_MONTHLY},
        "sample_check": sample,
        "backtest_check": backtest,
        "annual_check": annual,
        "monthly_h12_check": monthly_h12,
        "status": status,
        "reference_value": reference,
        "reference_error_pct": reference_error_pct,
        "reference_reason": reason,
        "generated_at": meta.get("generated_at"),
    }
    return {
        "province": province,
        "powertrain": pt,
        "powertrain_label": LABEL[pt],
        "horizon": h,
        "scenario": scenario,
        "target_ym": target_ym,
        "prediction": {"point": round(point, 1), "unit": "辆/月"},
        "interval": interval,
        "caliber": caliber,
        "disclaimer": "模型输出，非承诺值；reference_value=true 的格不得作为对外承诺依据。",
    }


def available_cells(powertrain: str | None = None, status: str | None = None) -> list:
    """批量返回可用格清单（供业务侧做“哪些格可信”的对照表）。"""
    _, _, avail, _ = _state("base")
    df = avail
    if powertrain:
        df = df[df["powertrain"] == normalize_powertrain(powertrain)]
    if status:
        df = df[df["status"].astype(str).str.contains(status, na=False)]
    cols = ["powertrain", "powertrain_label", "province", "avg_monthly_24m",
            "wape_h1", "wape_h3", "wape_h6", "wape_h12",
            "usable_h1", "usable_h3", "usable_h6", "usable_h12",
            "usable_short", "usable_year", "usable_annual", "status"]
    return df[cols].to_dict(orient="records")


def main():
    import argparse
    ap = argparse.ArgumentParser(description="分省分动力预测查询（省 × 动力 × 视界）")
    ap.add_argument("--province")
    ap.add_argument("--powertrain")
    ap.add_argument("--horizon", type=int)
    ap.add_argument("--scenario", default="base")
    ap.add_argument("--list", action="store_true", help="输出全部格的可用性清单")
    ap.add_argument("--status", default=None, help="配合 --list 过滤，如 参考值")
    args = ap.parse_args()

    if args.list:
        print(json.dumps(available_cells(args.powertrain, args.status),
                         ensure_ascii=False, indent=2))
        return
    if not (args.province and args.powertrain and args.horizon):
        ap.error("需要 --province --powertrain --horizon，或使用 --list")
    print(json.dumps(forecast_cell(args.province, args.powertrain, args.horizon,
                                   args.scenario), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
