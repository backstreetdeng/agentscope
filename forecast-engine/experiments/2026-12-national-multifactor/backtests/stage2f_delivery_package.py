# -*- coding: utf-8 -*-
"""CHRONOS-016/017 12/29—31：预测交付包 + 复现说明（只读生成，不改服务）。

运行（forecast-engine 目录）：
  .../Scripts/python.exe -B experiments/2026-12-national-multifactor/backtests/stage2f_delivery_package.py

产物（CHRONOS-016/017 outputs）：
- delivery_national_20261211.{csv,json}
- delivery_province_20261211.{csv,json}
- delivery_manifest_20261211.md
- api_forecast_field_draft_20261211.md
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
MONTH = "2026-12"


def load_json(name):
    path = OUT16 / name if (OUT16 / name).is_file() else OUT17 / name
    return json.loads(path.read_text(encoding="utf-8"))


def metrics_index(selection):
    index = {}
    for row in selection:
        index[(row["scope"], row["model"], str(row["horizon"]))] = row
    return index


def build_national(idx):
    agg = load_json("aggregate_national_vs_province_20261211.json")
    forecast = agg["national_forecast"]
    models = {
        "N0": ("national-seasonal-naive-n0", forecast["N0"], "候选：h≥3 推荐"),
        "B0": ("national-lightgbm-b0-v1", forecast["B0"], "推荐：h1"),
        "N2": ("national-lightgbm-n2-oil-v1", forecast["N2"], "不推荐：长视界过冲"),
    }
    rows = []
    for model, (version, value, note) in models.items():
        item = {"scope": "national", "entity": "全国", "forecast_month": MONTH,
                "horizon": 1, "model": model, "model_version": version,
                "forecast_value": round(float(value), 0), "data_cutoff": CUTOFF,
                "experiment_id": "CHRONOS-016-%s" % model, "recommendation": note}
        for h in rb.HORIZONS:
            m = idx.get(("national", model, str(h)))
            item["backtest_wape_h%d" % h] = m["wape_pct"] if m else None
        item["backtest_window"] = "12 origins 2024-12~2025-11"
        item["risk"] = ("N1 政策层无事件；h≥3 B0 递归劣化；N2 长视界 Bias 高"
                        if model != "N0" else "季节朴素，不建模结构变化")
        rows.append(item)
    return rows


def build_province(idx):
    coord = load_json("coordination_national_province_20261211.json")["forecast_2026_12"]
    forecast_rows = {r["province"]: r for r in coord["per_province"]}
    mvp = pd.read_csv(OUT17 / "province_mvp_20261211.csv", encoding="utf-8-sig")
    mvp = mvp.set_index("province")
    quality, _ = sc.load_quality()
    meta = {str(r["省份"]): {"cv": float(r["变异系数CV"]),
                             "monthly_mean": float(r["月均销量"]),
                             "region": sc.REGION.get(str(r["省份"]), "未分组")}
            for _, r in quality.iterrows()}
    size_map = sc.assign_size({p: meta[p]["monthly_mean"] for p in meta})
    rows = []
    for province, fx in forecast_rows.items():
        p1 = mvp.loc[province]
        region = meta.get(province, {}).get("region", "未分组")
        size = size_map.get(province, "未分组")
        if p1["tier"] == "受限":
            rec, risk = "P1", "受限省：仅参考，不作业务承诺"
        elif region == "东北":
            rec, risk = "P1", "A 在东北三省 h1 比 P1 差 4.40pp（CI 2.17~5.80）"
        else:
            rec, risk = "A", "A 为分配层，锚定全国 B0；非精度升级"
        item = {"scope": "province", "entity": province, "forecast_month": MONTH,
                "model": rec, "tier": p1["tier"], "region": region, "size_group": size,
                "data_cutoff": CUTOFF,
                "forecast_value": (round(float(fx["pred_A"]), 0) if rec == "A"
                                   else round(float(p1["forecast_value"]), 0)),
                "allocation_A_value": round(float(fx["pred_A"]), 0),
                "independent_P1_value": round(float(p1["forecast_value"]), 0),
                "share_last12": round(float(fx["share"]), 6),
                "model_version": ("province-allocation-a-share12-national-b0-v1"
                                  if rec == "A" else "province-lightgbm-p1-v1"),
                "experiment_id": ("CHRONOS-017-A" if rec == "A" else "CHRONOS-017-P1"),
                "risk": risk}
        for model in ("A", "P1"):
            for h in rb.HORIZONS:
                m = idx.get(("province", model, str(h)))
                item["%s_backtest_wape_h%d" % (model, h)] = m["wape_pct"] if m else None
        rows.append(item)
    frame = pd.DataFrame(rows).sort_values("forecast_value", ascending=False)
    return frame


def write_manifest(nat_rows, prov_frame, run_id, generated_at):
    sel = load_json("model_selection_significance_20261211.json")
    lines = [
        "# 预测交付包与复现说明（CHRONOS-016/017，2026-12）", "",
        "- 生成时间：%s；run_id：`%s`；Git commit `%s`" % (
            generated_at, run_id, rb.git_commit()),
        "- 预测月：%s；数据截止：%s；口径：four_class_v2（插混含增程）" % (MONTH, CUTOFF),
        "- 推荐组合：全国 h1=B0、h3—h12=N0；省级 h1—h6=P1、h12=P0；"
        "需要省加总等于全国锚时用 A（分配层），东北三省回退 P1。",
        "- 生产替换：仅方案，本轮不改生产代码/参数/接口。", "",
        "## 全国交付值", "",
        "| 模型 | 版本 | 2026-12 h1 | 回测 WAPE h1/h3/h6/h12 | 说明 |",
        "|---|---|---:|---|---|",
    ]
    for row in nat_rows:
        lines.append("| %s | %s | %.0f | %s/%s/%s/%s | %s |" % (
            row["model"], row["model_version"], row["forecast_value"],
            row["backtest_wape_h1"], row["backtest_wape_h3"],
            row["backtest_wape_h6"], row["backtest_wape_h12"], row["recommendation"]))
    lines += ["", "## 省级交付（31 省）", "",
              "- 文件：`delivery_province_20261211.csv`；每省同时给 A 与 P1 值、推荐模型、tier、区域/规模与风险。",
              "- 合计：A=%.0f、P1=%.0f；受限 4 省只参考。" % (
                  prov_frame["allocation_A_value"].sum(),
                  prov_frame["independent_P1_value"].sum()), "",
              "## 复现命令（forecast-engine 目录）", "",
              "```powershell",
              "$PY = 'E:\\AI\\data\\envs\\helloagent\\Scripts\\python.exe'",
              "& $PY -B experiments/2026-12-national-multifactor/backtests/rolling_backtest.py --task national",
              "& $PY -B experiments/2026-12-national-multifactor/backtests/stage2b_n2n3_mvp.py --task n2n3",
              "& $PY -B experiments/2026-12-national-multifactor/backtests/stage2b_n2n3_mvp.py --task c1",
              "& $PY -B experiments/2026-12-national-multifactor/backtests/stage2b_n2n3_mvp.py --task mvp",
              "& $PY -B experiments/2026-12-national-multifactor/backtests/stage2b_n2n3_mvp.py --task aggregate",
              "& $PY -B experiments/2026-12-national-multifactor/backtests/stage2c_groups_coord_sensitivity.py --task all",
              "& $PY -B experiments/2026-12-national-multifactor/backtests/stage2d_chronos_province.py --provinces all",
              "& $PY -B experiments/2026-12-national-multifactor/backtests/stage2e_selection_significance.py",
              "& $PY -B experiments/2026-12-national-multifactor/backtests/stage2f_delivery_package.py",
              "```", "",
              "## 数据与随机性", "",
              "- 全国：`data/retail_monthly.csv`，sha256 `8b36d6960add133cb4da55f72347b6faa14b3d4afc4a19596127284c05c3d351`，179 月。",
              "- 省级：`data/province_monthly_five_class.csv`，sha256 `622ce80f5d70f4fe9b690b6014417fbe1db8ac5fb9d431112e66e09e349b69a2`，59 月。",
              "- LightGBM 参数固定（N0/B0/P1 见各脚本 `NATIONAL_PARAMS`/`PROVINCE_PARAMS`），`random_state=42`；无随机切分。",
              "- 起点：12 个滚动起点 2024-12~2025-11；h=1/3/6/12；训练只用到起点及以前。",
              "- 全国 B0 run `bt-20261211-093948`；B0/N1/N2 `bt-20261211-094007`；协调 `bt-20261211-095431`；"
              "筛选/显著性 `bt-20261211-095752`；Chronos 省层 `bt-20261211-094542`。", "",
              "## 交付边界与风险", "",
              "- N1 政策层无可识别事件，标未验证；不解释为政策效应。",
              "- Chronos-2 省层用 179 个月历史，P1 用 59 个月，差值含历史长度效应，只作对照。",
              "- A 的省加总=全国 B0 是构造恒等，属分配一致性；独立回测误差见筛选报告。",
              "- 受限 4 省（上海、宁夏、青海、西藏）仅参考；单月预测不按点值承诺。",
              "- 未做生产切换、未重启 7860/8808、未提交 Git。", "",
              "## 关联产物", "",
              "- 筛选与显著性：`model_selection_significance_20261211.md`",
              "- 协调校准：`coordination_national_province_20261211.md`",
              "- 分组稳定性：CHRONOS-017 `province_group_stability_20261211.md`",
              "- Chronos-2 省层：CHRONOS-017 `backtest_province_chronos2_20261211.md`",
              "- 接口字段草案：`api_forecast_field_draft_20261211.md`", ""]
    return "\n".join(lines)


def write_api_draft(generated_at):
    return """# 预测结果字段与接口（v1 已实现，支持多视界）

