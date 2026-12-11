# -*- coding: utf-8 -*-
"""生成机器可读运行清单（Harness 最小件）。

用法（forecast-engine 目录）：
  python -B harness/run_manifest.py --task CHRONOS-016
  python -B harness/run_manifest.py --task CHRONOS-017 --out <path>
  python -B harness/run_manifest.py --task CHRONOS-016 --print

只读现有交付/回测 JSON 与产物哈希，不重算预测、不写业务数据。
默认输出：share-files/tasks/<task>/outputs/run_manifest_<run_id>.json
退出码：0 成功；2 输入缺失或解析失败。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

FE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = FE_ROOT.parent
DEFAULT_TASKS = FE_ROOT / "share-files" / "tasks"

TASK_FILES = {
    "CHRONOS-016": {
        "delivery": "outputs/delivery_national_multihorizon_20261211.json",
        "delivery_csv": "outputs/delivery_national_multihorizon_20261211.csv",
        "backtest": "outputs/backtest_national_N0_B0_20261211.json",
        "backtest_extra": [
            "outputs/backtest_national_B0_N1_N2_20261211.json",
            "outputs/backtest_national_C1_20261211.json",
        ],
        "coordination": "outputs/coordination_national_province_20261211.json",
        "freeze": "outputs/freeze_spec_20261211.md",
    },
    "CHRONOS-017": {
        "delivery": "outputs/delivery_province_multihorizon_20261211.json",
        "delivery_csv": "outputs/delivery_province_multihorizon_20261211.csv",
        "backtest": "outputs/backtest_province_P0_P1_20261211.json",
        "backtest_extra": ["outputs/backtest_province_chronos2_20261211.json"],
        "coordination": "../CHRONOS-016/outputs/coordination_national_province_20261211.json",
        "freeze": "../CHRONOS-016/outputs/freeze_spec_20261211.md",
    },
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def canonical_sha256(payload: object) -> str:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def git_head() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(PROJECT_ROOT),
            capture_output=True, text=True, timeout=10, check=False,
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def env_versions() -> dict:
    info = {"python": sys.version.split()[0]}
    for name in ("lightgbm", "torch", "transformers"):
        try:
            module = __import__(name)
            info[name] = getattr(module, "__version__", "unknown")
        except Exception:  # noqa: BLE001 - 版本信息缺失不阻断 manifest
            info[name] = None
    return info


def metric_summary(task: str, backtest: dict) -> dict:
    metrics = backtest.get("metrics") or {}
    if task == "CHRONOS-016":
        total = (metrics.get("by_series_horizon") or {}).get("total") or {}
        return {
            model: {h: {k: block.get(k) for k in ("wape_pct", "mae", "rmse", "bias_pct")}
                    for h, block in (series or {}).items()}
            for model, series in total.items()
        }
    pooled = metrics.get("pooled_by_horizon") or {}
    return {
        model: {h: {k: block.get(k) for k in ("wape_pct", "mae", "rmse", "bias_pct")}
                for h, block in (series or {}).items()}
        for model, series in pooled.items()
    }


def build(task: str, tasks_dir: Path, run_id_override: str | None) -> dict:
    spec = TASK_FILES.get(task)
    if not spec:
        raise SystemExit("未知 task：%s（可选 CHRONOS-016 / CHRONOS-017）" % task)
    task_dir = tasks_dir / task
    paths = {key: (task_dir / rel).resolve() for key, rel in spec.items() if key != "backtest_extra"}
    extra = [(task_dir / rel).resolve() for rel in spec["backtest_extra"]]
    missing = [str(p) for p in list(paths.values()) + extra if not p.is_file()]
    if missing:
        raise SystemExit("缺少输入：\n  " + "\n  ".join(missing))

    delivery = load(paths["delivery"])
    backtest = load(paths["backtest"])
    coordination = load(paths["coordination"])
    extras = {p.stem: load(p) for p in extra}
    protocol = backtest.get("protocol") or {}
    data = backtest.get("data") or {}
    models = dict(backtest.get("models") or {})
    for payload in extras.values():
        models.update(payload.get("models") or {})

    features = sorted({f for model in models.values() if isinstance(model, dict)
                       for f in (model.get("features") or [])})
    run_id = run_id_override or delivery.get("run_id") or backtest.get("run_id")
    config = {
        "caliber": "four_class_v2",
        "data_cutoff": delivery.get("data_cutoff") or data.get("data_cutoff"),
        "horizons": protocol.get("horizons"),
        "origins": protocol.get("origins"),
        "origin_months": protocol.get("origin_months"),
        "target_rule": protocol.get("target_rule"),
        "models": sorted(models),
        "anchors": delivery.get("anchors_used_for_province"),
        "recommended_combination": delivery.get("recommended_combination"),
    }

    artifact_specs = [
        ("delivery_json", paths["delivery"]),
        ("delivery_csv", paths["delivery_csv"]),
        ("backtest_json", paths["backtest"]),
        ("coordination_json", paths["coordination"]),
        ("freeze_spec", paths["freeze"]),
    ] + [("backtest_extra_json", p) for p in extra]

    manifest = {
        "manifest_version": "1.0",
        "task": task,
        "run_id": run_id,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": delivery.get("git_commit") or backtest.get("git_commit"),
        "head_commit": git_head(),
        "data_cutoff": config["data_cutoff"],
        "caliber": config["caliber"],
        "models": [
            {
                "name": name,
                "version": (info.get("version") or info.get("name") or "unknown")
                if isinstance(info, dict) else "unknown",
                "features": sorted((info or {}).get("features") or []),
                "params_sha256": canonical_sha256((info or {}).get("params") or {}),
            }
            for name, info in sorted(models.items())
        ],
        "features": features,
        "config_sha256": canonical_sha256(config),
        "training": {
            "min_train_months": protocol.get("min_train_months"),
            "train_rows_at_cutoff": delivery.get("train_rows_at_cutoff"),
            "data_interval": [data.get("first_month"), data.get("last_month")],
            "data_file": data.get("file"),
            "data_sha256": data.get("sha256"),
        },
        "test": {
            "evaluation": protocol.get("evaluation"),
            "random_split": protocol.get("random_split"),
            "origins": protocol.get("origin_months"),
            "target_rule": protocol.get("target_rule"),
        },
        "backtest_window": {
            "origins": protocol.get("origins"),
            "from": (protocol.get("origin_months") or [None])[0],
            "to": (protocol.get("origin_months") or [None])[-1],
        },
        "metrics": metric_summary(task, backtest),
        "artifacts": [
            {
                "role": role,
                "path": path.relative_to(PROJECT_ROOT).as_posix(),
                "sha256": sha256(path),
                "bytes": path.stat().st_size,
            }
            for role, path in artifact_specs
        ],
        "environment": env_versions(),
        "coordination_run_id": coordination.get("run_id"),
        "notes": "只读生成；不重算预测、不写业务数据。",
    }
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 CHRONOS-016/017 运行清单 manifest")
    parser.add_argument("--task", required=True, choices=sorted(TASK_FILES))
    parser.add_argument("--tasks-dir", default=str(DEFAULT_TASKS))
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--out", default=None)
    parser.add_argument("--print", action="store_true", dest="print_only")
    args = parser.parse_args()

    tasks_dir = Path(args.tasks_dir).resolve()
    try:
        manifest = build(args.task, tasks_dir, args.run_id)
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print("生成失败：%s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2

    if args.print_only:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0
    out = Path(args.out) if args.out else (
        tasks_dir / args.task / "outputs" / ("run_manifest_%s.json" % manifest["run_id"]))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("manifest: %s" % out)
    print("run_id=%s models=%s artifacts=%d" % (
        manifest["run_id"], ",".join(m["name"] for m in manifest["models"]),
        len(manifest["artifacts"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
