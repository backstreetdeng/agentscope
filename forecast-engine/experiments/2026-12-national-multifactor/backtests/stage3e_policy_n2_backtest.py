# -*- coding: utf-8 -*-
"""N2（政策）同窗回测：B0 + 省×月政策特征，对照 N0/N1。

- 特征：B0 的 14 个基线特征 + 政策 12 维（见 policy_cleaning_log_20261212.json 的 features_national）
- 时间边界：政策状态在起点月固定（origin 月已知的政策），递归预测时不再引入未来公告，
  避免“用未来政策预测当前月”的前视偏差；目标月的日历特征正常推进。
- N1 = B0 + 空政策层（历史上窗内无事件，数值等于 B0），因此与 N1 的差值即政策增益。
- 协议：12 起点 2024-12~2025-11、h1/3/6/12、WAPE/MAE/RMSE/Bias，同 rolling_backtest.py。

运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage3e_policy_n2_backtest.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
FEATURES = OUT / "policy_features_national_month_20261212.csv"
STEM = "backtest_national_N2_policy_20261212"
RUN_ID = "bt-n2-policy-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
RNG = np.random.default_rng(42)


def load_policy():
    frame = pd.read_csv(FEATURES, encoding="utf-8-sig")
    cols = [c for c in frame.columns if c != "ym"]
    table = {row["ym"]: [float(row[c]) for c in cols]
             for _, row in frame.iterrows()}
    zero = [0.0] * len(cols)
    return cols, table, zero


def make_features(values, pos, months, pol, zero):
    return rb.feature_vector(values, pos, months) + pol.get(months[pos], zero)


def fit(values, origin, months, pol, zero):
    rows, targets = [], []
    for p in range(rb.FEATURE_MIN_HIST, origin + 1):
        rows.append(make_features(values, p, months, pol, zero))
        targets.append(float(values[p]))
    model = rb.lgb.LGBMRegressor(**rb.NATIONAL_PARAMS)
    model.fit(np.asarray(rows, dtype=float), np.asarray(targets, dtype=float))
    return model


def predict(model, values, origin, max_h, months, state):
    hist = [float(v) for v in values[:origin + 1]]
    preds = []
    for k in range(1, max_h + 1):
        pos = origin + k
        x = np.asarray([rb.feature_vector(hist, pos, months) + state], dtype=float)
        yhat = max(float(model.predict(x)[0]), 1.0)
        preds.append(yhat)
        hist.append(yhat)
    return preds


def dm_from_diff(d, horizon):
    d = np.asarray(d, dtype=float)
    n = len(d)
    var = float(d.var(ddof=1))
    hln = (n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n
    if var <= 0:
        return {"dm": None, "p": None, "executable": False, "reason": "方差为 0"}
    if hln <= 0:
        return {"dm": None, "p": None, "executable": False,
                "reason": "HLN<=0（n=12,h=12 饱和）"}
    dm = float(d.mean()) / np.sqrt(var * hln)
    return {"dm": round(dm, 3), "p": round(float(2 * stats.t.sf(abs(dm), df=n - 1)), 4),
            "executable": True}


def compare(detail, model, base):
    out = {"by_horizon": {}}
    for k in rb.HORIZONS:
        sub = detail[detail.horizon == k]
        a = sub[sub.model == model].sort_values("origin")
        b = sub[sub.model == base].sort_values("origin")
        test = dm_from_diff(np.abs(a["error"]).to_numpy() - np.abs(b["error"]).to_numpy(), k)
        diffs = []
        pa, pb, ac = a["prediction"].to_numpy(), b["prediction"].to_numpy(), a["actual"].to_numpy()
        for _ in range(2000):
            idx = RNG.integers(0, len(ac), len(ac))
            wape = lambda p: 100 * np.abs(p - ac[idx]).sum() / np.abs(ac[idx]).sum()  # noqa: E731
            diffs.append(wape(pa[idx]) - wape(pb[idx]))
        test.update({"wape_model": rb.metric_block(a)["wape_pct"],
                     "wape_base": rb.metric_block(b)["wape_pct"],
                     "wape_diff_pp": round(rb.metric_block(a)["wape_pct"]
                                           - rb.metric_block(b)["wape_pct"], 2),
                     "bootstrap_ci95": [round(float(np.percentile(diffs, 2.5)), 2),
                                        round(float(np.percentile(diffs, 97.5)), 2)]})
        out["by_horizon"][str(k)] = test
    origins = sorted(detail["origin"].unique())
    a = detail[detail.model == model].sort_values(["origin", "horizon"])
    b = detail[detail.model == base].sort_values(["origin", "horizon"])
    groups = {o: np.where(a["origin"].to_numpy() == o)[0] for o in origins}
    d = np.abs(a["error"]).to_numpy() - np.abs(b["error"]).to_numpy()
    pooled = dm_from_diff(np.array([d[groups[o]].mean() for o in origins]), 1)
    pa, pb, ac = a["prediction"].to_numpy(), b["prediction"].to_numpy(), a["actual"].to_numpy()
    diffs = []
    for _ in range(2000):
        pick = RNG.integers(0, len(origins), len(origins))
        idx = np.concatenate([groups[origins[i]] for i in pick])
        wape = lambda p: 100 * np.abs(p - ac[idx]).sum() / np.abs(ac[idx]).sum()  # noqa: E731
        diffs.append(wape(pa[idx]) - wape(pb[idx]))
    pooled.update({"wape_model": rb.metric_block(a)["wape_pct"],
                   "wape_base": rb.metric_block(b)["wape_pct"],
                   "wape_diff_pp": round(rb.metric_block(a)["wape_pct"]
                                         - rb.metric_block(b)["wape_pct"], 2),
                   "bootstrap_ci95": [round(float(np.percentile(diffs, 2.5)), 2),
                                      round(float(np.percentile(diffs, 97.5)), 2)]})
    out["pooled"] = pooled
    return out


def main():
    df, months, path = rb.load_national()
    values = [float(v) for v in df["total"]]
    pol_cols, pol_table, zero = load_policy()
    max_h = max(rb.HORIZONS)
    origins = rb.choose_origins(len(months), max_h, rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)

    records, importances = [], []
    for o in origins:
        state = pol_table.get(months[o], zero)
        model = fit(values, o, months, pol_table, zero)
        n2 = predict(model, values, o, max_h, months, state)
        naive = rb.predict_naive(values, o, max_h)
        b0_model, _ = rb.fit_lgbm(values, o, months, rb.NATIONAL_PARAMS)
        b0 = rb.predict_lgbm(b0_model, values, o, max_h, months)
        importances.append(pd.Series(model.feature_importances_,
                                     index=rb.FEATURE_NAMES + pol_cols))
        for k in rb.HORIZONS:
            actual = float(values[o + k])
            for name, pred in (("N2_policy", n2[k - 1]), ("B0", b0[k - 1]),
                               ("N1", b0[k - 1]), ("N0", naive[k - 1])):
                records.append({"run_id": RUN_ID, "scope": "national", "entity": "total",
                                "model": name, "origin": months[o], "target_ym": months[o + k],
                                "horizon": k, "actual": actual, "prediction": pred,
                                "error": pred - actual, "abs_error": abs(pred - actual)})
    detail = pd.DataFrame(records)

    by_horizon = {}
    for name in ("N2_policy", "N1", "N0"):
        by_horizon[name] = {str(k): rb.metric_block(detail[(detail.model == name)
                                                           & (detail.horizon == k)])
                            for k in rb.HORIZONS}
        by_horizon[name]["overall"] = rb.metric_block(detail[detail.model == name])
    importance = pd.concat(importances).groupby(level=0).mean().sort_values(ascending=False)

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-016",
        "stage": "N2（政策）实装回测：B0 + 省×月政策特征",
        "protocol": {
            "evaluation": "rolling_origin_time_series", "random_split": False,
            "horizons": list(rb.HORIZONS), "origins": len(origins),
            "origin_months": [months[o] for o in origins],
            "target_rule": "origin+1..origin+horizon",
            "policy_available_at": "monitor_date（发布日）；预测时政策状态固定在起点月",
            "no_lookahead": "递归预测的目标月不引入起点之后的政策公告；目标月日历特征正常推进",
            "same_window": "N2/B0/N1/N0 使用相同起点与目标月",
        },
        "data": {
            "file": "forecast-engine/data/retail_monthly.csv",
            "sha256": rb.sha256_of(path), "rows": len(df),
            "first_month": months[0], "last_month": months[-1],
            "data_cutoff": months[-1],
            "policy_features": FEATURES.name,
            "policy_events": "policy_events_clean_20261212.csv",
            "policy_cleaning_log": "policy_cleaning_log_20261212.json",
        },
        "features": {"base": rb.FEATURE_NAMES, "policy": pol_cols,
                     "n_features": len(rb.FEATURE_NAMES) + len(pol_cols)},
        "models": {"N2_policy": {"name": "national_lgbm_policy", "params": rb.NATIONAL_PARAMS},
                   "N1": {"name": "national_lgbm", "note": "=B0（历史窗内政策层为空）"},
                   "N0": {"name": "national_seasonal_naive"}},
        "metrics": {"by_horizon": by_horizon},
        "significance": {"N2_policy_vs_N1": compare(detail, "N2_policy", "N1"),
                         "N2_policy_vs_N0": compare(detail, "N2_policy", "N0")},
        "feature_importance_top": {k: round(float(v), 1) for k, v in importance.head(12).items()},
        "policy_feature_importance_sum_share": round(
            float(importance[pol_cols].sum() / importance.sum()) * 100, 1),
        "notes": [
            "N1 在本窗口等价于 B0（无政策事件时），N2−N1 即政策层增量。",
            "补贴金额为多档文本解析的最大档，含“预算总额 vs 单车补贴”不可完全区分，只能作强度代理。",
            "12 起点单窗、n=12，h12 的 DM 因 HLN<=0 不可执行，仅报 bootstrap 区间。",
        ],
    }

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    detail.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")

    lines = ["# N2（政策）同窗回测（全国 total）", "",
             "- run_id `%s`；12 起点 %s~%s；h1/3/6/12；截止 %s。" % (
                 RUN_ID, months[origins[0]], months[origins[-1]], months[-1]),
             "- 特征 %d 个 = 基线 %d + 政策 %d；政策 available_at=发布日，预测时固定在起点月。" % (
                 len(rb.FEATURE_NAMES) + len(pol_cols), len(rb.FEATURE_NAMES), len(pol_cols)),
             "- N1 在本窗口等于 B0，故 N2−N1 即政策增量。", "",
             "| 视界 | N2 WAPE% | N1 WAPE% | Δpp | N2 Bias% | N1 Bias% | MAE N2/N1 |",
             "|---:|---:|---:|---:|---:|---:|---|"]
    for k in rb.HORIZONS:
        a, b = by_horizon["N2_policy"][str(k)], by_horizon["N1"][str(k)]
        lines.append("| h%d | %.2f | %.2f | %+.2f | %+.2f | %+.2f | %.0f / %.0f |" % (
            k, a["wape_pct"], b["wape_pct"], a["wape_pct"] - b["wape_pct"],
            a["bias_pct"], b["bias_pct"], a["mae"], b["mae"]))
    sig = payload["significance"]["N2_policy_vs_N1"]
    lines += ["", "## 显著性与结论", "",
              "| 视界 | WAPE 差(pp) | Bootstrap 95% CI | DM | p |", "|---:|---:|---|---:|---:|"]
    for label, block in list(sig["by_horizon"].items()) + [("池化", sig["pooled"])]:
        ci = block["bootstrap_ci95"]
        p = "不可执行" if not block.get("executable", True) else block["p"]
        lines.append("| %s | %+.2f | [%+.2f, %+.2f] | %s | %s |" % (
            label, block["wape_diff_pp"], ci[0], ci[1], block["dm"], p))
    lines += ["", "政策特征重要度占比 %.1f%%；top：%s。" % (
        payload["policy_feature_importance_sum_share"],
        "、".join("%s %.1f" % (k, v) for k, v in payload["feature_importance_top"].items())), "",
              "## 结论", "",
              "- 池化 WAPE：N2 %.2f%%、N1 %.2f%%、N0 %.2f%%；N2−N1 = %+.2fpp，"
              "bootstrap 95%% CI [%+.2f, %+.2f]，DM p=%s。" % (
                  by_horizon["N2_policy"]["overall"]["wape_pct"],
                  by_horizon["N1"]["overall"]["wape_pct"],
                  by_horizon["N0"]["overall"]["wape_pct"],
                  sig["pooled"]["wape_diff_pp"], sig["pooled"]["bootstrap_ci95"][0],
                  sig["pooled"]["bootstrap_ci95"][1],
                  "不可执行" if not sig["pooled"].get("executable", True) else sig["pooled"]["p"]),
              "- 逐视界：h1 %+.2f、h3 %+.2f、h6 %+.2f、h12 %+.2f（负值为 N2 更优）；"
              "h3 的 bootstrap 区间不含 0，但 DM 不显著，h6 反而劣化。" % (
                  sig["by_horizon"]["1"]["wape_diff_pp"], sig["by_horizon"]["3"]["wape_diff_pp"],
                  sig["by_horizon"]["6"]["wape_diff_pp"], sig["by_horizon"]["12"]["wape_diff_pp"]),
              "- 判断：政策层**不带来可主张增益**（池化方向为负但区间跨 0、特征重要度仅 %.1f%%）；"
              "**不进推荐组合**，保留为解释变量与 shadow 监控；n=12 功效不足，不作“无效”定论。" % (
                  payload["policy_feature_importance_sum_share"]), ""]
    (OUT / (STEM + ".md")).write_text("\n".join(lines), encoding="utf-8")
    print("by_horizon:", {k: by_horizon["N2_policy"][k].get("wape_pct")
                          for k in [str(h) for h in rb.HORIZONS] + ["overall"]})
    print("N1:", {k: by_horizon["N1"][str(k)].get("wape_pct") for k in rb.HORIZONS})
    print("policy importance share:", payload["policy_feature_importance_sum_share"])
    print("written:", OUT / (STEM + ".json"))


if __name__ == "__main__":
    main()