- 生成时间：%s
- 状态：v1 已实现（`integrations/forecast_results_api.py`，`/forecast/v1/*`，h1/3/6/12）；
  本文件保留字段定义与边界说明，实施与验证见 `api_forecast_verification_20261211.md`。
- 原则：只读、显式标数据截止与实验编号、回测指标随值返回、缺失显式 null 或状态码。

## 1. 全国预测

`GET /forecast/v1/national?month=2026-12&model=b0&horizon=1`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| scope | string | 是 | 固定 `national` |
| month | string | 是 | 预测月 `YYYY-MM` |
| horizon | int | 是 | 1/3/6/12 |
| model | string | 是 | `n0`/`b0`/`n2`（草案仅这三个） |
| model_version | string | 是 | 如 `national-lightgbm-b0-v1` |
| forecast_value | number | 是 | 辆，整数或 1 位小数 |
| data_cutoff | string | 是 | 训练数据截止月 |
| experiment_id | string | 是 | 如 `CHRONOS-016-B0` |
| backtest | object | 是 | `{wape_pct, mae, rmse, bias_pct, window:{origins,from,to}}` |
| recommendation | string | 否 | `recommended`/`shadow`/`not_recommended` |
| risk | object | 是 | `{level:low|medium|high, notes:[...]}` |
| generated_at | string | 是 | ISO8601 带时区 |

