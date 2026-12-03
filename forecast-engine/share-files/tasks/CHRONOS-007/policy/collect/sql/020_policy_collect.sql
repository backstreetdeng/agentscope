-- CHRONOS-007 T011：政策采集流水线的入库对象（全部在 external_data）
-- 前提：用户已执行 000_authorize_external_data.sql，且旧 anysearch 表已按
-- 010_migrate_public_to_external_data.sql 文件头处理。
-- 可重复执行；本文件不碰 public，也不新建 schema。
--
-- 设计要点：
-- 1) policy_document 是「文档级」去重表：url_key = 规范化 URL 的 sha1，唯一键；
--    doc_key = 规范化文号的 sha1，只建普通索引，不建唯一约束——同一文号可能对应多份公开文档，
--    冲突由采集端标记待人工，不在库里强行合并。
-- 2) policy_collect_run 是运行台账：每次采集的来源数、抓取数、通过数、失败数。
-- 3) policy_review_queue 是「本周待评审清单」的数据库视图，只读不写。
-- 4) 采集端只写 unreviewed / included_in_forecast=false，不自动置 reviewed。

begin;

create table if not exists external_data.policy_document (
    url_key          text primary key,
    doc_key          text,
    normalized_url   text not null,
    url              text not null check (url ~ '^https?://'),
    tier             text not null check (tier in ('L1', 'L2', 'L3', 'L4')),
    source_id        text not null,
    title            text not null,
    doc_no           text,
    issuer           text,
    publish_date     date,
    publish_date_src text not null default 'unknown'
                     check (publish_date_src in ('source_api', 'list_page', 'detail_page', 'unknown')),
    event_id         text,
    geo_level        text,
    geo_codes        text[] not null default '{}',
    first_seen       date not null default current_date,
    last_seen        date not null default current_date,
    source_line      text not null default 'self_collected'
                     check (source_line in ('self_collected', 'business_ledger')),
    doc_no_status    text not null default 'unknown'
                     check (doc_no_status in ('source_api', 'detail_page', 'no_doc_no', 'unknown')),
    note             text
);

alter table external_data.policy_document
    add column if not exists source_line text not null default 'self_collected';
alter table external_data.policy_document
    add column if not exists doc_no_status text not null default 'unknown';

comment on column external_data.policy_document.source_line is
    '来源线：self_collected=本采集流水线自采；business_ledger=业务台账导入（policy_record 并行线）';
comment on column external_data.policy_document.doc_no_status is
    '文号状态：source_api=检索接口字段；detail_page=详情页补抓；no_doc_no=原文确无发文字号；unknown=未核';

comment on table external_data.policy_document is
    '政策文档级去重表：url_key 唯一；doc_key 为文号规范化哈希（非唯一，冲突标记待人工）';
comment on column external_data.policy_document.publish_date_src is
    '发布日期来源：source_api=检索接口字段 / list_page=列表页展示日期 / detail_page=详情页成文日期 / unknown=缺失（不参与回测）';

create index if not exists policy_document_doc_key_idx on external_data.policy_document (doc_key);
create index if not exists policy_document_publish_date_idx on external_data.policy_document (publish_date);
create index if not exists policy_document_tier_idx on external_data.policy_document (tier);

create table if not exists external_data.policy_collect_run (
    run_id           text primary key,
    mode             text not null check (mode in ('weekly', 'backfill', 'dry_run')),
    window_start     date,
    window_end       date,
    source_total     integer not null default 0,
    source_enabled   integer not null default 0,
    source_failed    integer not null default 0,
    fetched          integer not null default 0,
    accepted         integer not null default 0,
    rejected         integer not null default 0,
    pending          integer not null default 0,
    seen_before      integer not null default 0,
    inserted_event   integer not null default 0,
    started_at       timestamptz not null default now(),
    finished_at      timestamptz,
    note             text
);

comment on table external_data.policy_collect_run is
    '采集运行台账：每次一条；失败来源数、抓取/通过/拒绝/待补数都在这里，不靠日志文件回忆';

-- 待评审清单（数据库侧视图）：采集进来的事件 + 文档来源信息
create or replace view external_data.policy_review_queue as
select e.event_id,
       e.tier,
       e.title,
       e.doc_no,
       e.issuer,
       e.publish_date,
       e.url,
       e.geo_level,
       e.powertrain_scope,
       e.direction,
       e.effective_start,
       e.start_rule,
       e.effective_end,
       e.end_rule,
       d.url_key,
       d.source_id,
       d.publish_date_src,
       d.first_seen,
       coalesce(e.note, '') as note
from external_data.policy_event e
left join external_data.policy_document d on d.event_id = e.event_id
where e.review_status = 'unreviewed';

comment on view external_data.policy_review_queue is
    '待评审清单：review_status=unreviewed 的事件；采集端只写这一状态';

commit;
