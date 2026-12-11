# -*- coding: utf-8 -*-
"""Item2：可重复的月度影子比对（只读，不接定时任务）。

用途：对任意预测月，把生产链路（forecast_base.csv / province_forecast_base.csv）
与实验推荐交付（delivery_national_multihorizon / delivery_province_multihorizon）
做同月比对，落盘固定格式记录并维护索引。

记录格式（schema v1）：
  outputs/shadow/shadow_<YYYY-MM>.json
    schema_version, run_id, month, generated_at, production{...}, recommended{...},
    diff{...}, top_province_abs_diff_a_vs_prod[], sources{path,sha256,mtime}, note
  outputs/shadow/shadow_<YYYY-MM>.md      人读摘要
  outputs/shadow/shadow_index.csv         每次运行追加/替换一行，便于跨月追踪

用法（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6b_shadow_cycle.py
  python -B .../stage6b_shadow_cycle.py --month 2027-01
退出码：0 成功；2 输入缺失/月不存在；1 其他错误。
"""
import argparse
import csv
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve()
FE = SCRIPT.parents[3]
TASKS = FE / "share-files" / "tasks"
OUT16 = TASKS / "CHRONOS-016" / "outputs"
OUT17 = TASKS / "CHRONOS-017" / "outputs"
SHADOW_DIR = OUT16 / "shadow"
LATEST_NAT = "delivery_national_multihorizon_20261211.csv"
LATEST_PROV = "delivery_province_multihorizon_20261211.csv"


