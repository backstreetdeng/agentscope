# -*- coding: utf-8 -*-
"""生成模拟占位数据：retail_monthly.csv

结构按真实市场特征构造（趋势/季节/春节/政策冲击），数值为模拟，
替换乘联会真实数据时保持相同列结构即可。
列：ym,total,bev,phev,hev,ice （单位：辆）

安全约定（防污染）：
- 默认只写 temp/sample_simulated/，绝不碰生产路径 data/retail_monthly.csv。
- 目标目录是生产 data/ 时，必须显式 --force-overwrite，否则拒绝执行。
- 目标文件 meta 带生产标记（source=PROVINCE_WORKBOOK_V1 等）时，默认拒绝。
- 允许覆盖时，先把原 CSV 与 meta 备份到 temp/backup/ 并打印警告。
"""
import argparse
import json
import os
import shutil
import sys
from datetime import datetime

import numpy as np
import pandas as pd

RNG = np.random.default_rng(42)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
DEFAULT_OUT_DIR = os.path.join(BASE_DIR, "temp", "sample_simulated")
BACKUP_DIR = os.path.join(BASE_DIR, "temp", "backup")
CSV_NAME = "retail_monthly.csv"
META_NAME = "retail_monthly.meta.json"
# 带这些 source 标记的 meta 视为生产数据，默认不允许被模拟数据覆盖
PROD_MARKERS = {"PROVINCE_WORKBOOK_V1"}

# 年度锚点：月均零售总量(辆)、NEV渗透率、NEV中BEV占比、HEV占总比
ANCHORS = {
    2021: (1_670_000, 0.150, 0.82, 0.025),
    2022: (1_710_000, 0.280, 0.77, 0.030),
    2023: (1_810_000, 0.360, 0.69, 0.035),
    2024: (1_910_000, 0.480, 0.64, 0.040),
    2025: (1_920_000, 0.535, 0.61, 0.040),
    2026: (1_770_000, 0.580, 0.59, 0.038),
    2027: (1_730_000, 0.615, 0.58, 0.036),
}

# 月度季节系数（零售口径，近似）
SEASON = {1: 0.80, 2: 0.74, 3: 1.09, 4: 1.02, 5: 1.00, 6: 0.97,
          7: 0.92, 8: 0.95, 9: 1.05, 10: 1.03, 11: 1.08, 12: 1.22}

# 春节所在月（额外-6%）与次月（+3%回补）
CNY = {2021: 2, 2022: 2, 2023: 1, 2024: 2, 2025: 1, 2026: 2}


def year_interp(year, month):
    """年度锚点线性插值到月。"""
    y0, y1 = ANCHORS[year], ANCHORS[year + 1]
    t = (month - 1) / 12.0
    return tuple(a + (b - a) * t for a, b in zip(y0, y1))


def _read_meta(path):
    try:
        with open(path, encoding="utf-8-sig") as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return {}


def _backup(target_csv, target_meta):
    """覆盖前把原 CSV 与 meta 备份到 temp/backup/，返回备份路径列表。"""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    saved = []
    for src, suffix in ((target_csv, ".csv"), (target_meta, ".meta.json")):
        if os.path.isfile(src):
            dst = os.path.join(BACKUP_DIR, "retail_monthly.%s%s" % (stamp, suffix))
            shutil.copy2(src, dst)
            saved.append(dst)
    return saved


