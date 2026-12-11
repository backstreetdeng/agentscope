# -*- coding: utf-8 -*-
"""交付门禁（Harness 最小件）：把交付前必查项脚本化。

检查项：
  G1 数据截止一致        national/province 交付与回测的 data_cutoff 必须相同
  G2 指标齐全            全国 N0/B0、省级 P0/P1 的 h1/3/6/12 均有 WAPE/MAE/RMSE/Bias%
  G3 恒等式              省级 A 每视界加总 == 全国锚（容差 max(5, 0.05%)）
  G4 产物区分度          全国/省级交付哈希不同；N0 与 B0 的 h1 值不同
  G5 口径冻结可追溯      冻结文档存在且含 four_class_v2 / 2022-03 / 含增程；交付口径一致
  G6 受限省标记          31 省/视界齐全，受限省恰为 4 个（上海、宁夏、青海、西藏）
  G7 产物哈希唯一        全部交付/回测产物哈希互不相同

用法（forecast-engine 目录）：
  python -B harness/gates.py
  python -B harness/gates.py --tasks-dir <另有交付副本的目录> --json
退出码：0 全部阻断项通过；1 存在阻断失败；2 输入缺失。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

FE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TASKS = FE_ROOT / "share-files" / "tasks"
HORIZONS = ("1", "3", "6", "12")
RESTRICTED = {"上海", "宁夏", "青海", "西藏"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def paths_for(tasks_dir: Path) -> dict[str, Path]:
    n16 = tasks_dir / "CHRONOS-016" / "outputs"
    n17 = tasks_dir / "CHRONOS-017" / "outputs"
    return {
        "national_delivery_json": n16 / "delivery_national_multihorizon_20261211.json",
        "national_delivery_csv": n16 / "delivery_national_multihorizon_20261211.csv",
        "national_backtest": n16 / "backtest_national_N0_B0_20261211.json",
        "province_delivery_json": n17 / "delivery_province_multihorizon_20261211.json",
        "province_delivery_csv": n17 / "delivery_province_multihorizon_20261211.csv",
        "province_backtest": n17 / "backtest_province_P0_P1_20261211.json",
        "coordination": n16 / "coordination_national_province_20261211.json",
        "freeze": n16 / "freeze_spec_20261211.md",
    }


def check_cutoff(ctx: dict) -> dict:
    values = {
        "national_delivery": ctx["national_delivery"].get("data_cutoff"),
        "province_delivery": ctx["province_delivery"].get("data_cutoff"),
        "national_backtest": (ctx["national_backtest"].get("data") or {}).get("data_cutoff"),
        "province_backtest": (ctx["province_backtest"].get("data") or {}).get("data_cutoff"),
    }
    if not all(values.values()):
        return {"id": "G1", "name": "数据截止一致", "ok": False,
                "detail": "存在空 data_cutoff：%s" % values}
    unique = set(values.values())
    return {"id": "G1", "name": "数据截止一致", "ok": len(unique) == 1,
            "detail": "data_cutoff=%s" % values}


def check_metrics(ctx: dict) -> dict:
    missing = []
    national = ((ctx["national_backtest"].get("metrics") or {}).get("by_series_horizon") or {}).get("total") or {}
    for model in ("N0", "B0"):
        for horizon in HORIZONS:
            block = (national.get(model) or {}).get(horizon) or {}
            for key in ("wape_pct", "mae", "rmse", "bias_pct"):
                if block.get(key) is None:
                    missing.append("national.%s.h%s.%s" % (model, horizon, key))
    pooled = (ctx["province_backtest"].get("metrics") or {}).get("pooled_by_horizon") or {}
    for model in ("P0", "P1"):
        for horizon in HORIZONS:
            block = (pooled.get(model) or {}).get(horizon) or {}
            for key in ("wape_pct", "mae", "rmse", "bias_pct"):
                if block.get(key) is None:
                    missing.append("province.%s.h%s.%s" % (model, horizon, key))
    return {"id": "G2", "name": "指标齐全", "ok": not missing,
            "detail": "缺少 %d 项" % len(missing) if missing else "全国 2 模型 + 省级 2 模型 × 4 视界齐全",
            "missing": missing[:10]}


def check_identity(ctx: dict) -> dict:
    rows = [r for r in ctx["province_rows"] if r.get("entity") != "全国"]
    sums = {h: 0.0 for h in HORIZONS}
    for row in rows:
        horizon = str(row.get("horizon"))
        if horizon in sums:
            sums[horizon] += float(row.get("allocation_A_value") or 0)
    anchors = ctx["national_delivery"].get("anchors_used_for_province") or {}
    failures = []
    for horizon in HORIZONS:
        anchor = anchors.get(horizon)
        if not anchor:
            failures.append("h%s 无全国锚" % horizon)
            continue
        tolerance = max(5.0, abs(float(anchor)) * 0.0005)
        if abs(sums[horizon] - float(anchor)) > tolerance:
            failures.append("h%s 省加总 %.1f vs 锚 %.1f（差 %.1f > %.1f）"
                            % (horizon, sums[horizon], float(anchor),
                               sums[horizon] - float(anchor), tolerance))
    return {"id": "G3", "name": "恒等式（A 加总=全国锚）", "ok": not failures,
            "detail": "; ".join(failures) if failures else
            "h1/3/6/12 加总与锚一致：" + ", ".join("%.0f" % sums[h] for h in HORIZONS)}


def check_distinct(ctx: dict) -> dict:
    nat_hash = sha256(ctx["paths"]["national_delivery_csv"])
    prov_hash = sha256(ctx["paths"]["province_delivery_csv"])
    values = {r.get("model"): float(r.get("forecast_value"))
              for r in ctx["national_rows"] if str(r.get("horizon")) == "1"}
    same_value = values.get("N0") == values.get("B0")
    problems = []
    if nat_hash == prov_hash:
        problems.append("全国与省级交付 CSV 哈希相同")
    if same_value:
        problems.append("N0 与 B0 的 h1 值相同（疑似产物未更新/复制）")
    return {"id": "G4", "name": "产物区分度", "ok": not problems,
            "detail": "; ".join(problems) if problems else
            "全国哈希 %s…、省级 %s…；N0=%s、B0=%s"
            % (nat_hash[:8], prov_hash[:8], values.get("N0"), values.get("B0"))}


def check_freeze(ctx: dict) -> dict:
    text = ctx["paths"]["freeze"].read_text(encoding="utf-8")
    tokens = {"four_class_v2": "four_class_v2" in text,
              "2022-03": "2022-03" in text,
              "含增程": "含增程" in text}
    nat_sha = str(ctx["national_delivery"].get("data_sha256") or "")
    prov_sha = str(ctx["province_delivery"].get("data_sha256") or "")
    hash_ok = (nat_sha.startswith("8b36d696") and prov_sha.startswith("622ce80f")
               and "8b36d696" in text and "622ce80f" in text)
    ok = all(tokens.values()) and hash_ok
    return {"id": "G5", "name": "口径冻结可追溯", "ok": ok,
            "detail": "冻结文档 %s；数据 sha 前缀一致=%s（national=%s…, province=%s…）"
                      % (tokens, hash_ok, nat_sha[:8] or "空", prov_sha[:8] or "空")}


def check_restricted(ctx: dict) -> dict:
    rows = ctx["province_rows"]
    per_horizon = {h: 0 for h in HORIZONS}
    tiers = {}
    for row in rows:
        horizon = str(row.get("horizon"))
        entity = row.get("entity")
        if horizon in per_horizon:
            per_horizon[horizon] += 1
        tiers.setdefault(entity, set()).add(row.get("tier"))
    restricted = {name for name, values in tiers.items() if "受限" in values}
    problems = []
    if any(count != 31 for count in per_horizon.values()):
        problems.append("每视界省数=%s" % per_horizon)
    if restricted != RESTRICTED:
        problems.append("受限省=%s，期望=%s" % (sorted(restricted), sorted(RESTRICTED)))
    return {"id": "G6", "name": "受限省标记", "ok": not problems,
            "detail": "; ".join(problems) if problems else "31 省 × 4 视界齐全；受限 4 省正确"}


def check_unique_hashes(ctx: dict) -> dict:
    artifacts = {
        "national_delivery_csv": ctx["paths"]["national_delivery_csv"],
        "national_delivery_json": ctx["paths"]["national_delivery_json"],
        "province_delivery_csv": ctx["paths"]["province_delivery_csv"],
        "province_delivery_json": ctx["paths"]["province_delivery_json"],
        "national_backtest_json": ctx["paths"]["national_backtest"],
        "province_backtest_json": ctx["paths"]["province_backtest"],
        "coordination_json": ctx["paths"]["coordination"],
        "freeze_spec": ctx["paths"]["freeze"],
    }
    seen = {}
    duplicated = []
    for name, path in artifacts.items():
        digest = sha256(path)
        if digest in seen:
            duplicated.append("%s == %s" % (name, seen[digest]))
        seen[digest] = name
    return {"id": "G7", "name": "产物哈希唯一", "ok": not duplicated,
            "detail": "; ".join(duplicated) if duplicated else "%d 个产物哈希互不相同" % len(seen)}


CHECKS = (check_cutoff, check_metrics, check_identity, check_distinct,
          check_freeze, check_restricted, check_unique_hashes)


def main() -> int:
    parser = argparse.ArgumentParser(description="CHRONOS-016/017 交付门禁")
    parser.add_argument("--tasks-dir", default=str(DEFAULT_TASKS))
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    tasks_dir = Path(args.tasks_dir).resolve()
    paths = paths_for(tasks_dir)
    missing = [str(p) for p in paths.values() if not p.is_file()]
    if missing:
        print("缺少输入：\n  " + "\n  ".join(missing), file=sys.stderr)
        return 2
    ctx = {
        "paths": paths,
        "national_delivery": load(paths["national_delivery_json"]),
        "province_delivery": load(paths["province_delivery_json"]),
        "national_backtest": load(paths["national_backtest"]),
        "province_backtest": load(paths["province_backtest"]),
        "national_rows": read_csv(paths["national_delivery_csv"]),
        "province_rows": read_csv(paths["province_delivery_csv"]),
    }
    results = []
    for check in CHECKS:
        try:
            results.append(check(ctx))
        except Exception as exc:  # noqa: BLE001 - 单个检查异常记为失败，不吞掉
            results.append({"id": check.__name__, "name": check.__name__.replace("check_", ""),
                            "ok": False, "detail": "%s: %s" % (type(exc).__name__, exc)})
    failures = [r for r in results if not r["ok"]]
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "tasks_dir": str(tasks_dir),
        "passed": not failures,
        "failed": [r["id"] for r in failures],
        "checks": results,
    }
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for result in results:
            print("[%s] %-4s %-22s %s" % ("PASS" if result["ok"] else "FAIL",
                                         result["id"], result["name"], result["detail"]))
        print("GATE %s" % ("PASS" if not failures else "FAIL"))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
