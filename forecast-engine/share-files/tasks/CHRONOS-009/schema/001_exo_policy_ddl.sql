-- CHRONOS-009：外因第一批三类 + 油价序列（全部落 external_data，前缀 exo_）
-- 可重复执行；不碰 external_data.policy_event / policy_event_coefficient / policy_event_feed（2026-11-23 已迁至 external_data），
-- 也不碰 external_data 下任何既有表。
--
-- 设计：事件主表（measure）+ 参数表（value）+ 分省适用性（region）+ 连续变量（series_point）
--      + 证据表（evidence）+ 采集台账（collect_run）+ 月×省展开视图。

begin;

-- ---------------------------------------------------------------- 1. 事件主表
create table if not exists external_data.exo_policy_measure (
    measure_id          text primary key,
    category            text not null check (category in
                          ('purchase_tax','subsidy','trade_in','restriction','road_access')),
    sub_category        text,
    title               text not null,
    doc_no              text,
    issuer              text,
    publish_date        date,
    effective_start     date not null,
    effective_end       date,
    start_rule          text not null default 'unknown'
                        check (start_rule in ('explicit_date','from_publish','derived','unknown')),
    end_rule            text not null default 'unknown'
                        check (end_rule in ('explicit_date','open_ended','derived','unknown')),
    geo_level           text not null check (geo_level in ('national','province','city')),
    geo_codes           text[] not null default '{}',
    geo_scope_note      text,
    target_scope        text not null check (target_scope in
                          ('nev','bev','phev','hev','ice','ice_2_0l_below','passenger','all')),
    vehicle_limit_note  text,
    direction           text not null check (direction in ('negative','positive','neutral')),
    magnitude_kind      text check (magnitude_kind in ('rate','amount','quota','rule')),
    magnitude_text      text,
    status              text not null check (status in
                          ('verified_official','cross_checked','pending_verification','uncertain')),
    uncertainty_note    text,
    source_url          text,
    source_tier         text check (source_tier in ('L1','L2','L3','L4')),
    series_ref          text,
    collected_at        timestamptz not null default now(),
    last_verified       date,
    note                text,
    -- 国家部委级（L1）必须有文号，缺文号的不许冒充官方原文
    constraint exo_measure_l1_docno check (source_tier <> 'L1' or doc_no is not null),
    -- 结束早于开始一律拒绝
    constraint exo_measure_window check (effective_end is null or effective_end >= effective_start),
    -- 城市级必须带行政区划代码
    constraint exo_measure_city_geo check (geo_level <> 'city' or cardinality(geo_codes) > 0),
    -- 明确日期的窗口必须两端都有
    constraint exo_measure_explicit check
        (start_rule <> 'explicit_date' or effective_start is not null),
    -- 不确定状态必须写原因
    constraint exo_measure_uncertain_note check
        (status <> 'uncertain' or uncertainty_note is not null)
);

comment on table external_data.exo_policy_measure is
    'CHRONOS-009 外因事件主表：一条政策/一次调整一行；幅度明细在 exo_policy_value，分省适用性在 exo_policy_region';
comment on column external_data.exo_policy_measure.geo_scope_note is
    '到不了省级时写清原因与替代口径，例如「全国统一政策，分省仅体现适用性差异」';
comment on column external_data.exo_policy_measure.status is
    'verified_official=原文可读且字段逐项对上；cross_checked=原文不可达但两源以上一致；pending_verification=单一非官方源；uncertain=口径冲突/日期不明';

create index if not exists exo_measure_cat_idx on external_data.exo_policy_measure (category, effective_start);
create index if not exists exo_measure_window_idx on external_data.exo_policy_measure (effective_start, effective_end);
create index if not exists exo_measure_geo_idx on external_data.exo_policy_measure using gin (geo_codes);

-- ---------------------------------------------------------------- 2. 幅度参数表
create table if not exists external_data.exo_policy_value (
    measure_id      text not null references external_data.exo_policy_measure (measure_id) on delete cascade,
    param_key       text not null,
    param_value     numeric,
    unit            text,
    qualifier       text not null default '',
    apply_from      date,
    apply_to        date,
    value_status    text not null default 'pending_verification'
                    check (value_status in ('verified_official','cross_checked','derived','pending_verification','uncertain')),
    source_note     text,
    primary key (measure_id, param_key, qualifier, apply_from)
);

comment on table external_data.exo_policy_value is
    'CHRONOS-009 幅度参数：税率/减免上限/补贴金额/指标数/门槛值等；同一 measure 可多行（分档、分年退坡）';

do $$
begin
    -- 既有库升级：允许 value_status='derived'（派生值）
    alter table external_data.exo_policy_value
        drop constraint if exists exo_policy_value_value_status_check;
    alter table external_data.exo_policy_value
        add constraint exo_policy_value_value_status_check
        check (value_status in ('verified_official','cross_checked','derived','pending_verification','uncertain'));
end $$;
comment on column external_data.exo_policy_value.qualifier is
    '限定语，例如 per_vehicle / annual_total / bev_250_400km / phase_2025；空串表示无额外限定';

create index if not exists exo_value_key_idx on external_data.exo_policy_value (param_key);

