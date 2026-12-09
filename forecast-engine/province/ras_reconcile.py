# -*- coding: utf-8 -*-
"""分省 × 四类 行列双向配平（RAS/IPF），开关默认关闭。

目标：让「省 × 类」矩阵同时满足
- 行约束：每个省四类之和 = 该省总量预测；
- 列约束：每个类 31 省之和 = 全国该类预测。
初值用现有分省份额分配结果，交替缩放行、列到同时收敛。

硬约束：
- 行和 / 列和误差为浮点级（默认相对 1e-10、绝对 1e-6 辆）；
- 不得出现负值，不得出现 <1 辆的格（若经典 RAS 触底，自动改用
  「平移下界」IPF：先减去 1 辆再配平，最后加回，保证最小格 ≥1）。

开关：环境变量 FORECAST_PROVINCE_RAS
- 未设置、空值、0/false/off/no → 关闭（默认，原表原样返回，逐格一致）；
- 1/true/on/yes → 开启。
"""
from __future__ import annotations

import os

import numpy as np
import pandas as pd

ENV = "FORECAST_PROVINCE_RAS"
PTS = ["ice", "bev", "phev", "hev"]
MIN_CELL = 1.0
TOL_REL = 1e-10
TOL_ABS = 1e-6
MAX_ITER = 2000


def enabled():
    """开关默认关闭；仅显式 1/true/on/yes 开启。"""
    return os.environ.get(ENV, "").strip().lower() in ("1", "true", "on", "yes")


def _ipf(x0, row_t, col_t, tol_rel=TOL_REL, tol_abs=TOL_ABS, max_iter=MAX_ITER):
    """经典 IPF：交替缩放行、列，返回配平矩阵与收敛信息。"""
    x = np.array(x0, dtype=float, copy=True)
    row_t = np.asarray(row_t, dtype=float)
    col_t = np.asarray(col_t, dtype=float)
    it = 0
    row_abs = col_abs = np.inf
    row_rel = col_rel = np.inf
    for it in range(1, max_iter + 1):
        rs = x.sum(axis=1)
        r = np.divide(row_t, rs, out=np.ones_like(row_t), where=rs > 0)
        x *= r[:, None]
        cs = x.sum(axis=0)
        c = np.divide(col_t, cs, out=np.ones_like(col_t), where=cs > 0)
        x *= c[None, :]

        row_abs = float(np.abs(x.sum(axis=1) - row_t).max())
        col_abs = float(np.abs(x.sum(axis=0) - col_t).max())
        row_rel = float(np.max(np.abs(x.sum(axis=1) - row_t) / np.maximum(np.abs(row_t), 1.0)))
        col_rel = float(np.max(np.abs(x.sum(axis=0) - col_t) / np.maximum(np.abs(col_t), 1.0)))
        if max(row_rel, col_rel) <= tol_rel and max(row_abs, col_abs) <= tol_abs:
            break
    return x, {
        "iterations": it,
        "max_abs_row_residual": row_abs,
        "max_abs_col_residual": col_abs,
        "max_rel_row_residual": row_rel,
        "max_rel_col_residual": col_rel,
    }


