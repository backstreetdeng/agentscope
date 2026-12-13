#!/usr/bin/env python
"""S5 归档（T5.2）：写 ``manifest.json``（三哈希 + 成本 + fixture 版本），并可复算校验。

用法：
    ..\\Scripts\\python.exe -B scripts/finalize_delivery.py --run <RUN>
    ..\\Scripts\\python.exe -B scripts/finalize_delivery.py --run <RUN> --verify

只读产物、只写 ``manifest.json``；0 DB / 0 联网 / 0 模型调用。
哈希来自文件实际字节，不手填；``--verify`` 复算三哈希，任一不一致退出码 1。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_RUN = (ROOT / "outputs/competitor-capability-upgrade/"
               "20261211-multibrand-rebaseline/run-20261212-01")
CORE = ("benchmark-matrix.json", "REPORT.md", "REPORT.html")
EXTRA = ("lead-matrix.json", "comparability.json", "attribution.json", "recommendations.json",
         "stage-validation.json", "milestone-m1.json", "md-html-number-diff.json",
         "REPORT-LINES.json", "price-receipts.json", "source-index.json", "dimension-map.json")
REBUILD = (
    "..\\Scripts\\python.exe -B scripts\\run_benchmark_offline.py "
    "--fixtures {fixtures} --out {run} --assert-milestone",
    "..\\Scripts\\python.exe -B scripts\\build_s4_lead.py --run {run} --verify",
    "..\\Scripts\\python.exe -B scripts\\finalize_delivery.py --run {run}",
)
VERIFY = (
    "..\\Scripts\\python.exe -B scripts\\build_s4_lead.py --run {run} --verify",
    "..\\Scripts\\python.exe -B scripts\\finalize_delivery.py --run {run} --verify",
    "..\\Scripts\\python.exe -B -m unittest discover -s tests -p \"test_same_source_report.py\"",
    "..\\Scripts\\python.exe -B scripts\\run_benchmark_regression.py "
    "--out runtime\\benchmark-regression\\<ts> --assert-baseline",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig")) if Path(path).is_file() else {}


def _hash_block(run: Path, names: tuple[str, ...]) -> dict[str, str]:
    return {name: _sha256(run / name) for name in names if (run / name).is_file()}


def build(run: Path, fixtures: Path) -> dict:
    stage = _load(run / "stage-validation.json")
    diff = _load(run / "md-html-number-diff.json")
    milestone = _load(run / "milestone-m1.json")
    thresholds = _load(run / "thresholds.json")
    attribution = _load(run / "attribution.json")
    recommendations = _load(run / "recommendations.json")
    comparability = _load(run / "comparability.json")
    fixture_hashes = _hash_block(fixtures, ("thresholds.json", "known-good.json",
                                            "benchmark-matrix.json", "price-receipts.json",
                                            "source-index.json", "parity-check.json"))
    return {
        "schema_version": "delivery-manifest@1",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "run": str(run),
        "fixtures": str(fixtures),
        "artifact_hashes": _hash_block(run, CORE),
        "companion_hashes": _hash_block(run, EXTRA),
        "fixture_versions": {
            "thresholds_version": str(thresholds.get("version") or ""),
            "thresholds_sha256": fixture_hashes.get("thresholds.json", ""),
            "fixture_hashes": fixture_hashes,
        },
        "cost": {"tokens": 0, "cny": 0.0, "model_calls": 0, "db_calls": 0, "net_calls": 0,
                 "source": "offline fixtures（run-log.txt 声明 db_calls=0 net_calls=0）"},
        "delivery_lines": stage.get("delivery_lines") or {},
        "same_source": {"passed": bool(diff.get("passed")),
                        "md_total": diff.get("md_total"), "html_total": diff.get("html_total"),
                        "md_only": diff.get("md_only"), "html_only": diff.get("html_only")},
        "s4": {
            "comparability": comparability.get("summary") or {},
            "attribution": attribution.get("summary") or {},
            "recommendations": recommendations.get("summary") or {},
        },
        "milestone": {"passed": bool(milestone.get("milestone_passed")),
                      "checks": [item.get("id") for item in milestone.get("checks") or []]},
        "rebuild": [command.format(fixtures=fixtures, run=run) for command in REBUILD],
        "verify": [command.format(run=run) for command in VERIFY],
        "hash_rule": "三哈希取文件字节 SHA256；重新生成任一产物后必须重跑本脚本，不得手填",
    }


def verify(run: Path) -> list[str]:
    issues: list[str] = []
    manifest_path = run / "manifest.json"
    if not manifest_path.is_file():
        return [f"缺 manifest.json：{manifest_path}"]
    manifest = _load(manifest_path)
    for name, expected in (manifest.get("artifact_hashes") or {}).items():
        path = run / name
        if not path.is_file():
            issues.append(f"产物缺失：{name}")
            continue
        actual = _sha256(path)
        if actual != expected:
            issues.append(f"{name} 哈希不符：manifest={expected[:12]} 实际={actual[:12]}")
    missing = [name for name in CORE if name not in (manifest.get("artifact_hashes") or {})]
    if missing:
        issues.append(f"manifest 缺三哈希：{missing}")
    stage = _load(run / "stage-validation.json")
    delivery = stage.get("delivery_lines") or {}
    if not delivery:
        issues.append("stage-validation.json 缺 delivery_lines（T5.2 未接线）")
    elif not delivery.get("passed"):
        issues.append(f"交付线门禁未过：{delivery.get('failures')}")
    if not (manifest.get("delivery_lines") or {}).get("passed"):
        issues.append("manifest 记录的交付线门禁未通过")
    if not (manifest.get("same_source") or {}).get("passed"):
        issues.append("manifest 记录的同源校验未通过")
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description="S5 归档：manifest 生成与复算")
    parser.add_argument("--run", default=str(DEFAULT_RUN))
    parser.add_argument("--fixtures", default="")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()

    run = Path(args.run)
    fixtures = Path(args.fixtures) if args.fixtures else run / "fixtures"
    if args.verify:
        issues = verify(run)
        if issues:
            print("manifest 校验未通过：")
            for issue in issues:
                print(" - " + issue)
            return 1
        print(f"manifest 校验通过：{run / 'manifest.json'}")
        return 0

    payload = build(run, fixtures)
    (run / "manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"manifest": str(run / "manifest.json"),
                      "artifact_hashes": payload["artifact_hashes"],
                      "delivery_lines": {
                          "passed": (payload["delivery_lines"] or {}).get("passed"),
                          "actual": (payload["delivery_lines"] or {}).get("actual"),
                          "targets": (payload["delivery_lines"] or {}).get("targets")}},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
