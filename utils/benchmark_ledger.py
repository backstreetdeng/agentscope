# -*- coding: utf-8 -*-
"""竞品对标跨 run 命中台账（MKT-001 ③跨 run 学习）。

目的：把每次 run 里「实体×工具×查询词」的命中情况沉淀下来，下次建图时
用真实命中率调整检索顺序与首选查询，让同样的坑只踩一次。

设计判据（冻结）：
- 纯记账，不引入模型调用；run 结束落账、建图时读账，全部确定性代码。
- 台账只改「先查哪、用什么词」的检索策略；验收标准、结论判据、预算一概不变。
- 双后端：postgres（external_data.benchmark_hit_ledger，146 业务库，生产口径）
  与 jsonl（runtime/benchmark-ledger/，无库权限或离线开发时的本机兜底）。
- 查询词归一化：车型名替换为 {entity} 槽位，跨车型复用同一模板；
  读取时按当前实体还原。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
JSONL_DIR = PROJECT_ROOT / "runtime" / "benchmark-ledger"
JSONL_PATH = JSONL_DIR / "hit-ledger.jsonl"

DDL = """
CREATE TABLE IF NOT EXISTS external_data.benchmark_hit_ledger (
  id bigserial PRIMARY KEY,
  board text NOT NULL,
  entity text NOT NULL,
  question_type text NOT NULL DEFAULT 'tier',
  tool text NOT NULL,
  query_norm text NOT NULL,
  calls integer NOT NULL DEFAULT 0,
  hits integer NOT NULL DEFAULT 0,
  last_hit_at timestamptz,
  last_run_id text,
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_benchmark_hit_ledger
    UNIQUE (board, entity, question_type, tool, query_norm)
);
"""

UPSERT = """
INSERT INTO external_data.benchmark_hit_ledger
  (board, entity, question_type, tool, query_norm, calls, hits, last_hit_at, last_run_id, updated_at)
VALUES (%s, %s, %s, %s, %s, 1, %s, %s, %s, now())
ON CONFLICT (board, entity, question_type, tool, query_norm)
DO UPDATE SET
  calls = external_data.benchmark_hit_ledger.calls + 1,
  hits = external_data.benchmark_hit_ledger.hits + EXCLUDED.hits,
  last_hit_at = COALESCE(EXCLUDED.last_hit_at, external_data.benchmark_hit_ledger.last_hit_at),
  last_run_id = EXCLUDED.last_run_id,
  updated_at = now()