def reconcile_matrix(x0, row_t, col_t, min_cell=MIN_CELL):
    """单个 ym 的 31×5 矩阵配平。

    返回 (配平矩阵, 信息 dict)。优先经典 RAS；若出现 <min_cell 的格，
    改用平移下界 IPF 并保证所有格 ≥min_cell。
    """
    x = np.asarray(x0, dtype=float)
    row_t = np.asarray(row_t, dtype=float)
    col_t = np.asarray(col_t, dtype=float)
    if x.ndim != 2 or x.shape != (len(row_t), len(col_t)):
        raise ValueError("矩阵形状与行/列目标不一致：%r vs (%d, %d)"
                         % (x.shape, len(row_t), len(col_t)))
    if (x < 0).any():
        raise ValueError("初值存在负值，拒绝配平")
    if (row_t < 0).any() or (col_t < 0).any():
        raise ValueError("行/列目标存在负值，拒绝配平")
    if ((x.sum(axis=1) <= 0) & (row_t > 0)).any():
        raise ValueError("存在行初值全为 0 但行目标为正，无法配平")
    if ((x.sum(axis=0) <= 0) & (col_t > 0)).any():
        raise ValueError("存在列初值全为 0 但列目标为正，无法配平")

    total_row, total_col = float(row_t.sum()), float(col_t.sum())
    scale = max(1.0, abs(total_row), abs(total_col))
    if abs(total_row - total_col) > 1e-6 * scale:
        raise ValueError("行目标与列目标总和不一致：%.6f vs %.6f"
                         % (total_row, total_col))

    balanced, info = _ipf(x, row_t, col_t)
    info["classic_min_cell"] = float(balanced.min()) if balanced.size else 0.0
    info["used_floor"] = False

    if balanced.size and float(balanced.min()) < min_cell - 1e-9:
        n_row, n_col = balanced.shape
        row_shift = row_t - n_col * min_cell
        col_shift = col_t - n_row * min_cell
        if (row_shift <= 0).any() or (col_shift <= 0).any():
            raise ValueError("下界 %.1f 辆不可行：平移后行/列目标出现非正值" % min_cell)
        # 低于下界的格给极小正数（而非 0），保留后续被列缩放抬升的能力
        y0 = np.where(x > min_cell, x - min_cell, 1e-9)
        y, info_floor = _ipf(y0, row_shift, col_shift)
        balanced = y + min_cell
        info_floor["classic_min_cell"] = info["classic_min_cell"]
        info_floor["used_floor"] = True
        info = info_floor

    info["min_cell"] = float(balanced.min()) if balanced.size else 0.0
    info["n_negative"] = int((balanced < 0).sum())
    info["n_below_min"] = int((balanced < min_cell - 1e-9).sum())
    info["row_sum_max_abs_diff"] = float(np.abs(balanced.sum(axis=1) - row_t).max())
    info["col_sum_max_abs_diff"] = float(np.abs(balanced.sum(axis=0) - col_t).max())
    info["row_target_sum"] = total_row
    info["col_target_sum"] = total_col
    info["row_col_target_gap"] = total_row - total_col
    return balanced, info


def reconcile_ras(df, row_targets, col_targets, classes=None, min_cell=MIN_CELL):
    """按 ym 逐月配平省 × 类矩阵。

    df: 长表，含 ym、province 与四类列（缺省 PTS）。
    row_targets: {(ym, province): 省总量}；
    col_targets: {(ym, class): 全国该类目标}。
    开关关闭时原样返回（逐格一致）。
    """
    classes = list(classes or PTS)
    if not enabled():
        return df.copy(), {
            "enabled": False, "env": ENV,
            "switch": "默认关闭；显式 1/true/on/yes 开启",
            "identity_max_abs": 0.0,
        }

    out = df.copy()
    info_rows = []
    for ym in sorted(out["ym"].unique()):
        mask = out["ym"] == ym
        provinces = list(out.loc[mask, "province"])
        matrix = out.loc[mask, classes].to_numpy(dtype=float)
        row_t = np.array([float(row_targets[(ym, p)]) for p in provinces], dtype=float)
        col_t = np.array([float(col_targets[(ym, c)]) for c in classes], dtype=float)
        balanced, info = reconcile_matrix(matrix, row_t, col_t, min_cell=min_cell)
        out.loc[mask, classes] = balanced
        if "total" in out.columns:
            out.loc[mask, "total"] = balanced.sum(axis=1)
        info["ym"] = ym
        info["provinces"] = len(provinces)
        info_rows.append(info)

    detail = pd.DataFrame(info_rows)
    summary = {
        "enabled": True,
        "env": ENV,
        "method": "RAS/IPF（行=省总量，列=全国四类；初值=现有分省分配）",
        "matrices": int(len(detail)),
        "iterations_min": int(detail["iterations"].min()),
        "iterations_median": float(detail["iterations"].median()),
        "iterations_max": int(detail["iterations"].max()),
        "max_abs_row_residual": float(detail["row_sum_max_abs_diff"].max()),
        "max_abs_col_residual": float(detail["col_sum_max_abs_diff"].max()),
        "max_rel_row_residual": float(detail["max_rel_row_residual"].max()),
        "max_rel_col_residual": float(detail["max_rel_col_residual"].max()),
        "min_cell": float(detail["min_cell"].min()),
        "n_negative": int(detail["n_negative"].sum()),
        "n_below_min": int(detail["n_below_min"].sum()),
        "used_floor_matrices": int(detail["used_floor"].sum()),
        "classic_min_cell": float(detail["classic_min_cell"].min()),
        "row_col_target_gap_max_abs": float(detail["row_col_target_gap"].abs().max()),
    }
    return out, summary
