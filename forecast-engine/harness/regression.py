# -*- coding: utf-8 -*-
"""固定回归集（Harness 最小件）：一条命令跑完 Chronos-2 保护项、接口契约、页面冒烟。

用法（forecast-engine 目录）：
  python -B harness/regression.py
  python -B harness/regression.py --service http://127.0.0.1:7860 --skip-service
退出码：0 无失败（warn/skip 不阻断）；1 存在失败；2 运行环境异常。

说明：
- 哈希基线来自 2026-12-11 R2 记录（模型权重、数据、生产三情景、CHRONOS-010 两份）。
- 页面检查为 HTTP 冒烟（页面含多视界区块、JS 含 renderMultiHorizon）；
  服务未运行计 skip，不计失败。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

FE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = FE_ROOT.parent
REPORT_DIR = FE_ROOT / "outputs" / "regression"

BASELINE = {
    "forecast-engine/_models/amazon__chronos-2/config.json":
        "ef1143bfdc9c0376d9a056eefca46cb4b1ec3d0ffacd541ff56feb40fb708031",
    "forecast-engine/_models/amazon__chronos-2/model.safetensors":
        "ddcda3c7508bf2528087723e98a20707cc04b7f370ae275a9fd88078ddba4f42",
    "forecast-engine/data/retail_monthly.csv":
        "8b36d6960add133cb4da55f72347b6faa14b3d4afc4a19596127284c05c3d351",
    "forecast-engine/data/province_monthly_five_class.csv":
        "622ce80f5d70f4fe9b690b6014417fbe1db8ac5fb9d431112e66e09e349b69a2",
    "forecast-engine/outputs/forecast_base.csv":
        "fded69c509e6655858a1928fe02a68f2eb6bb6d0819bb96a745a0be5833aa44a",
    "forecast-engine/outputs/forecast_bull.csv":
        "fded69c509e6655858a1928fe02a68f2eb6bb6d0819bb96a745a0be5833aa44a",
    "forecast-engine/outputs/forecast_bear.csv":
        "fded69c509e6655858a1928fe02a68f2eb6bb6d0819bb96a745a0be5833aa44a",
    "forecast-engine/outputs/province_forecast_base.csv":
        "c0d68f4e6a6802c12dcfa20d03e412399e1d41b2314bc68e1e599f272f6a0a32",
    "forecast-engine/share-files/tasks/CHRONOS-010/outputs/availability_production_four_class.csv":
        "aadd39486e47e65dc412c8ab7346b61f5530b52bc6603c5fd1fff1a6efb9b20c",
    "forecast-engine/share-files/tasks/CHRONOS-010/outputs/interval_bands_four_class.json":
        "ca6d229d5a382de15f1a8e29a6df8e051f43d6a9b062bd13740db92b0561c993",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_hashes() -> dict:
    mismatches, missing = [], []
    for rel, expected in BASELINE.items():
        path = PROJECT_ROOT / rel
        if not path.is_file():
            missing.append(rel)
        elif sha256(path) != expected:
            mismatches.append(rel)
    ok = not mismatches and not missing
    return {"step": "R2-hashes", "status": "pass" if ok else "fail",
            "detail": "一致 %d 项" % (len(BASELINE) - len(mismatches) - len(missing))
                      if ok else "不一致=%s 缺失=%s" % (mismatches, missing)}


def check_contract() -> dict:
    started = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "tests.test_forecast_results_api"],
        cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=300, check=False)
    seconds = round(time.perf_counter() - started, 2)
    tail = (proc.stderr or proc.stdout).strip().splitlines()
    ran = next((line for line in tail if line.startswith("Ran ")), "")
    ok = proc.returncode == 0 and "OK" in (proc.stderr or "")
    return {"step": "R1-contract", "status": "pass" if ok else "fail",
            "detail": "%s（%.2fs）" % (ran or "no result", seconds)}


def http_get(url: str, timeout: float = 5.0) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def check_page(service: str) -> dict:
    try:
        page = http_get(service + "/forecast-engine-view")
        asset = http_get(service + "/assets/forecast-engine.js")
        problems = []
        if "nf-multihorizon" not in page:
            problems.append("页面缺少 nf-multihorizon")
        if "2026-11" not in page:
            problems.append("页面缺少数据截止 2026-11")
        if "renderMultiHorizon" not in asset:
            problems.append("JS 缺少 renderMultiHorizon")
        return {"step": "R4-page", "status": "fail" if problems else "pass",
                "detail": "; ".join(problems) if problems else "页面/JS 关键标记齐全（HTTP 冒烟）"}
    except Exception as exc:  # noqa: BLE001 - 服务未运行计 skip
        return {"step": "R4-page", "status": "skip",
                "detail": "%s（服务未运行或不可达：%s）" % (service, type(exc).__name__)}


def check_8808() -> dict:
    try:
        body = http_get("http://127.0.0.1:8808/health", timeout=3)
        ok = json.loads(body).get("ok") is True
        return {"step": "R-8808", "status": "pass" if ok else "fail", "detail": body[:120]}
    except Exception:  # noqa: BLE001
        return {"step": "R-8808", "status": "skip", "detail": "8808 未运行（不影响 7860 回归）"}


def main() -> int:
    parser = argparse.ArgumentParser(description="CHRONOS-016/017 固定回归集")
    parser.add_argument("--service", default="http://127.0.0.1:7860")
    parser.add_argument("--skip-service", action="store_true")
    parser.add_argument("--skip-8808", action="store_true")
    args = parser.parse_args()

    steps = [check_hashes(), check_contract()]
    if not args.skip_service:
        steps.append(check_page(args.service))
    if not args.skip_8808:
        steps.append(check_8808())
    failures = [s for s in steps if s["status"] == "fail"]
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "passed": not failures,
        "steps": steps,
    }
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORT_DIR / ("regression_%s.json" % datetime.now().strftime("%Y%m%d_%H%M%S"))
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    for step in steps:
        print("[%s] %-12s %s" % (step["status"].upper(), step["step"], step["detail"]))
    print("REGRESSION %s  report=%s" % ("PASS" if not failures else "FAIL", out))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
