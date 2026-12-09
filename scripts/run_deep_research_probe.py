"""真实深研调用探针（流式 NDJSON，生产链路）。

POST /api/chat（agent=deep_research, stream=true），逐事件落盘，最后保存结果与报告。
用法（项目根）：..\\Scripts\\python.exe -B scripts/run_deep_research_probe.py "问题"
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUESTION = sys.argv[1] if len(sys.argv) > 1 else "在 20–25 万价格带给方盒子找空位"
URL = "http://127.0.0.1:7860/api/chat"


def main() -> int:
    payload = json.dumps({
        "agent": "deep_research", "question": QUESTION, "analysis_type": "",
        "mcp_plugins": [], "user_id": "probe-20261207", "stream": True,
    }).encode("utf-8")
    request = urllib.request.Request(
        URL, data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/x-ndjson"},
        method="POST",
    )
    started = time.monotonic()
    events: list[dict] = []
    final: dict = {}
    error = ""
    with urllib.request.urlopen(request, timeout=1800) as response:
        for raw in response:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            events.append(event)
            kind = event.get("type")
            if kind == "node":
                print(f"[node] {event.get('node_id')} {event.get('status')} "
                      f"{event.get('title') or ''} {event.get('summary') or ''}"[:220], flush=True)
            elif kind == "final":
                final = event.get("result") or {}
                break
            elif kind == "error":
                error = str(event.get("message") or "")
                break
    elapsed = round(time.monotonic() - started, 1)
    run_id = final.get("run_id") or "unknown-run"
    out_dir = ROOT / "outputs" / "MKT-002" / str(run_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "events.ndjson").write_text(
        "\n".join(json.dumps(event, ensure_ascii=False) for event in events), encoding="utf-8")
    (out_dir / "result.json").write_text(
        json.dumps(final, ensure_ascii=False, indent=2), encoding="utf-8")
    report = final.get("report") or ""
    if report:
        (out_dir / "report.md").write_text(report, encoding="utf-8")
    summary = {
        "question": QUESTION, "run_id": run_id, "elapsed_s": elapsed,
        "error": error, "event_count": len(events),
        "node_status": {event.get("node_id"): event.get("status")
                        for event in events if event.get("type") == "node"},
        "result_keys": sorted(final.keys()),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    print("RUN_ID=" + run_id)
    print("ELAPSED_S=" + str(elapsed))
    print("ERROR=" + (error or "none"))
    print("RESULT_KEYS=" + ",".join(sorted(final.keys())))
    print("OUT_DIR=" + str(out_dir))
    return 0 if not error else 1


if __name__ == "__main__":
    raise SystemExit(main())
