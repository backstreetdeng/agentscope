"""竞品知识库只读检索工具（MKT-001 Phase 2 / P2 证据位）。"""
from __future__ import annotations

import json

from agentscope.message import TextBlock
from agentscope.tool import ToolChunk

from knowledge.search import search_knowledge
from tools.custom_tools import ReadOnlyBusinessTool, record_tool_call


class KnowledgeSearchTool(ReadOnlyBusinessTool):
    """按关键词/品牌/车型/标签/时间检索竞品知识库，返回可回源摘要。"""

    name = "knowledge_search"
    description = (
        "检索竞品知识库（垂媒评测、技术拆解、供应链、口碑摘要）。"
        "返回标题、来源、发布时间、可回源 URL 与摘要；仅作 P2 定性证据，"
        "引用时必须带 URL 与时间。优先查 PostgreSQL（knowledge schema），"
        "数据库不可用时回退本地文件并返回 db_status=blocked，不得把回退结果冒充已入库。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "检索关键词，如“理想 L7 智驾 评测”"},
            "brand": {"type": "string", "description": "品牌过滤，如“理想”"},
            "model": {"type": "string", "description": "车型过滤，如“理想L7”"},
            "tag": {"type": "string", "description": "主题标签：评测/智驾/座舱/三电/技术方案/供应链/上市/价格/销量/口碑"},
            "days": {"type": "integer", "description": "最近 N 天，默认 180", "minimum": 0},
            "limit": {"type": "integer", "description": "返回条数，默认 10，最大 20", "minimum": 1},
        },
        "required": [],
    }

    async def call(
        self,
        query: str = "",
        brand: str = "",
        model: str = "",
        tag: str = "",
        days: int = 180,
        limit: int = 10,
    ) -> ToolChunk:
        record_tool_call(
            self.name, "running", f"query={query[:60]}; brand={brand}; model={model}; tag={tag}",
        )
        try:
            payload = search_knowledge(
                query, brand=brand, model=model, tag=tag, days=days,
                limit=max(1, min(int(limit or 10), 20)),
            )
            record_tool_call(
                self.name, "success",
                f"count={payload['count']}; total={payload['total_documents']}; store={payload['store']}",
            )
        except Exception as exc:  # noqa: BLE001 - 工具失败显式返回，不静默
            payload = {
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}"[:300],
                "items": [],
            }
            record_tool_call(self.name, "failed", payload["error"])
        return ToolChunk(content=[TextBlock(text=json.dumps(payload, ensure_ascii=False, indent=2))])