def build_frame():
    rows = []
    for year in range(2021, 2027):
        months = range(1, 13) if year < 2026 else range(1, 10)  # 2026截至9月
        for m in months:
            avg_total, nev_pen, bev_share, hev_share = year_interp(year, m)
            total = avg_total * SEASON[m]

            if CNY.get(year) == m:
                total *= 0.94
            elif CNY.get(year, 0) == m - 1:
                total *= 1.03

            # NEV渗透率月度爬升 + 政策事件
            nev_pen += 0.003 * (m - 6.5) / 6.0
            if (year, m) in [(2022, 12), (2025, 12)]:
                nev_pen += 0.06   # 免税末班车冲量
            if (year, m) in [(2023, 1), (2026, 1)]:
                nev_pen -= 0.04   # 退坡后首月坑
            if (year, m) == (2026, 2):
                nev_pen -= 0.02

            nev_pen = float(np.clip(nev_pen, 0.08, 0.72))
            nev = total * nev_pen
            bev = nev * bev_share
            phev = nev - bev
            hev = total * hev_share

            noise = 1 + RNG.normal(0, 0.03)
            bev, phev = bev * noise, phev * noise
            hev *= 1 + RNG.normal(0, 0.03)
            ice = total * noise - bev - phev - hev

            rows.append({
                "ym": f"{year}-{m:02d}",
                "total": int(round(total * noise)),
                "bev": int(round(bev)),
                "phev": int(round(phev)),
                "hev": int(round(hev)),
                "ice": int(round(ice)),
            })

    df = pd.DataFrame(rows)
    df["ice"] = df["total"] - df[["bev", "phev", "hev"]].sum(axis=1)
    return df


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成模拟零售占位数据（默认写入 temp/，不碰生产）")
    parser.add_argument("--out", default=DEFAULT_OUT_DIR,
                        help="输出目录，默认 temp/sample_simulated")
    parser.add_argument("--force-overwrite", action="store_true",
                        help="允许覆盖生产路径或带生产标记的目标（覆盖前自动备份到 temp/backup/）")
    args = parser.parse_args(argv)

    out_dir = os.path.abspath(args.out)
    target_csv = os.path.join(out_dir, CSV_NAME)
    target_meta = os.path.join(out_dir, META_NAME)

    # 自检1：目标目录就是生产 data/ -> 默认拒绝
    if os.path.normcase(out_dir) == os.path.normcase(DATA_DIR):
        if not args.force_overwrite:
            print("[拒绝] 目标目录是生产数据目录 data/：%s" % out_dir)
            print("       模拟数据不得覆盖生产序列。默认输出请用 --out %s" % DEFAULT_OUT_DIR)
            print("       确有需要请显式加 --force-overwrite（会自动备份原文件）。")
            return 2

    # 自检2：目标文件带生产标记 -> 默认拒绝
    existing = _read_meta(target_meta)
    marker = existing.get("source")
    if marker in PROD_MARKERS and not args.force_overwrite:
        print("[拒绝] %s 带生产标记 source=%s，拒绝用模拟数据覆盖。" % (target_meta, marker))
        print("       确认要覆盖请显式加 --force-overwrite（会自动备份）。")
        return 2

    if args.force_overwrite and (os.path.isfile(target_csv) or os.path.isfile(target_meta)):
        backups = _backup(target_csv, target_meta)
        print("[警告] --force-overwrite 已启用，正在覆盖 %s" % out_dir)
        for b in backups:
            print("[警告] 原文件已备份: %s" % b)
    elif os.path.isfile(target_csv):
        backups = _backup(target_csv, target_meta)
        for b in backups:
            print("[提示] 旧文件已备份: %s" % b)

    os.makedirs(out_dir, exist_ok=True)
    df = build_frame()
    df.to_csv(target_csv, index=False, encoding="utf-8")
    meta = {
        "source": "SAMPLE_PLACEHOLDER",
        "simulated": True,
        "source_url": None,
        "built_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "rows": len(df),
        "first_month": df.ym.iloc[0],
        "last_month": df.ym.iloc[-1],
    }
    with open(target_meta, "w", encoding="utf-8") as stream:
        json.dump(meta, stream, ensure_ascii=False, indent=2)

    print("[模拟数据] 以下为模拟占位，非真实市场数据")
    print("OK: %d rows -> %s" % (len(df), target_csv))
    print("范围: %s ~ %s" % (df.ym.iloc[0], df.ym.iloc[-1]))
    d25 = df.loc[df.ym == "2025-12"].iloc[0]
    d26 = df.loc[df.ym == "2026-09"].iloc[0]
    print("2025-12 NEV渗透率: %.1f%%" % (100 * (d25.bev + d25.phev) / d25.total))
    print("2026-09 NEV渗透率: %.1f%%" % (100 * (d26.bev + d26.phev) / d26.total))
    return 0


if __name__ == "__main__":
    sys.exit(main())
