# -*- coding: utf-8 -*-
"""产业情报一句话查询的网页适配（INTEL-001）。

供 `POST /api/intel-workflow/query` 调用：接收一句话，跑 DAG，返回清单 + trace。
只读产物与回执，不采集期间不写库；补采时复用 `scripts/industry_intel_mvp.py`。
"""
from __future__ import annotations

import asyncio
from typing import Any

from utils.intel_pipeline import run_intel_query


def query(question: str, *, day: str | None = None,
          force_collect: bool = False) -> dict[str, Any]:
    text = str(question or "").strip()
    if not text:
        return {"status": "clarify", "clarify": "请说明你要看哪类情报：召回、政策、出海或质量投诉？",
                "items": [], "gate": {}, "trace": []}
    if len(text) > 300:
        text = text[:300]
    return asyncio.run(run_intel_query(text, day=day, force_collect=force_collect))
