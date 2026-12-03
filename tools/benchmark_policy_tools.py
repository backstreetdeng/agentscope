"""竞品对标自采政策库只读工具。

数据源：external_data.policy_document（CHRONOS-007 自采政策原文，与业务台账
policy_record 是两条互不相通的线）。本工具只提供**行业级/地方级政策背景**，
不提供车型级政策优势：政策按适用条件圈定范围，是否适用于某款车需另做条件匹配，
不得把这里的条目写进矩阵「政策事件」单元格冒充车型级证据。

证据等级统一标注「库内数据」，并显式给出 evidence_layer=行业级/地方级、
model_level=false，便于报告分栏引用。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import psycopg2

from agentscope.message import TextBlock
from agentscope.tool import ToolChunk

from tools.custom_tools import ReadOnlyBusinessTool, record_tool_call
from tools.miit_tools import _load_env

POLICY_DOC_TABLE = "external_data.policy_document"
MAX_LIMIT = 50

# policy_document 没有 province 列，省级来源以 geo_codes 标识；当前只存在三个省级源。
PROVINCE_BY_CODE = {
    "110000": "北京",
    "310000": "上海",
    "440000": "广东",
}

_GEO_LABEL = {"national": "行业级", "province": "地方级"}


class PolicyDocumentService:
    """自采政策库只读访问（loader 账号，与 CHRONOS-007 入库同源）。"""

    def __init__(self) -> None:
        self._cfg = _load_env()

    def _connect(self) -> psycopg2.extensions.connection:
        return psycopg2.connect(
            host=self._cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
            port=int(self._cfg.get("NEW_CAR_PG_PORT", "5432")),
            dbname=self._cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
            user=self._cfg.get("USER_INSIGHT_LOADER_USER", ""),
            password=self._cfg.get("USER_INSIGHT_LOADER_PASSWORD", ""),
            connect_timeout=8,
            application_name="benchmark-policy-documents",
        )

    def _coverage(self, cur: Any) -> dict[str, Any]:
        cur.execute(
            f"SELECT geo_level, count(*), min(publish_date), max(publish_date) "
            f"FROM {POLICY_DOC_TABLE} GROUP BY geo_level"
        )
        by_level = {row[0]: int(row[1]) for row in cur.fetchall()}
        cur.execute(
            f"SELECT min(publish_date), max(publish_date), count(*) FROM {POLICY_DOC_TABLE}"
        )
        min_date, max_date, total = cur.fetchone()
        return {
            "storage_table": POLICY_DOC_TABLE,
            "source_line": "self_collected",
            "row_count": int(total or 0),
            "national_count": by_level.get("national", 0),
            "province_count": by_level.get("province", 0),
            "date_range": [
                str(min_date) if min_date else "",
                str(max_date) if max_date else "",
            ],
        }

    def search(
        self,
        keyword: str = "",
        geo_level: str = "all",
        date_from: str = "",
        date_to: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        keyword = (keyword or "").strip()
        geo_level = (geo_level or "all").strip().lower()
        if geo_level not in {"all", "national", "province"}:
            raise ValueError("geo_level 只能是 all / national / province。")
        limit = max(1, min(int(limit), MAX_LIMIT))

        clauses, args = [], []
        # 行政目录批次不是政策条件（与采集端 EXCLUDE_RULES 一致），默认不返回。
        clauses.append("title NOT LIKE %s")
        args.append("%道路机动车辆生产企业及产品%")
        if keyword:
            clauses.append("(title ILIKE %s OR coalesce(doc_no, '') ILIKE %s "
                           "OR coalesce(issuer, '') ILIKE %s)")
            args.extend([f"%{keyword}%"] * 3)
        if geo_level != "all":
            clauses.append("geo_level = %s")
            args.append(geo_level)
        if date_from:
            clauses.append("publish_date >= %s")
            args.append(date_from)
        if date_to:
            clauses.append("publish_date <= %s")
            args.append(date_to)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                coverage = self._coverage(cur)
                cur.execute(
                    f"SELECT count(*) FROM {POLICY_DOC_TABLE}{where}", args
                )
                matched = int(cur.fetchone()[0])
                cur.execute(
                    f"SELECT doc_key, title, doc_no, issuer, publish_date, tier, "
                    f"geo_level, geo_codes, url, doc_no_status "
                    f"FROM {POLICY_DOC_TABLE}{where} "
                    f"ORDER BY publish_date DESC NULLS LAST, title LIMIT %s",
                    args + [limit],
                )
                rows = cur.fetchall()
        finally:
            conn.close()

        items = []
        for (doc_key, title, doc_no, issuer, publish_date, tier, level, codes,
             url, doc_no_status) in rows:
            layer = _GEO_LABEL.get(level, "地方级")
            region = "全国" if level == "national" else (
                "、".join(PROVINCE_BY_CODE.get(str(code), str(code)) for code in (codes or []))
                or "未标注地区"
            )
            items.append({
                "doc_key": doc_key,
                "receipt_id": f"POL-DOC-{str(doc_key)[:10]}",
                "title": title,
                "doc_no": doc_no or "no_doc_no",
                "doc_no_status": doc_no_status,
                "issuer": issuer,
                "publish_date": str(publish_date) if publish_date else "",
                "tier": tier,
                "geo_level": level,
                "region": region,
                "evidence_layer": layer,
                "model_level": False,
                "url": url,
                "evidence_level": "in_library",
                "note": f"库内数据｜自采政策库｜{layer}｜非车型级",
            })

        result: dict[str, Any] = {
            "success": True,
            "status": "ok" if items else "no_data",
            "source": "db",
            "evidence_level": "in_library",
            "evidence_layer": "行业级/地方级",
            "model_level": False,
            "storage_table": POLICY_DOC_TABLE,
            "source_line": "self_collected",
            "query": {
                "keyword": keyword,
                "geo_level": geo_level,
                "date_from": date_from,
                "date_to": date_to,
                "limit": limit,
            },
            "matched": matched,
            "count": len(items),
            "items": items,
            "coverage": coverage,
            "note": (
                "本工具只提供行业级/地方级政策背景，不得写入矩阵「政策事件」单元格冒充车型级优势；"
                "引用时须带 receipt_id、发布日期与原文链接，并在报告单独分栏说明。"
            ),
        }
        if not items:
            result["reason"] = "自采政策库未命中；不得据此推断「没有政策」，只能写「未检索到」。"
        return result


def _chunk(result: dict[str, Any]) -> ToolChunk:
    return ToolChunk(content=[TextBlock(text=json.dumps(result, ensure_ascii=False, default=str))])


class BenchmarkPolicyDocumentsTool(ReadOnlyBusinessTool):
    """检索自采政策库（国家级/省级），用于行业级政策背景。"""

    name = "benchmark_policy_documents"
    description = (
        "检索自采政策库 external_data.policy_document（国家级与省级政策原文，只读）。"
        "返回标题、发文机关、文号、发布日期、原文链接，并标注 evidence_layer=行业级/地方级、"
        "model_level=false。仅用于竞品对标的「行业级政策背景」，"
        "不得作为车型级政策优势写入矩阵「政策事件」维度。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "keyword": {
                "type": "string",
                "description": "标题/文号/发文机关关键词，例如：购置税、以旧换新、新能源汽车。",
            },
            "geo_level": {
                "type": "string",
                "enum": ["all", "national", "province"],
                "description": "all=全部；national=国家级（行业级）；province=省级（地方级）。",
                "default": "all",
            },
            "date_from": {"type": "string", "description": "发布日期下限 YYYY-MM-DD。"},
            "date_to": {"type": "string", "description": "发布日期上限 YYYY-MM-DD。"},
            "limit": {
                "type": "integer",
                "description": "返回条数，默认 20，最大 50。",
                "default": 20,
            },
        },
        "required": [],
    }

    async def call(
        self,
        keyword: str = "",
        geo_level: str = "all",
        date_from: str = "",
        date_to: str = "",
        limit: int = 20,
    ) -> ToolChunk:
        try:
            result = await asyncio.to_thread(
                PolicyDocumentService().search,
                keyword,
                geo_level,
                date_from,
                date_to,
                limit,
            )
            record_tool_call(
                self.name,
                "success" if result.get("status") == "ok" else "no_data",
                f"keyword={keyword[:40]}; geo={geo_level}; count={result.get('count')}",
            )
            return _chunk(result)
        except Exception as exc:
            record_tool_call(self.name, "error", f"keyword={keyword[:40]}; error={type(exc).__name__}: {exc}")
            return _chunk({
                "success": False,
                "status": "unavailable",
                "source": "db",
                "evidence_level": "in_library",
                "storage_table": POLICY_DOC_TABLE,
                "reason": f"{type(exc).__name__}: {exc}"[:300],
                "note": "自采政策库暂不可用；报告须写明该数据源不可用，不得用联网政策新闻冒充库内数据。",
            })


def build_benchmark_policy_tools() -> list[ReadOnlyBusinessTool]:
    """竞品对标自采政策库工具集（行业级/地方级背景）。"""

    return [BenchmarkPolicyDocumentsTool()]
