"""Web-only engine backtests: national M1/M2 and province share method.

与预测助手工具契约分离：不新增 LLM 工具名，也不改变 SYSTEM_PROMPT 的 schema。
回测在任务私有的引擎副本内重灌数据后执行，不写源库。
"""
from __future__ import annotations
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from threading import Lock, Thread

from integrations.forecast_engine_runtime import PROJECT, ForecastEngineSession

ARGS = {"horizon": 6, "include_m3": False}
PROVINCE_ARGS = {}
_JOBS = {}
_LOCK = Lock()


def start():
    return _start("run_backtest", ARGS, "引擎回测正在执行")


def start_province():
    return _start("run_province_backtest", PROVINCE_ARGS, "分省回测正在执行")


def _start(tool, arguments, message):
    session = ForecastEngineSession()
    session.prepare()
    job = dict(run_id=session.run_id, status="running", tool=tool,
               arguments=dict(arguments), message=message,
               created_at=datetime.now().astimezone().isoformat(), model_used=False)
    with _LOCK:
        _JOBS[session.run_id] = job
    _save(session, job)
    Thread(target=_work, args=(session, tool, arguments), daemon=True, name=session.run_id).start()
    return dict(job)


def get(run_id):
    if not re.fullmatch(r"forecast-[a-f0-9]{32}", run_id):
        raise ValueError("无效的回测任务编号。")
    with _LOCK:
        if run_id in _JOBS:
            return dict(_JOBS[run_id])
    path = PROJECT / "runtime/forecast-engine-runs" / run_id / "web-job.json"
    if not path.is_file():
        raise ValueError("未找到回测任务。")
    job = json.loads(path.read_text(encoding="utf-8"))
    if job.get("status") == "running":
        job.update(status="failed", message="服务重启中断了回测；证据保留，请重新运行。")
    return job


def _work(session, tool, arguments):
    try:
        request = session.root / "backtest-request.json"
        request.write_text(json.dumps({"name": tool, "arguments": dict(arguments)},
                                      ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                   HF_HUB_OFFLINE="1", OMP_NUM_THREADS="2", OPENBLAS_NUM_THREADS="2")
        process = subprocess.run(
            [sys.executable, "-B", str(PROJECT / "scripts/forecast_engine_worker.py"),
             "--request", str(request)],
            cwd=str(PROJECT), env=env, capture_output=True, timeout=300)
        if process.returncode:
            raise ValueError("回测子进程失败；证据保留在任务目录。")
        result = json.loads(process.stdout.decode("utf-8"))
        if not result.get("ok"):
            raise ValueError(result.get("error") or "回测工具返回错误。")
        values = dict(status="completed", message="引擎回测结果已生成",
                      data=result["data"], receipt_count=1)
    except Exception as exc:  # noqa: BLE001
        values = dict(status="failed", message=str(exc)[:500])
    with _LOCK:
        job = _JOBS[session.run_id]
        job.update(values)
        _save(session, job)


def _save(session, job):
    path = session.root / "web-job.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
