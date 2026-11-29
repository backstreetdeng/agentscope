"""知识库路径与常量。"""
from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data" / "knowledge"
DOCS_FILE = DATA_DIR / "documents.jsonl"
STATE_FILE = DATA_DIR / "state.json"
RUNS_DIR = DATA_DIR / "runs"
ENTITY_CACHE_FILE = DATA_DIR / "entity_cache.json"
SOURCES_FILE = Path(__file__).with_name("sources.json")
SCHEMA_SQL = Path(__file__).with_name("schema.sql")

# B-01 已授权：DB 为主存；连接/查询不可用时回退文件存储并显式标注。
DB_SCHEMA = "knowledge"
DB_BLOCKER = "knowledge 数据库连接不可用，本轮回退文件存储并标注 db_skipped"


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