错误：`400 invalid_month/model/horizon`；`404 not_available`；`409 model_not_ready`（无回测证据）。

## 2. 省级预测

`GET /forecast/v1/province?month=2026-12&province=广东&model=a`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| scope | string | 是 | `province` |
| province | string | 是 | 省名，必须能映射行政区划 |
| month / horizon / model | — | 是 | model=`a`/`p1`/`p0` |
| model_version | string | 是 | 如 `province-allocation-a-share12-national-b0-v1` |
| forecast_value | number | 是 | 辆 |
| allocation | object | 条件 | `{basis:"share12_x_national", anchor_model:"b0", anchor_value:number, share:number}` |
| independent_value | number | 否 | P1/P0 独立预测，便于对照 |
| tier | string | 是 | `可用`/`受限`；受限只能标参考 |
| backtest | object | 是 | 同全国，另加 `by_horizon` |
| risk | object | 是 | 含区域/规模提示与受限原因 |
| data_cutoff / experiment_id / generated_at | — | 是 | 同上 |

错误：`404 province_not_found`；`409 model_not_ready`；`422 tier_restricted`（请求方要求业务承诺时）。

## 3. 批量与元数据

- `GET /forecast/v1/province?month=2026-12&model=a` 返回 `{items:[...], total, tier_summary}`；
  受限省在 `items` 中保留，`tier=受限`。
- `GET /forecast/v1/meta` 返回 `{data_cutoff, caliber:"four_class_v2", available_models, experiment_ids, generated_at}`。
- 所有接口只读；不得在响应中暴露训练数据行、凭据或内部路径。

## 4. 兼容与验收

- 新接口与现有 8808 `/province/forecast` 并存；未实现前不得声称已上线。
- 上线前验收：字段齐全、受限省显式标注、回测窗口与实验编号可追溯、无未来信息、失败不返回 200 空值。
""" % generated_at


def main():
    run_id = "bt-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    selection = load_json("model_selection_significance_20261211.json")["selection"]
    idx = metrics_index(selection)
    nat_rows = build_national(idx)
    prov_frame = build_province(idx)

    nat_csv = OUT16 / "delivery_national_20261211.csv"
    pd.DataFrame(nat_rows).to_csv(nat_csv, index=False, encoding="utf-8-sig")
    (OUT16 / "delivery_national_20261211.json").write_text(
        json.dumps({"run_id": run_id, "generated_at": generated_at,
                    "prediction_month": MONTH, "data_cutoff": CUTOFF,
                    "items": nat_rows}, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8")

    prov_csv = OUT17 / "delivery_province_20261211.csv"
    prov_frame.to_csv(prov_csv, index=False, encoding="utf-8-sig")
    (OUT17 / "delivery_province_20261211.json").write_text(
        json.dumps({"run_id": run_id, "generated_at": generated_at,
                    "prediction_month": MONTH, "data_cutoff": CUTOFF,
                    "items": json.loads(prov_frame.to_json(orient="records"))},
                   ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    manifest = OUT16 / "delivery_manifest_20261211.md"
    manifest.write_text(write_manifest(nat_rows, prov_frame, run_id, generated_at),
                        encoding="utf-8")
    api = OUT16 / "api_forecast_field_draft_20261211.md"
    api.write_text(write_api_draft(generated_at), encoding="utf-8")
    print("delivery done:", nat_csv, prov_csv, manifest, api)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
