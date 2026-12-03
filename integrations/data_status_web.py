# -*- coding: utf-8 -*-
"""数据源状态 Web 接口：页面与 DATA-STATUS.md 同源，均读 status.payload。

来源三处：external_data.data_source_card（登记）、实际表探测、consumed_by（消费方）。
只读；30 秒缓存，避免页面轮询把探测压力打到业务库。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from threading import Lock

ENGINE = Path(__file__).resolve().parents[1] / "forecast-engine"
_TTL_SECONDS = 30
_cache: dict = {"at": 0.0, "payload": None}
_lock = Lock()


def payload(force: bool = False) -> dict:
    now = time.time()
    with _lock:
        cached = _cache["payload"]
        if not force and cached is not None and now - _cache["at"] < _TTL_SECONDS:
            return cached
    engine = str(ENGINE)
    if engine not in sys.path:
        sys.path.insert(0, engine)
    from ingest import datacard, status

    conn = datacard.connect(readonly=True)
    try:
        data = status.payload(conn)
    finally:
        conn.close()
    data["cache_ttl_seconds"] = _TTL_SECONDS
    data["source_of_truth"] = str(Path(__file__).resolve().parents[1] / "DATA-STATUS.md")
    with _lock:
        _cache["at"] = now
        _cache["payload"] = data
    return data
