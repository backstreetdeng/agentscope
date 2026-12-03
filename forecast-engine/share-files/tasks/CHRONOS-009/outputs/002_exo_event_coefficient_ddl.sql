-- CHRONOS-009 系数标定结果表（P1 执行版）
-- 只增不改：同一 (event_id, scope, method, version) 不覆盖，重跑另起 version。
-- 不碰 public.policy_event / policy_event_coefficient / policy_event_feed（只读校验行数）。
--
-- P1 修订（相对首版）：
--   1. 允许 NULL：未标定的系数写空值并标 usable='unset'，不写 1.0（1.0 会被读成「确认无影响」）。
--   2. usable 增加 'unset'；multiplier.base/bull/bear 与 effective_month 可空，但必须整组为空或整组非空。
--   3. 新增 provenance，区分 calibrated / derived / literature_prior / not_calibrated / blocked。
--   4. scope 增加 'nev_vs_total'（减半的对照口径）。

create table if not exists external_data.exo_event_coefficient (
    coeff_id        bigserial primary key,
    event_id        text        not null,
    event_name      text,
    scope           text        not null check (scope in
                        ('total','nev_level','nev_share','nev','ice',
                         'nev_vs_ice','nev_vs_total','nev_minus_ice')),
    effective_start date,
    effective_end   date,
    window_text     text,
    control_text    text,
    method          text        not null,
    n_obs           integer,
    point_est       double precision,
    ci_low          double precision,
    ci_high         double precision,
    usable          text        not null check (usable in ('yes','conditional','no','unset')),
    usability_note  text,
    source_data     text        not null default 'retail_monthly.csv+province_monthly_real.csv',
    version         text        not null default 'p1-2026-11-23',
    created_at      timestamptz not null default now(),
    unique (event_id, scope, method, version)
);

comment on table external_data.exo_event_coefficient is
  'CHRONOS-009 外因事件系数标定结果：逐事件窗口/对照/样本量/点估计/CI/可用性判定。point_est 为空表示未标定（usable=unset），不是 0 也不是 1。';

create table if not exists external_data.exo_event_multiplier (
    multiplier_id   bigserial primary key,
    event_id        text    not null,
    scope           text    not null check (scope in ('total','nev_level','nev_share','nev','ice')),
    effective_month char(7),
    base            double precision,
    bull            double precision,
    bear            double precision,
    usable          text    not null check (usable in ('yes','conditional','no','unset')),
    provenance      text    not null check (provenance in
                        ('calibrated','derived','literature_prior','not_calibrated','blocked')),
    basis           text,
    forward_applicable boolean not null default false,
    note            text,
    version         text    not null default 'p1-2026-11-23',
    created_at      timestamptz not null default now(),
    unique (event_id, scope, effective_month, version),
    constraint mult_null_group check (
        (base is null and bull is null and bear is null and effective_month is null
             and usable in ('unset','no'))
        or (base is not null and bull is not null and bear is not null and effective_month is not null)
    )
);

comment on table external_data.exo_event_multiplier is
  'CHRONOS-009 给预测引擎消费的乘数表：scope × 生效月份 × base/bull/bear。base 为空表示未标定，禁止用 1.0 代替。';

-- ---------------------------------------------------------------------------
-- P1.1 分组互斥（2026-11-23）。可重复执行：只加列 / 加约束，不改已有数据。
-- 三个判定维度落在列上：作用人群、生效区间（effective_start/end 或 effective_month）、影响口径（scope）。
-- overlap_group = 作用人群 × 生效区间；policy_tier 决定组内优先级；
-- is_primary 标记同一 (事件, 区间, 口径) 下的代表口径，稳健性变体为 false。
-- ---------------------------------------------------------------------------
alter table external_data.exo_event_coefficient
    add column if not exists overlap_group text,
    add column if not exists policy_tier   text,
    add column if not exists is_primary    boolean not null default false,
    add column if not exists overlap_note  text;

alter table external_data.exo_event_multiplier
    add column if not exists overlap_group text,
    add column if not exists policy_tier   text,
    add column if not exists is_primary    boolean not null default false,
    add column if not exists overlap_note  text;

do $$
begin
    if not exists (select 1 from pg_constraint where conname = 'coef_tier_chk') then
        alter table external_data.exo_event_coefficient
            add constraint coef_tier_chk
            check (policy_tier in ('mandatory', 'subsidy', 'guidance', 'market'));
    end if;
    if not exists (select 1 from pg_constraint where conname = 'mult_tier_chk') then
        alter table external_data.exo_event_multiplier
            add constraint mult_tier_chk
            check (policy_tier in ('mandatory', 'subsidy', 'guidance', 'market'));
    end if;
end $$;

comment on column external_data.exo_event_coefficient.overlap_group is
  '互斥分组 = 作用人群 × 生效区间。同组 + 同月 + 作用分量重叠时只允许一条生效。';
comment on column external_data.exo_event_coefficient.policy_tier is
  '政策强制性：mandatory > subsidy > guidance > market，组内按此顺序取一条。';
comment on column external_data.exo_event_coefficient.is_primary is
  '同一 (事件, 区间, 口径) 下的代表口径；稳健性/替代对照为 false，组内不单独生效。';
comment on column external_data.exo_event_coefficient.overlap_note is
  '为什么归这一组：人群/区间/口径三维度说明。';

grant select on external_data.exo_event_coefficient, external_data.exo_event_multiplier
  to public;
