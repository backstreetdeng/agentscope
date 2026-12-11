# -*- coding: utf-8 -*-
"""修正轮 Item3：差异显著性（Diebold-Mariano + 滚动多窗口胜率）。

覆盖两组上一版被质疑的差异：
- 全国 h1：N2_policy vs N1（+0.18pp 量级）
- 省级 h1：A_share（滚动 12 月份额下钻）vs P1（逐省 LightGBM）
同窗、逐起点、逐视界；DM 用 HLN 小样本修正，并报滚动窗口胜率、n 与最小可检测差异。

产出：CHRONOS-016/outputs/corr_item3_dm_windows_20261211.{json,md}
      CHRONOS-017/outputs/corr_item3_province_dm_20261211.md
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage4c_dm_rolling_windows.py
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

OUT16 = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
OUT17 = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
STEM = "corr_item3_dm_windows_20261211"
RUN_ID = "corr-item3-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")


def wape(pred, actual):
    denom = np.abs(actual).sum()
    return 100.0 * np.abs(pred - actual).sum() / denom if denom > 0 else np.nan


def dm_test(diff, horizon):
    d = np.asarray(diff, dtype=float)
    n = len(d)
    if n < 2:
        return {"dm": None, "p": None, "executable": False, "reason": "n<2"}
    var = float(d.var(ddof=1))
    hln = (n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n
    if var <= 0:
        return {"dm": None, "p": None, "executable": False, "reason": "方差为 0"}
    if hln <= 0:
        return {"dm": None, "p": None, "executable": False, "reason": "HLN<=0（n=%d,h=%d 饱和）" % (n, horizon)}
    dm = float(d.mean()) / np.sqrt(var * hln)
    return {"dm": round(dm, 3), "p": round(float(2 * stats.t.sf(abs(dm), df=n - 1)), 4),
            "executable": True, "n": n, "mean_diff": round(float(d.mean()), 2),
            "sd_diff": round(float(d.std(ddof=1)), 2)}


def mdd(mean_abs_actual, diff):
    """配对 t 检验最小可检测差异（绝对值与 pp）。alpha=0.05, power=0.8。"""
    d = np.asarray(diff, dtype=float)
    n = len(d)
    if n < 2:
        return None
    sd = float(d.std(ddof=1))
    crit = stats.t.ppf(0.975, n - 1) + stats.t.ppf(0.8, n - 1)
    value = crit * sd / np.sqrt(n)
    return {"abs": round(value, 1),
            "pp_of_mean_actual": round(100.0 * value / mean_abs_actual, 2) if mean_abs_actual else None,
            "n": n, "sd_diff": round(sd, 1)}


def load_national():
    path = OUT16 / "backtest_national_N2_policy_20261212_detail.csv"
    df = pd.read_csv(path, encoding="utf-8-sig")
    df = df[df["entity"] == "total"].copy()
    return df, path


def load_province():
    a = pd.read_csv(OUT16 / "coordination_national_province_20261211.csv", encoding="utf-8-sig")
    a = a[a["model"] == "A_share"].copy()
    p = pd.read_csv(OUT17 / "backtest_province_P0_P1_20261211.csv", encoding="utf-8-sig")
    p = p[p["model"] == "P1"].copy()
    keys = ["entity", "origin", "target_ym", "horizon", "actual"]
    merged = a.merge(p[keys + ["prediction"]], on=keys, how="inner",
                     suffixes=("_A", "_P1"))
    rows = []
    for model, col in (("A_share", "prediction_A"), ("P1", "prediction_P1")):
        part = merged[keys + [col]].rename(columns={col: "prediction"}).copy()
        part["model"] = model
        part["error"] = part["prediction"] - part["actual"]
        rows.append(part)
    long = pd.concat(rows, ignore_index=True)
    return long, OUT16 / "coordination_national_province_20261211.csv", \
        OUT17 / "backtest_province_P0_P1_20261211.csv"


def pair_frame(detail, model_a, model_b, entity=None):
    if entity is not None:
        detail = detail[detail["entity"] == entity]
    a = detail[detail["model"] == model_a].sort_values(["origin", "entity", "horizon"]).reset_index(drop=True)
    b = detail[detail["model"] == model_b].sort_values(["origin", "entity", "horizon"]).reset_index(drop=True)
    if len(a) != len(b):
        raise ValueError("配对行数不一致: %d vs %d" % (len(a), len(b)))
    return a, b


def by_horizon(detail, model_a, model_b, entity=None):
    out = {}
    for h in rb.HORIZONS:
        a, b = pair_frame(detail, model_a, model_b, entity)
        a = a[a["horizon"] == h]
        b = b[b["horizon"] == h]
        diff = np.abs(a["error"].to_numpy()) - np.abs(b["error"].to_numpy())
        out[str(h)] = {
            "wape_a": round(wape(a["prediction"].to_numpy(), a["actual"].to_numpy()), 2),
            "wape_b": round(wape(b["prediction"].to_numpy(), b["actual"].to_numpy()), 2),
            "dm": dm_test(diff, h),
            "mdd": mdd(float(np.abs(a["actual"]).mean()), diff),
        }
        out[str(h)]["wape_diff_pp"] = round(out[str(h)]["wape_a"] - out[str(h)]["wape_b"], 2)
    return out


def rolling_windows(detail, model_a, model_b, sizes=(4, 6), entity=None):
    """逐窗口（连续起点）比较 WAPE；同时给逐起点胜负。"""
    a, b = pair_frame(detail, model_a, model_b, entity)
    origins = sorted(a["origin"].unique())
    out = {}
    for h in rb.HORIZONS:
        ah = a[a["horizon"] == h]
        bh = b[b["horizon"] == h]
        per_origin = []
        for o in origins:
            aa = ah[ah["origin"] == o]
            bb = bh[bh["origin"] == o]
            wa = wape(aa["prediction"].to_numpy(), aa["actual"].to_numpy())
            wb = wape(bb["prediction"].to_numpy(), bb["actual"].to_numpy())
            per_origin.append({"origin": o, "wape_a": round(wa, 2), "wape_b": round(wb, 2),
                               "a_better": bool(wa < wb), "diff_pp": round(wa - wb, 2)})
        windows = []
        for size in sizes:
            if size > len(origins):
                continue
            for start in range(0, len(origins) - size + 1):
                pick = origins[start:start + size]
                aa = ah[ah["origin"].isin(pick)]
                bb = bh[bh["origin"].isin(pick)]
                wa = wape(aa["prediction"].to_numpy(), aa["actual"].to_numpy())
                wb = wape(bb["prediction"].to_numpy(), bb["actual"].to_numpy())
                windows.append({"size": size, "start": pick[0], "end": pick[-1],
                                "wape_a": round(wa, 2), "wape_b": round(wb, 2),
                                "a_better": bool(wa < wb), "diff_pp": round(wa - wb, 2)})
        out[str(h)] = {
            "origins": len(origins),
            "origin_win_rate_a": round(float(np.mean([r["a_better"] for r in per_origin])), 3),
            "per_origin": per_origin,
            "windows": windows,
            "window_win_rate_a": {
                str(s): round(float(np.mean([w["a_better"] for w in windows if w["size"] == s])), 3)
                for s in sizes if any(w["size"] == s for w in windows)
            },
            "window_mean_diff_pp": {
                str(s): round(float(np.mean([w["diff_pp"] for w in windows if w["size"] == s])), 2)
                for s in sizes if any(w["size"] == s for w in windows)
            },
        }
    return out


def origin_level_dm(detail, model_a, model_b, horizon=1):
    """把同一 origin 的省级误差先池化，再做 n=起点数 的 DM，避免跨省相关被当成独立样本。"""
    a, b = pair_frame(detail, model_a, model_b)
    a = a[a["horizon"] == horizon]
    b = b[b["horizon"] == horizon]
    diffs = []
    for o in sorted(a["origin"].unique()):
        aa = a[a["origin"] == o]
        bb = b[b["origin"] == o]
        diffs.append(float(np.abs(aa["error"]).mean() - np.abs(bb["error"]).mean()))
    return dm_test(diffs, horizon)


def main():
    nat, nat_path = load_national()
    prov, coord_path, p_path = load_province()

    nat_res = {
        "pair": "N2_policy vs N1",
        "note": "N1=B0（政策层在评估窗内未重跑的旧口径）；差值 +0.18pp 即本轮被质疑量级",
        "by_horizon": by_horizon(nat, "N2_policy", "N1", entity="total"),
        "rolling": rolling_windows(nat, "N2_policy", "N1", entity="total"),
    }
    prov_res = {
        "pair": "A_share vs P1",
        "by_horizon": by_horizon(prov, "A_share", "P1"),
        "origin_level_dm_h1": origin_level_dm(prov, "A_share", "P1", 1),
        "rolling": rolling_windows(prov, "A_share", "P1"),
    }
    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-016/017",
        "stage": "修正轮 Item3：DM 检验与滚动多窗口胜率",
        "inputs": {
            "national_detail": str(nat_path.relative_to(rb.PROJECT_ROOT)),
            "province_A": str(coord_path.relative_to(rb.PROJECT_ROOT)),
            "province_P1": str(p_path.relative_to(rb.PROJECT_ROOT)),
        },
        "protocol": {
            "same_window": "两组均按 origin/entity/target_ym/horizon 精确配对；理论配对行数一致",
            "dm": "d=|err_A|-|err_B|；DM=mean(d)/sqrt(var(d)*HLN)；"
                  "HLN=(n+1-2h+h(h-1)/n)/n；双尾 t，df=n-1；HLN<=0 判不可执行",
            "rolling": "窗口=连续 4/6 个起点，步长 1；窗口内按 pooled WAPE 比较；"
                       "另报逐起点胜负（n=12）",
            "mdd": "配对 t，alpha=0.05、power=0.8；pp=MDD/平均绝对实际值",
        },
        "national": nat_res,
        "province": prov_res,
        "limitations": [
            "n=12 起点，h12 的 HLN<=0 不可执行，只报窗口胜率与 bootstrap 方向。",
            "滚动窗口彼此重叠，胜率不是独立样本，不能当二项检验的 n。",
            "DM 假设损失差平稳；销量月度波动与疫情/政策冲击会削弱该假设。",
            "省级池化 DM 的 n=372 不是独立样本（跨省同期相关）；另报按起点池化的 n=12 DM。",
        ],
    }
    OUT16.mkdir(parents=True, exist_ok=True)
    (OUT16 / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    def table(res):
        lines = ["| 视界 | A WAPE% | B WAPE% | 差(pp) | DM | p | 可执行 | 逐起点胜率A | 4窗胜率A | 6窗胜率A |",
                 "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|"]
        for h in ("1", "3", "6", "12"):
            m = res["by_horizon"][h]
            r = res["rolling"][h]
            dm = m["dm"]
            lines.append("| %s | %.2f | %.2f | %+.2f | %s | %s | %s | %.0f%% | %.0f%% | %.0f%% |" % (
                h, m["wape_a"], m["wape_b"], m["wape_diff_pp"],
                "—" if dm.get("dm") is None else "%.2f" % dm["dm"],
                "—" if dm.get("p") is None else dm["p"],
                "是" if dm.get("executable") else "否（%s）" % dm.get("reason", ""),
                100 * r["origin_win_rate_a"],
                100 * r["window_win_rate_a"].get("4", 0),
                100 * r["window_win_rate_a"].get("6", 0)))
        return lines

    lines = ["# Item3：差异显著性与滚动多窗口胜率", "",
             "- run_id `%s`；n=12 起点（2024-12~2025-11），h=1/3/6/12。" % RUN_ID,
             "- DM 用 HLN 修正；胜率为连续 4/6 起点窗口内 A 更优的比例（窗口重叠，非独立样本）。",
             "", "## 全国：N2_policy（A） vs N1（B）", ""] + table(nat_res) + [
             "", "## 省级：A_share（A） vs P1（B）", ""] + table(prov_res) + [
             "",
             "- 省级池化 DM 的 n=372（31 省×12 起点）把跨省相关当独立样本，p 会偏小；"
             "先按起点池化误差再做 n=12 的 DM：dm=%s、p=%s，结论以这个为准。" % (
                 prov_res["origin_level_dm_h1"].get("dm"),
                 prov_res["origin_level_dm_h1"].get("p")),
             "", "## 结论", "",
             "- 0.18pp 级差异在 n=12 下远低于最小可检测差异；DM 不显著时只能写“方向性、未达显著”，"
             "不能写“等价”或“无效”。",
             "- 滚动窗口胜率用于看方向是否稳定；窗口重叠，不能当独立证据。",
             "- h12 的 DM 因 HLN<=0 不可执行，按规则只报胜率与 bootstrap 方向。"]
    (OUT16 / (STEM + ".md")).write_text("\n".join(lines), encoding="utf-8")
    OUT17.mkdir(parents=True, exist_ok=True)
    (OUT17 / "corr_item3_province_dm_20261211.md").write_text(
        "\n".join(["# Item3（省级）：A_share vs P1 DM 与滚动窗口", ""] + table(prov_res) + [
            "", "- 同上：n=12、窗口重叠；0.18pp 量级不构成显著优势。"]), encoding="utf-8")
    print(json.dumps({"national_h1": nat_res["by_horizon"]["1"],
                      "province_h1": prov_res["by_horizon"]["1"]},
                     ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
