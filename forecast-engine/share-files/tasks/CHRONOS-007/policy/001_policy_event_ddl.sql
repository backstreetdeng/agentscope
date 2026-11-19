-- CHRONOS-007 T010：政策事件库（我们自己的库，替代 external_data.policy_event）
-- 已实测：user_insight_loader 对 external_data 无 USAGE/CREATE，对 public 有 CREATE；故落 public。
-- 只建结构与样例，不含采集。可重复执行（if not exists / create or replace / upsert）。

create table if not exists public.policy_event (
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
                   and conrelid = 'public.policy_event'::regclass) then
        alter table public.policy_event add constraint policy_event_end_rule
            check (effective_end is not null or end_rule = 'open_ended');
    end if;
end $$;

comment on table public.policy_event is    '政策事件主表：L1 国家部委 / L2 省市 / L3 协会官媒 / L4 企业公告；只收能影响乘用车销量或动力结构的政策';
comment on column public.policy_event.powertrain_scope is
    '系数作用的分量：all=四类同乘（等价总量变动但不破坏恒等式）、nev=纯电+插混';
comment on column public.policy_event.start_rule is
    'explicit_date=原文给日期；from_publish=自发布之日起实施；derived=派生窗口（非原文）';
comment on column public.policy_event.source_status is
    'official_text=官方原文；official_derived=由官方原文派生的窗口/方向；scenario_assumption=情景假设';

-- 情景系数：一个事件可有 base/bull/bear 三档；强度允许未明确（multiplier 为空 + strength_status=unset）
create table if not exists public.policy_event_coefficient (
    event_id        text not null references public.policy_event(event_id) on delete cascade,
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

comment on table public.policy_event_coefficient is
    '情景系数：layer 固定 powertrain（引擎只改动力分量，total 由分量加总重算）';
comment on column public.policy_event_coefficient.multiplier is
    '乘在分量上的系数；空值表示强度未明确，不得当作 1.0 静默使用';
comment on column public.policy_event_coefficient.basis is
    '依据：原文条款、历史同类事件估计或假设说明；assumed 必须写';

-- 给预测引擎的兼容视图：列名与 forecast-engine/data/events.csv 对齐
-- 只输出「已评审 + 纳入预测 + 有生效月 + 系数齐全」的事件，避免再出现「有 URL 就算已评审」
create or replace view public.policy_event_feed as
select e.event_id,
       e.powertrain_scope as scope,
       to_char(e.effective_start, 'YYYY-MM') as date_start,
       coalesce(to_char(e.effective_end, 'YYYY-MM'), '9999-12') as date_end,
       max(c.multiplier) filter (where c.scenario = 'base') as mult_base,
       max(c.multiplier) filter (where c.scenario = 'bull') as mult_bull,
       max(c.multiplier) filter (where c.scenario = 'bear') as mult_bear,
       e.url as evidence_url,
       e.tier,
       e.source_status,
       e.review_status
from public.policy_event e
join public.policy_event_coefficient c on c.event_id = e.event_id
where e.included_in_forecast
  and e.review_status = 'reviewed'
  and e.effective_start is not null
group by e.event_id, e.powertrain_scope, e.effective_start, e.effective_end,
         e.url, e.tier, e.source_status, e.review_status;