"""

LOOKUP = """
SELECT tool, query_norm, calls, hits, last_hit_at, last_run_id
FROM external_data.benchmark_hit_ledger
WHERE board = %s AND entity = %s
ORDER BY (hits::float / GREATEST(calls, 1)) DESC, calls DESC, updated_at DESC
LIMIT %s
"""


def normalize_query(entity: str, query: str) -> str:
    """车型名挖槽 + 小写 + 压空白，得到可跨车型复用的查询模板。"""
    q = str(query or "").strip().lower()
    q = re.sub(r"\s+", " ", q)
    if entity:
        q = q.replace(str(entity).strip().lower(), "{entity}")
    return q


def denormalize_query(template: str, entity: str) -> str:
    return str(template or "").replace("{entity}", str(entity or ""))


def entries_from_tier_scan(state: dict) -> list[dict]:
    """从 DAG state 的 tier_scan 提取台账条目；0 命中与失败都是结果，如实落账。"""
    out: list[dict] = []
    for board, objects in (state.get("tier_scan") or {}).items():
        for entity, scan in (objects or {}).items():
            for row in (scan or {}).get("attempts") or []:
                tool = str(row.get("tool") or "").strip()
                if not tool:
                    continue  # _tier_note 的无工具说明行不是真实检索，不落账
                args = row.get("args") or {}
                query = str(row.get("query") or "")
                if not query and args:
                    query = json.dumps(args, ensure_ascii=False, sort_keys=True)
                hits = row.get("hits")
                status = str(row.get("status") or "")
                try:
                    hits_n = int(hits) if hits is not None else 0
                except (TypeError, ValueError):
                    hits_n = 0
                if status == "failed":
                    hits_n = 0
                out.append({
                    "board": str(board), "entity": str(entity), "tool": tool,
                    "query": query, "hits": max(0, hits_n),
                })
    return out


class HitLedger:
    """命中台账存取层。postgres 不可用时自动降级 jsonl，接口一致。"""

    def __init__(self, backend: str = "postgres", run_id: str = "",
                 jsonl_path: Path | None = None):
        self.backend = backend
        self.run_id = str(run_id or "")
        self.jsonl_path = Path(jsonl_path) if jsonl_path else JSONL_PATH
        self._conn: Any = None
        if backend == "postgres":
            try:
                self._conn = self._postgres_connect()
            except Exception:  # noqa: BLE001 - 无库权限/网络不可达时降级本机文件
                self.backend = "jsonl"
                self._conn = None

    def _postgres_connect(self):
        import psycopg2

        cfg = self._load_env()
        if not cfg.get("NEW_CAR_PG_USER"):
            raise RuntimeError("缺少 NEW_CAR_PG_* 环境配置")
        return psycopg2.connect(
            host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
            port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
            dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
            user=cfg.get("NEW_CAR_PG_USER", ""),
            password=cfg.get("NEW_CAR_PG_PASSWORD", ""),
            connect_timeout=8,
        )

    @staticmethod
    def _load_env() -> dict[str, str]:
        cfg: dict[str, str] = {}
        for name in (".env", ".env.new-car"):
            path = PROJECT_ROOT / name
            if not path.exists():
                continue
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                cfg.setdefault(key.strip(), value.strip().strip('"').strip("'"))
        return cfg

    def ensure_schema(self) -> bool:
        """建表（IF NOT EXISTS）；vectordb 账号对 external_data 有建表权限（已实测）。"""
        if self.backend != "postgres" or self._conn is None:
            return False
        with self._conn.cursor() as cur:
            cur.execute(DDL)
        self._conn.commit()
        return True

    def record(self, entries: list[dict], run_id: str = "") -> int:
        """落账一批条目；返回成功落账条数。"""
        rid = str(run_id or self.run_id)
        if not entries:
            return 0
        if self.backend == "postgres" and self._conn is not None:
            now = time.strftime("%Y-%m-%d %H:%M:%S+00", time.gmtime())
            with self._conn.cursor() as cur:
                for item in entries:
                    hits = max(0, int(item.get("hits") or 0))
                    cur.execute(UPSERT, (
                        str(item.get("board") or ""), str(item.get("entity") or ""),
                        str(item.get("question_type") or "tier"),
                        str(item.get("tool") or ""),
                        normalize_query(str(item.get("entity") or ""), str(item.get("query") or "")),
                        hits, now if hits else None, rid,
                    ))
            self._conn.commit()
            return len(entries)
        self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        with self.jsonl_path.open("a", encoding="utf-8") as fh:
            for item in entries:
                fh.write(json.dumps({
                    "run_id": rid, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "board": item.get("board"), "entity": item.get("entity"),
                    "question_type": item.get("question_type") or "tier",
                    "tool": item.get("tool"),
                    "query_norm": normalize_query(str(item.get("entity") or ""), str(item.get("query") or "")),
                    "hits": max(0, int(item.get("hits") or 0)),
                }, ensure_ascii=False) + "\n")
        return len(entries)

    def lookup(self, board: str, entity: str, limit: int = 12) -> list[dict]:
        """按命中率降序取该实体×板块的历史查询模板。"""
        board, entity = str(board or ""), str(entity or "")
        if not board or not entity:
            return []
        if self.backend == "postgres" and self._conn is not None:
            with self._conn.cursor() as cur:
                cur.execute(LOOKUP, (board, entity, limit))
                rows = cur.fetchall()
            out = []
            for tool, query_norm, calls, hits, _last_hit, _rid in rows:
                calls = int(calls or 0)
                hits = int(hits or 0)
                out.append({"tool": tool, "query_norm": query_norm, "calls": calls,
                            "hits": hits, "rate": (hits / calls) if calls else 0.0})
            return out
        if not self.jsonl_path.exists():
            return []
        agg: dict[tuple[str, str], dict] = {}
        for line in self.jsonl_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if str(row.get("board")) != board or str(row.get("entity")) != entity:
                continue
            key = (str(row.get("tool")), str(row.get("query_norm")))
            slot = agg.setdefault(key, {"tool": key[0], "query_norm": key[1],
                                        "calls": 0, "hits": 0})
            slot["calls"] += 1
            slot["hits"] += int(row.get("hits") or 0)
        out = sorted(agg.values(),
                     key=lambda r: (-(r["hits"] / r["calls"]) if r["calls"] else 0,
                                    -r["calls"]))[:limit]
        for row in out:
            row["rate"] = (row["hits"] / row["calls"]) if row["calls"] else 0.0
        return out

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._conn = None


def reorder_by_ledger(
    queries: list[str], seeds: list[dict], entity: str = "", insert: bool = False,
) -> list[str]:
    """台账验证过的查询提到队首。

    ``insert=True`` 时把本轮词表没有的命中词按实体补插到队首（知识库自由检索用）；
    结构化库的关键词组必须留在本轮词表内，不补插，避免串板块检索。
    """

    if not queries or not seeds:
        return list(queries)
    ranked: list[tuple[str, float]] = []
    for seed in seeds:
        norm = str(seed.get("query_norm") or "")
        if norm:
            ranked.append((norm, float(seed.get("rate") or 0)))
    # 命中率高的种子排前面；同率保持台账返回顺序。
    ranked.sort(key=lambda pair: -pair[1])
    rank_of = {norm: index for index, (norm, _rate) in enumerate(ranked)}
    known = {normalize_query("", query) for query in queries}

    def sort_key(pair: tuple[int, str]) -> tuple[int, int]:
        index, query = pair
        norm = normalize_query("", query)
        return (0, rank_of[norm]) if norm in rank_of else (1, index)

    ordered = [query for _, query in sorted(enumerate(queries), key=sort_key)]
    if not insert:
        return ordered
    inserted = [
        denormalize_query(norm, entity) for norm, _rate in ranked if norm not in known
    ]
    return inserted + ordered
