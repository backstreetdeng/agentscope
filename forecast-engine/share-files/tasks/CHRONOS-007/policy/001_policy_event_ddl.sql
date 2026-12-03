-- CHRONOS-007 T010：政策事件库（我们自己的库，替代旧 anysearch 表）
-- 2026-11-23 迁移完成：三件对象已从 public 迁至 external_data（SET SCHEMA + 视图重建，
-- 迁移前留底见 policy/backup/20261119_pre_migration/）。本 DDL 已同步改指 external_data，可重复执行。
-- 只建结构与样例，不含采集。可重复执行（if not exists / create or replace / upsert）。

create table if not exists external_data.policy_event (
    event_id             text primary key,
    tier                 text not null check (tier in ('L1', 'L2', 'L3', 'L4')),
    title                text not null,
    doc_no               text,
    issuer               text not null,
    publish_date         date not null,
    url                  text not null check (url ~ '^https?://'),
    geo_level            text not null check (geo_level in ('national', 'province', 'city')),
    geo_codes            text[] not null default '{}',
    powertrain_scope     text not null check (powertrain_scope in ('all', 'nev', 'bev', 'phev', 'hev', 'ice')),
    vehicle_limited      boolean not null default false,
    vehicle_note         text,
    direction            text not null check (direction in ('positive', 'negative', 'neutral', 'mixed')),
    effective_start      date,
    start_rule           text not null default 'explicit_date'
                         check (start_rule in ('explicit_date', 'from_publish', 'derived')),
    effective_end        date,
    end_rule             text not null default 'explicit_date'
                         check (end_rule in ('explicit_date', 'open_ended', 'derived')),
    included_in_forecast boolean not null default false,
    source_status        text not null check (source_status in ('official_text', 'official_derived', 'scenario_assumption')),
    review_status        text not null default 'unreviewed'
                         check (review_status in ('unreviewed', 'reviewed', 'rejected')),
    reviewed_by          text,
    reviewed_at          timestamptz,
    last_verified        date,
    note                 text,
    created_at           timestamptz not null default now(),
    updated_at           timestamptz not null default now(),
    -- L1 国家部委：文号必填；L2 通告编号可空；L3/L4 不要求文号
    constraint policy_event_l1_doc_no check (tier <> 'L1' or doc_no is not null),
    -- 全国政策不带行政区划；省市政策必须带
    constraint policy_event_geo check (
        (geo_level = 'national' and cardinality(geo_codes) = 0)
        or (geo_level <> 'national' and cardinality(geo_codes) > 0)),
    -- 限定车型时必须写清限哪些
    constraint policy_event_vehicle check (not vehicle_limited or vehicle_note is not null),
    -- 窗口可为空（「发布之日起实施」等），但给了两端就要有序
    constraint policy_event_window check (
        effective_end is null or effective_start is null or effective_end >= effective_start),
    -- 「发布之日起实施」必须显式标注，不能靠空值猜；无结束月必须标 open_ended
    constraint policy_event_start_rule check (
        effective_start is not null or start_rule = 'from_publish'),
    constraint policy_event_end_rule check (
        effective_end is not null or end_rule = 'open_ended'),
    -- 已评审必须有评审人与时间
    constraint policy_event_reviewed check (
        review_status <> 'reviewed' or (reviewed_by is not null and reviewed_at is not null))
);

-- 已有表：补 end_rule 约束（create table if not exists 不会新增约束）
do $$
begin
    if not exists (select 1 from pg_constraint where conname = 'policy_event_end_rule'
                   and conrelid = 'external_data.policy_event'::regclass) then
        alter table external_data.policy_event add constraint policy_event_end_rule
            check (effective_end is not null or end_rule = 'open_ended');
    end if;
end $$;

comment on table external_data.policy_event is    '政策事件主表：L1 国家部委 / L2 省市 / L3 协会官媒 / L4 企业公告；只收能影响乘用车销量或动力结构的政策';
comment on column external_data.policy_event.powertrain_scope is
    '系数作用的分量：all=四类同乘（等价总量变动但不破坏恒等式）、nev=纯电+插混';
comment on column external_data.policy_event.start_rule is
    'explicit_date=原文给日期；from_publish=自发布之日起实施；derived=派生窗口（非原文）';
comment on column external_data.policy_event.source_status is
    'official_text=官方原文；official_derived=由官方原文派生的窗口/方向；scenario_assumption=情景假设';

-- 情景系数：一个事件可有 base/bull/bear 三档；强度允许未明确（multiplier 为空 + strength_status=unset）
create table if not exists external_data.policy_event_coefficient (
    event_id        text not null references external_data.policy_event(event_id) on delete cascade,
    scenario        text not null check (scenario in ('base', 'bull', 'bear')),
    layer           text not null default 'powertrain' check (layer = 'powertrain'),
    multiplier      numeric check (multiplier is null or (multiplier > 0 and multiplier <= 3)),
    strength_status text not null default 'unset'
                    check (strength_status in ('unset', 'assumed', 'estimated')),
    basis           text,
    updated_at      timestamptz not null default now(),
    primary key (event_id, scenario),
    -- 没依据就留空并标 unset，不允许「空的系数配一个 assumed」
    constraint policy_event_coefficient_strength check (
        (multiplier is null) = (strength_status = 'unset'))
);

comment on table external_data.policy_event_coefficient is
  'DEPRECATED（2026-11-26）：系数列已弃用，不再被任何读路径引用。系数唯一真值源为 '
  'external_data.exo_event_coefficient / exo_event_multiplier；本表只保留 event_id 与政策事实关联。';
comment on column external_data.policy_event_coefficient.multiplier is
  'DEPRECATED：系数唯一真值源为 exo_event_multiplier，禁止再从本列读数。';
comment on column external_data.policy_event_coefficient.basis is
  'DEPRECATED：依据文本已迁至 exo_event_multiplier.basis，仅作历史留档。';

-- 2026-11-26 系数唯一真值源收口：旧 feed 视图（把老表系数拼成 mult_base/bull/bear
-- 给预测引擎）是旁路来源，已删除且不再重建。系数读 external_data.exo_event_multiplier，
-- 经 forecast-engine/events/coefficient_source.py 的硬门过滤。
drop view if exists external_data.policy_event_feed;

-- 政策事实只读视图：只输出「谁发的 / 何时生效 / 文号 / 来源」，不含任何系数
create or replace view external_data.policy_event_fact as
select e.event_id,
       e.tier,
       e.title,
       e.issuer,
       e.doc_no,
       e.publish_date,
       e.effective_start,
       e.effective_end,
       e.powertrain_scope,
       e.geo_level,
       e.geo_codes,
       e.direction,
       e.url,
       e.source_status,
       e.review_status,
       e.included_in_forecast
from external_data.policy_event e;
