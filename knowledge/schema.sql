-- MKT-001 Phase 2 知识库 schema（B-01 授权后执行）
-- 目标库：3.146 vectordb；独立 schema，不触碰 miit / external_data / policycrawlerdb / public。
-- 推荐以 postgres 执行；也可由 vectordb 自行执行（该角色已有数据库 CREATE 权限）。
BEGIN;

CREATE SCHEMA IF NOT EXISTS knowledge AUTHORIZATION vectordb;
REVOKE ALL ON SCHEMA knowledge FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA knowledge TO vectordb;

-- 让对象归属业务角色 vectordb，避免 postgres 代建后还要逐表改 owner。
SET LOCAL ROLE vectordb;

CREATE TABLE IF NOT EXISTS knowledge.documents (
    doc_id          TEXT PRIMARY KEY,
    source_id       TEXT NOT NULL,
    source_name     TEXT NOT NULL,
    url             TEXT NOT NULL,
    canonical_url   TEXT NOT NULL,
    title           TEXT NOT NULL,
    published_at    TIMESTAMPTZ,
    fetched_at      TIMESTAMPTZ NOT NULL,
    summary         TEXT NOT NULL,
    body_text       TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    tags            TEXT[] NOT NULL DEFAULT '{}',
    brands          TEXT[] NOT NULL DEFAULT '{}',
    models          TEXT[] NOT NULL DEFAULT '{}',
    word_count      INT NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_url ON knowledge.documents (canonical_url);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_hash ON knowledge.documents (content_hash);
CREATE INDEX IF NOT EXISTS idx_knowledge_published ON knowledge.documents (published_at DESC);
CREATE INDEX IF NOT EXISTS idx_knowledge_source ON knowledge.documents (source_id);

CREATE TABLE IF NOT EXISTS knowledge.collect_runs (
    run_id          TEXT PRIMARY KEY,
    started_at      TIMESTAMPTZ NOT NULL,
    finished_at     TIMESTAMPTZ,
    status          TEXT NOT NULL,
    db_skipped      BOOLEAN NOT NULL DEFAULT false,
    ledger          JSONB NOT NULL DEFAULT '{}'::jsonb
);

COMMENT ON SCHEMA knowledge IS 'MKT-001 Phase 2 竞品知识库；与 miit/external_data/policycrawlerdb/public 隔离';
COMMENT ON COLUMN knowledge.documents.body_text IS '原文全文（TEXT，不截断），内部检索与回源核验用，不对外展示或转载';

RESET ROLE;

-- 显式授权（对象已归属 vectordb，以下为自授权与未来对象默认权限）。
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA knowledge TO vectordb;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA knowledge TO vectordb;
ALTER DEFAULT PRIVILEGES FOR ROLE vectordb IN SCHEMA knowledge
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO vectordb;
ALTER DEFAULT PRIVILEGES FOR ROLE vectordb IN SCHEMA knowledge
    GRANT USAGE, SELECT ON SEQUENCES TO vectordb;

COMMIT;