-- ---------------------------------------------------------------- 3. 分省/市适用性
create table if not exists external_data.exo_policy_region (
    measure_id      text not null references external_data.exo_policy_measure (measure_id) on delete cascade,
    region_code     text not null,
    region_name     text not null,
    applies         boolean not null,
    rule_note       text,
    effective_start date,
    effective_end   date,
    primary key (measure_id, region_code)
);

comment on table external_data.exo_policy_region is
    'CHRONOS-009 分省/市适用性：全国统一政策也在此写出各省差异（是否试点、是否另有地方叠加）';

-- ---------------------------------------------------------------- 4. 连续变量（油价调价）
create table if not exists external_data.exo_series_point (
    series_id       text not null,
    obs_date        date not null,
    item            text not null check (item in ('gasoline','diesel')),
    change_yuan_per_ton numeric,
    price_yuan_per_ton  numeric,
    prev_obs_date   date,
    source_url      text,
    status          text not null default 'verified_official'
                    check (status in ('verified_official','cross_checked','pending_verification','uncertain')),
    collected_at    timestamptz not null default now(),
    note            text,
    primary key (series_id, obs_date, item)
);

comment on table external_data.exo_series_point is
    'CHRONOS-009 连续变量：发改委成品油调价，一行=一次调价×一个油品；change 为本次每吨调整额';

create index if not exists exo_series_date_idx on external_data.exo_series_point (series_id, obs_date);

-- ---------------------------------------------------------------- 5. 证据表
create table if not exists external_data.exo_evidence (
    evidence_id     bigserial primary key,
    measure_id      text,
    series_id       text,
    url             text not null,
    url_key         text not null,
    title           text,
    http_status     integer,
    content_sha256  text,
    fetched_at      timestamptz not null default now(),
    fetched_by      text not null default 'chronos009-fetch',
    wayback_url     text,
    extract_note    text,
    is_primary      boolean not null default false,
    unique (url_key, measure_id, series_id)
);

comment on table external_data.exo_evidence is
    'CHRONOS-009 证据：每条 measure 至少一条 primary；原文不可达时用 wayback_url 或第二来源，extract_note 写交叉结果';

create index if not exists exo_evidence_measure_idx on external_data.exo_evidence (measure_id);

-- ---------------------------------------------------------------- 6. 采集台账
create table if not exists external_data.exo_collect_run (
    run_id          text primary key,
    mode            text not null check (mode in ('seed_verify','discovery','oil_series','load','verify')),
    started_at      timestamptz not null default now(),
    finished_at     timestamptz,
    urls_total      integer not null default 0,
    urls_ok         integer not null default 0,
    urls_failed     integer not null default 0,
    measures_in     integer not null default 0,
    measures_out    integer not null default 0,
    note            text
);

comment on table external_data.exo_collect_run is
    'CHRONOS-009 采集/入库运行台账：每次一条，失败数必须落库，不靠日志文件回忆';

-- ---------------------------------------------------------------- 7. 月 × 省 展开视图
-- 目标粒度「月 × 省 × 生效区间 × 幅度」：把 measure × 月份 × 适用省展开。
-- 全国政策对 31 省全部展开（适用性由 exo_policy_region 覆盖：有行则按行，无行则视为全国适用）。
create or replace view external_data.exo_policy_month_region as
with months as (
    select date_trunc('month', gs)::date as ym
    from generate_series(date '2014-01-01', date '2027-12-01', interval '1 month') gs
),
prov as (
    select code, name from (values
        ('110000','北京市'),('120000','天津市'),('130000','河北省'),('140000','山西省'),
        ('150000','内蒙古自治区'),('210000','辽宁省'),('220000','吉林省'),('230000','黑龙江省'),
        ('310000','上海市'),('320000','江苏省'),('330000','浙江省'),('340000','安徽省'),
        ('350000','福建省'),('360000','江西省'),('370000','山东省'),('410000','河南省'),
        ('420000','湖北省'),('430000','湖南省'),('440000','广东省'),('450000','广西壮族自治区'),
        ('460000','海南省'),('500000','重庆市'),('510000','四川省'),('520000','贵州省'),
        ('530000','云南省'),('540000','西藏自治区'),('610000','陕西省'),('620000','甘肃省'),
        ('630000','青海省'),('640000','宁夏回族自治区'),('650000','新疆维吾尔自治区')
    ) v(code, name)
)
select m.measure_id,
       m.category,
       m.sub_category,
       mo.ym,
       p.code  as region_code,
       p.name  as region_name,
       coalesce(r.applies, true) as applies,
       r.rule_note,
       m.effective_start,
       m.effective_end,
       m.magnitude_kind,
       m.magnitude_text,
       m.target_scope,
       m.direction,
       m.status
from external_data.exo_policy_measure m
join months mo
  on mo.ym >= date_trunc('month', m.effective_start)::date
 and (m.effective_end is null or mo.ym <= date_trunc('month', m.effective_end)::date)
join prov p
  on m.geo_level = 'national'
  or (m.geo_level in ('province','city') and left(p.code, 2) = left(coalesce(m.geo_codes[1], ''), 2))
left join external_data.exo_policy_region r
  on r.measure_id = m.measure_id and r.region_code = p.code;

comment on view external_data.exo_policy_month_region is
    'CHRONOS-009 月×省展开：全国政策展开到 31 省（applies 由 region 表覆盖）；省市政策只展开到对应省份下的 31 省行中的一个';

commit;