def read_csv(path):
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pct(a, b):
    return round((a - b) / b * 100, 2) if b else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--month", default="2026-12")
    parser.add_argument("--national-delivery", default=str(OUT16 / LATEST_NAT))
    parser.add_argument("--province-delivery", default=str(OUT17 / LATEST_PROV))
    parser.add_argument("--horizon", default="1", choices=["1", "3", "6", "12"])
    args = parser.parse_args()

    prod_nat_path = FE / "outputs" / "forecast_base.csv"
    prod_prov_path = FE / "outputs" / "province_forecast_base.csv"
    nat_path = Path(args.national_delivery)
    prov_path = Path(args.province_delivery)
    for path in (prod_nat_path, prod_prov_path, nat_path, prov_path):
        if not path.is_file():
            print("MISSING INPUT:", path)
            return 2

    prod_nat = read_csv(prod_nat_path)
    prod_row = next((r for r in prod_nat if r[""] == args.month), None)
    if prod_row is None:
        print("MONTH NOT IN PRODUCTION:", args.month)
        return 2
    prod_nat_total = float(prod_row["total_p50"])
    prod_prov = read_csv(prod_prov_path)
    prod_map = {r["province"]: float(r["total"]) for r in prod_prov if r["ym"] == args.month}
    if not prod_map:
        print("MONTH NOT IN PROVINCE PRODUCTION:", args.month)
        return 2
    prod_sum = sum(prod_map.values())

    nat_rows = [r for r in read_csv(nat_path)
                if r["forecast_month"] == args.month and r["horizon"] == args.horizon]
    nat = {r["model"]: float(r["forecast_value"]) for r in nat_rows}
    prov_rows = [r for r in read_csv(prov_path)
                 if r["forecast_month"] == args.month and r["horizon"] == args.horizon]
    a_map = {r["entity"]: float(r["allocation_A_value"]) for r in prov_rows}
    p1_sum = sum(float(r["independent_P1_value"]) for r in prov_rows)
    a_sum = sum(a_map.values())
    if not nat or not prov_rows:
        print("DELIVERY MISSING MONTH/HORIZON:", args.month, args.horizon)
        return 2

    diff = {p: a_map.get(p, 0.0) - prod_map.get(p, 0.0) for p in set(a_map) | set(prod_map)}
    top = sorted(diff.items(), key=lambda kv: abs(kv[1]), reverse=True)[:5]

    generated = datetime.now().astimezone()
    payload = {
        "schema_version": 1,
        "run_id": "shadow-%s-h%s" % (args.month, args.horizon),
        "month": args.month,
        "horizon": int(args.horizon),
        "generated_at": generated.isoformat(timespec="seconds"),
        "production": {
            "national_m2_p50": prod_nat_total,
            "province_sum": round(prod_sum, 1),
        },
        "recommended": {
            "national_b0": nat.get("B0"),
            "national_n0": nat.get("N0"),
            "province_a_sum": round(a_sum, 1),
            "province_p1_sum": round(p1_sum, 1),
        },
        "diff": {
            "national_b0_vs_prod": round(nat["B0"] - prod_nat_total, 1) if "B0" in nat else None,
            "national_b0_vs_prod_pct": pct(nat.get("B0"), prod_nat_total),
            "province_a_vs_prod": round(a_sum - prod_sum, 1),
            "province_a_vs_prod_pct": pct(a_sum, prod_sum),
            "province_p1_vs_prod": round(p1_sum - prod_sum, 1),
            "province_p1_vs_prod_pct": pct(p1_sum, prod_sum),
            "province_a_vs_p1": round(a_sum - p1_sum, 1),
        },
        "top_province_abs_diff_a_vs_prod": [
            {"province": p, "a": round(a_map.get(p, 0.0), 1),
             "prod": round(prod_map.get(p, 0.0), 1), "diff": round(d, 1)}
            for p, d in top],
        "sources": [
            {"path": str(prod_nat_path.relative_to(FE)), "sha256": sha256(prod_nat_path)[:16],
             "mtime": datetime.fromtimestamp(prod_nat_path.stat().st_mtime).isoformat(timespec="seconds")},
            {"path": str(prod_prov_path.relative_to(FE)), "sha256": sha256(prod_prov_path)[:16],
             "mtime": datetime.fromtimestamp(prod_prov_path.stat().st_mtime).isoformat(timespec="seconds")},
            {"path": str(nat_path.relative_to(FE)), "sha256": sha256(nat_path)[:16]},
            {"path": str(prov_path.relative_to(FE)), "sha256": sha256(prov_path)[:16]},
        ],
        "note": "只读影子比对；不使用未来信息，不替换生产，不改页面默认展示；"
                "差值为模型差异，不是精度结论。",
    }

    SHADOW_DIR.mkdir(parents=True, exist_ok=True)
    stem = SHADOW_DIR / ("shadow_%s" % args.month)
    (stem.with_suffix(".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# 影子比对 %s（h%s，只读）" % (args.month, args.horizon), "",
        "- run_id `%s`；生成 %s；schema v1。" % (payload["run_id"], payload["generated_at"]),
        "- 生产：全国 M2 P50 **%.0f**；省级合计 **%.1f**。" % (prod_nat_total, prod_sum),
        "- 推荐：全国 B0 **%s**（差 %+.1f，%s%%）；省级 A 合计 **%.1f**（差 %+.1f，%s%%）。" % (
            nat.get("B0"), payload["diff"]["national_b0_vs_prod"],
            payload["diff"]["national_b0_vs_prod_pct"], a_sum,
            payload["diff"]["province_a_vs_prod"], payload["diff"]["province_a_vs_prod_pct"]),
        "- 对照：省级 P1 合计 **%.1f**（差 %+.1f，%s%%）。" % (
            p1_sum, payload["diff"]["province_p1_vs_prod"],
            payload["diff"]["province_p1_vs_prod_pct"]), "",
        "| 省 | A | 生产 | 差 |", "|---|---:|---:|---:|",
    ]
    for item in payload["top_province_abs_diff_a_vs_prod"]:
        md.append("| %s | %.1f | %.1f | %+.1f |" % (
            item["province"], item["a"], item["prod"], item["diff"]))
    md += ["", "- 解释：差值为模型差异（B0 vs 生产 M2；A 锚 vs 生产锚），不是精度结论；",
           "  影子比对只用于方向与量级观察，不据此改生产。"]
    (stem.with_suffix(".md")).write_text("\n".join(md), encoding="utf-8")

    index_path = SHADOW_DIR / "shadow_index.csv"
    header = ["month", "horizon", "generated_at", "national_prod", "national_b0",
              "national_b0_vs_prod_pct", "province_prod_sum", "province_a_sum",
              "province_a_vs_prod_pct", "province_p1_sum", "province_p1_vs_prod_pct",
              "national_delivery", "province_delivery", "delivery_sha256"]
    rows = []
    if index_path.is_file():
        rows = read_csv(index_path)
    key = (args.month, args.horizon)
    rows = [r for r in rows if (r["month"], r["horizon"]) != key]
    rows.append({
        "month": args.month, "horizon": args.horizon,
        "generated_at": payload["generated_at"],
        "national_prod": round(prod_nat_total, 1), "national_b0": nat.get("B0"),
        "national_b0_vs_prod_pct": payload["diff"]["national_b0_vs_prod_pct"],
        "province_prod_sum": round(prod_sum, 1), "province_a_sum": round(a_sum, 1),
        "province_a_vs_prod_pct": payload["diff"]["province_a_vs_prod_pct"],
        "province_p1_sum": round(p1_sum, 1),
        "province_p1_vs_prod_pct": payload["diff"]["province_p1_vs_prod_pct"],
        "national_delivery": nat_path.name, "province_delivery": prov_path.name,
        "delivery_sha256": sha256(nat_path)[:16] + "/" + sha256(prov_path)[:16],
    })
    rows.sort(key=lambda r: (r["month"], int(r["horizon"])))
    with index_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)

    print(json.dumps(payload["diff"], ensure_ascii=False))
    print("saved:", stem.with_suffix(".json"))
    print("index:", index_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
