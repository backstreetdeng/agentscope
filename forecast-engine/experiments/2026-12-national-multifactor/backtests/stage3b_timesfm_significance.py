# -*- coding: utf-8 -*-
"""TimesFM 显著性检验（CHRONOS-016，全国 total）。

对 TimesFM_direct / TimesFM_rec 分别与 N0、B0 做逐视界与池化检验：
- DM 检验（Harvey-Leybourne-Newbold 小样本修正，t(n-1) 双侧）；
- 配对 bootstrap（按起点重采样 2000 次，WAPE 差 95% 百分位区间）。
n=12 起点，功效有限，只作方向性证据。

运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage3b_timesfm_significance.py
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
DETAIL = OUT / "backtest_national_timesfm_20261211_detail.csv"
STEM = "significance_timesfm_20261211"
RNG = np.random.default_rng(42)
BOOT = 2000


def wape(pred, actual):
    return 100.0 * np.abs(pred - actual).sum() / np.abs(actual).sum()


def dm_from_diff(d, horizon):
    """DM(HLN) on loss differentials. h 使 HLN<=0 时判定检验不可执行。"""
    d = np.asarray(d, dtype=float)
    n = len(d)
    mean = float(d.mean())
    var = float(d.var(ddof=1))
    hln = (n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n
    if var <= 0:
        return {"dm": None, "p": None, "mean_diff": round(mean, 1),
                "executable": False, "reason": "损失差方差为 0"}
    if hln <= 0:
        return {"dm": None, "p": None, "mean_diff": round(mean, 1), "executable": False,
                "reason": "HLN=%.3f<=0（n=%d, h=%d 饱和），DM 不可执行" % (hln, n, horizon)}
    dm = mean / np.sqrt(var * hln)
    p = float(2 * stats.t.sf(abs(dm), df=n - 1))
    return {"dm": round(float(dm), 3), "p": round(p, 4), "mean_diff": round(mean, 1),
            "executable": True}


def boot_wape_diff(pred_a, pred_b, actual, groups):
    diffs = []
    keys = list(groups)
    n = len(keys)
    for _ in range(BOOT):
        pick = RNG.integers(0, n, n)
        idx = np.concatenate([groups[keys[i]] for i in pick])
        diffs.append(wape(pred_a[idx], actual[idx]) - wape(pred_b[idx], actual[idx]))
    return {"ci95": [round(float(np.percentile(diffs, 2.5)), 2),
                     round(float(np.percentile(diffs, 97.5)), 2)],
            "mean": round(float(np.mean(diffs)), 2)}


def compare(detail, model, base):
    result = {"by_horizon": {}}
    for k in rb.HORIZONS:
        sub = detail[(detail.horizon == k)]
        a = sub[sub.model == model].sort_values(["origin"])
        b = sub[sub.model == base].sort_values(["origin"])
        test = dm_from_diff(np.abs(a["error"].to_numpy()) - np.abs(b["error"].to_numpy()), k)
        groups = {o: np.array([i]) for i, o in enumerate(a["origin"])}
        boot = boot_wape_diff(a["prediction"].to_numpy(), b["prediction"].to_numpy(),
                              a["actual"].to_numpy(), groups)
        wape_model = rb.metric_block(a)["wape_pct"]
        wape_base = rb.metric_block(b)["wape_pct"]
        test.update({"wape_model": wape_model, "wape_base": wape_base,
                     "wape_diff_pp": round(wape_model - wape_base, 2),
                     "bootstrap": boot})
        result["by_horizon"][str(k)] = test
    origins = sorted(detail["origin"].unique())
    a = detail[detail.model == model].sort_values(["origin", "horizon"])
    b = detail[detail.model == base].sort_values(["origin", "horizon"])
    groups = {o: np.where(a["origin"].to_numpy() == o)[0] for o in origins}
    d_point = np.abs(a["error"].to_numpy()) - np.abs(b["error"].to_numpy())
    d_by_origin = np.array([d_point[groups[o]].mean() for o in origins])
    pooled_test = dm_from_diff(d_by_origin, 1)
    pooled_test["basis"] = "按起点对 4 个视界的绝对误差差取均值后做 n=12 的 DM（h=1）"
    pooled_test.update({
        "wape_model": rb.metric_block(a)["wape_pct"],
        "wape_base": rb.metric_block(b)["wape_pct"],
        "wape_diff_pp": round(rb.metric_block(a)["wape_pct"] - rb.metric_block(b)["wape_pct"], 2),
        "bootstrap": boot_wape_diff(a["prediction"].to_numpy(), b["prediction"].to_numpy(),
                                    a["actual"].to_numpy(), groups)})
    result["pooled"] = pooled_test
    return result


def main():
    detail = pd.read_csv(DETAIL, encoding="utf-8-sig")
    payload = {
        "run_id": "sig-timesfm-20261211",
        "task": "CHRONOS-016",
        "method": {
            "dm": "Diebold-Mariano on absolute-error differentials, HLN small-sample correction, t(n-1) two-sided",
            "bootstrap": "paired resample by origin (%d reps), 95%% percentile CI of WAPE difference" % BOOT,
            "n_origins": 12, "limit": "n=12 功效低；p<0.05 仅说明在本窗内差异难以用噪声解释，不外推",
        },
        "source": str(DETAIL.name),
        "comparisons": {},
    }
    for model in ("TimesFM_direct", "TimesFM_rec"):
        payload["comparisons"][model] = {}
        for base in ("N0", "B0"):
            payload["comparisons"][model][base] = compare(detail, model, base)

    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# TimesFM 显著性检验（全国 total，12 起点）", "",
             "- 方法：DM 检验（绝对误差差、HLN 修正、t(n-1) 双侧）+ 按起点配对 bootstrap（%d 次，95%% CI）。" % BOOT,
             "- 限制：n=12，功效有限；下表 p 值只说明本窗内差异是否可归因噪声。", "",
             "| 对比 | 视界 | WAPE 差(pp) | Bootstrap 95% CI | DM | p |", "|---|---:|---:|---|---:|---:|"]
    for model, bases in payload["comparisons"].items():
        for base, block in bases.items():
            for label, block2 in list(block["by_horizon"].items()) + [("池化", block["pooled"])]:
                ci = block2["bootstrap"]["ci95"]
                p_text = "不可执行" if block2.get("executable") is False else str(block2["p"])
                lines.append("| %s vs %s | %s | %+.2f | [%+.2f, %+.2f] | %s | %s |" % (
                    model, base, label, block2["wape_diff_pp"], ci[0], ci[1],
                    block2["dm"], p_text))
    (OUT / (STEM + ".md")).write_text("\n".join(lines) + "\n", encoding="utf-8")
    for model, bases in payload["comparisons"].items():
        for base, block in bases.items():
            p = block["pooled"]
            print("%s vs %s 池化 %+.2f pp CI %s p=%s" % (
                model, base, p["wape_diff_pp"], p["bootstrap"]["ci95"], p["p"]))
    print("written:", OUT / (STEM + ".json"))


if __name__ == "__main__":
    main()
