# -*- coding: utf-8 -*-
"""增换购月度零售销量数据：压缩粒度评估（只读）。

用法：
    python replacement_flow_compress.py                     # 默认读 REPLACEMENT_CSV / 五年全量 D 档
    python replacement_flow_compress.py --csv X.csv --month 2026-10

输出：各聚合层级的行数（月/年/5年）、估算体积、守恒校验、推荐层的样例行。
不修改源文件，不入库，不写生产。
"""
from __future__ import annotations

import argparse
import os
import tempfile
import warnings
from pathlib import Path

import pandas as pd

warnings.filterwarnings("ignore")

DEFAULT = os.environ.get("REPLACEMENT_CSV") or (
    r"C:\Users\legio\WorkBuddy\2026-11-19-11-07-28\catarc-sales"
    r"\增换购_5年全量_2022-01至2026-10.csv")

LEVELS = {
    "A 原始（含精确车龄）": [
        "增换购年月", "前车交易时车龄月", "前车使用省份", "前车新能源类型",
        "后车使用性质", "后车使用省份", "后车新能源类型", "后车新车二手车"],
    "B 车龄分箱（12月一档,+120）": [
        "增换购年月", "age_bin", "前车使用省份", "前车新能源类型",
        "后车使用性质", "后车使用省份", "后车新能源类型", "后车新车二手车"],
    "C 去车龄（保留全部其余维度）": [
        "增换购年月", "前车使用省份", "前车新能源类型", "后车使用性质",
        "后车使用省份", "后车新能源类型", "后车新车二手车"],
    "D 流向+新旧（去车龄/后车性质）": [
        "增换购年月", "前车使用省份", "前车新能源类型",
        "后车使用省份", "后车新能源类型", "后车新车二手车"],
    "E 纯流向矩阵（省×前动力×后动力）": [
        "增换购年月", "前车使用省份", "前车新能源类型",
        "后车使用省份", "后车新能源类型"],
    "F 省内流向（合并后车省）": [
        "增换购年月", "前车使用省份", "前车新能源类型", "后车新能源类型"],
    "G 全国流向（去省份）": [
        "增换购年月", "前车新能源类型", "后车新能源类型"],
    "H 月度总量": ["增换购年月"],
}


def load(path: str) -> pd.DataFrame:
    d = pd.read_csv(path, encoding="utf-8-sig")
    # 去掉末尾“合计”汇总行（增换购年月 == 合计）
    d = d[~d.astype(str).eq("合计").any(axis=1)].copy()
    if "前车交易时车龄月" in d.columns:
        d["age_bin"] = pd.cut(
            d["前车交易时车龄月"], [0, 12, 24, 36, 48, 60, 72, 96, 120, 999],
            labels=["1-12", "13-24", "25-36", "37-48", "49-60", "61-72",
                    "73-96", "97-120", "120+"], include_lowest=True)
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=DEFAULT)
    ap.add_argument("--month", default="", help="只统计某月，如 2026-10")
    args = ap.parse_args()
    path = args.csv
    d = load(path)
    if args.month:
        d = d[d["增换购年月"].astype(str) == args.month].copy()
    n_months = max(int(d["增换购年月"].nunique()), 1)
    total = int(d["数量"].sum())
    print("源文件: %s" % path)
    print("源大小: %.1f MB | 清洗后行数: %d | 数量合计: %d | 覆盖月份: %d"
          % (os.path.getsize(path) / 1e6, len(d), total, n_months))
    print()
    print("%-32s %10s %10s %11s %9s %s"
          % ("层级", "行/月", "行/年", "行/5年", "CSV(MB/月)", "数量守恒"))

    tmp = Path(tempfile.gettempdir())
    for name, keys in LEVELS.items():
        miss = [k for k in keys if k not in d.columns]
        if miss:
            print("%-32s 跳过（源文件缺列：%s）" % (name, ",".join(miss)))
            continue
        g = d.groupby(keys, observed=True, dropna=False)["数量"].sum().reset_index()
        f = tmp / ("_compress_%s.csv" % abs(hash(name)))
        g.to_csv(f, index=False, encoding="utf-8-sig")
        size_mb = os.path.getsize(f) / 1e6
        f.unlink(missing_ok=True)
        ok = "OK" if int(g["数量"].sum()) == total else "FAIL"
        print("%-32s %10.0f %10.0f %11.0f %9.2f %s"
              % (name, len(g) / n_months, len(g) / n_months * 12,
                 len(g) / n_months * 60, size_mb / n_months, ok))

    # 同省口径（前省 == 后省），覆盖 89.3% 的量
    same = d[d["前车使用省份"] == d["后车使用省份"]]
    print()
    print("同省口径（前省==后省）：行占比 %.1f%%，量占比 %.1f%%"
          % (100 * len(same) / len(d),
             100 * same["数量"].sum() / d["数量"].sum()))
    for name, keys in {
        "同省 流向+新旧": ["增换购年月", "前车使用省份", "前车新能源类型",
                          "后车新能源类型", "后车新车二手车"],
        "同省 纯流向": ["增换购年月", "前车使用省份", "前车新能源类型",
                       "后车新能源类型"],
    }.items():
        g = same.groupby(keys, observed=True)["数量"].sum().reset_index()
        print("  %-14s 行/月=%-5d 行/5年=%-6d" % (name, len(g), len(g) * 60))

    # 样例：推荐层 D 与 F
    print("\n[D] 推荐层样例（前 12 行）")
    gd = (d.groupby(LEVELS["D 流向+新旧（去车龄/后车性质）"], observed=True)["数量"]
          .sum().reset_index().sort_values("数量", ascending=False))
    print(gd.head(12).to_string(index=False))

    print("\n[F] 省内流向样例（前 12 行）")
    gf = (d.groupby(LEVELS["F 省内流向（合并后车省）"], observed=True)["数量"]
          .sum().reset_index().sort_values("数量", ascending=False))
    print(gf.head(12).to_string(index=False))


if __name__ == "__main__":
    main()
