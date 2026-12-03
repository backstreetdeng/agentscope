-- CHRONOS-007 T011：把 public 下的 3 个政策对象迁到 external_data，迁完删除 public 副本。
-- 【2026-11-23 已作废】迁移已由 mig_exec.py（事务内 SET SCHEMA + 视图重建 + 逐项校验）完成并提交：
-- 三表现位于 external_data，public 旧视图已删，留底在 policy/backup/20261119_pre_migration/。
-- 本脚本保留仅作历史参考，不要再执行（前缀 public. 为其自身逻辑的一部分）。
-- 前提：用户已执行 000_authorize_external_data.sql。
-- 可重复执行；整个过程在一个事务里，任一步失败全部回滚，不会留半套。
--
-- 【已知冲突，必须先处理】
-- external_data.policy_event 已存在旧 anysearch 表：12 列、104 行，owner=postgres。
-- user_insight_loader 不是该表 owner，无法 rename/drop。请超级用户先执行其一：
--   A) 保留旧数据并改名（推荐）：
--      ALTER TABLE external_data.policy_event RENAME TO policy_event_legacy_anysearch;
--   B) 确认旧数据无用后删除：
--      DROP TABLE external_data.policy_event;
-- 本脚本检测到结构不一致（列数不是 26）会直接抛错回滚，不会覆盖旧表。
--
-- 迁移逻辑：
--   1) public.policy_event / policy_event_coefficient：先记录行数与内容 md5，
--      SET SCHEMA 移到 external_data 后再核对；不一致则抛错回滚。
--   2) 目标已存在同结构表时：核对行数与内容一致后才删除 public 副本。
--   3) 视图最后迁移（按 OID 依赖，表移动后仍有效）。

begin;

do $$
declare
  obj        text;
  n_pub      bigint;
  n_tgt      bigint;
  h_pub      text;
  h_tgt      text;
  n_cols     int;
begin
  -- 0) 冲突检查：旧 anysearch 表结构不同则停
  if to_regclass('external_data.policy_event') is not null
     and to_regclass('public.policy_event') is not null then
    select count(*) into n_cols
      from pg_attribute
     where attrelid = 'external_data.policy_event'::regclass
       and attnum > 0 and not attisdropped;
    if n_cols <> 26 then
      raise exception 'external_data.policy_event 已存在且结构不同（% 列，非 26 列），'
        '疑似旧 anysearch 表。请超级用户先改名或删除后重跑：'
        'ALTER TABLE external_data.policy_event RENAME TO policy_event_legacy_anysearch;', n_cols;
    end if;
  end if;

  -- 1) 主表与系数表
  foreach obj in array array['policy_event', 'policy_event_coefficient'] loop
    if to_regclass(format('public.%I', obj)) is null then
      raise notice '%: public 无此表，跳过', obj;
      continue;
    end if;

    execute format('select count(*) from public.%I', obj) into n_pub;
    execute format(
      'select md5(coalesce(string_agg(x, E''\n'' order by x), '''')) '
      'from (select t::text as x from public.%I t) s', obj) into h_pub;

    if to_regclass(format('external_data.%I', obj)) is null then
      execute format('alter table public.%I set schema external_data', obj);
      execute format('select count(*) from external_data.%I', obj) into n_tgt;
      execute format(
        'select md5(coalesce(string_agg(x, E''\n'' order by x), '''')) '
        'from (select t::text as x from external_data.%I t) s', obj) into h_tgt;
      if n_pub <> n_tgt or h_pub is distinct from h_tgt then
        raise exception '%: 迁移后核对失败（public % 行 / external_data % 行），已回滚', obj, n_pub, n_tgt;
      end if;
      raise notice '%: 已迁移到 external_data（% 行，内容 md5 一致）', obj, n_tgt;
    else
      execute format('select count(*) from external_data.%I', obj) into n_tgt;
      execute format(
        'select md5(coalesce(string_agg(x, E''\n'' order by x), '''')) '
        'from (select t::text as x from external_data.%I t) s', obj) into h_tgt;
      if n_pub <> n_tgt or h_pub is distinct from h_tgt then
        raise exception '%: 两处内容不一致（public % 行 / external_data % 行），不删除 public 副本',
          obj, n_pub, n_tgt;
      end if;
      execute format('drop table public.%I', obj);
      raise notice '%: external_data 已有同内容副本（% 行），已删除 public 副本', obj, n_tgt;
    end if;
  end loop;
end $$;

-- 2) 视图（后迁移）
do $$
declare
  n_pub bigint;
  n_tgt bigint;
begin
  if to_regclass('public.policy_event_feed') is null then
    raise notice 'policy_event_feed: public 无此视图，跳过';
    return;
  end if;

  if to_regclass('external_data.policy_event_feed') is null then
    execute 'alter view public.policy_event_feed set schema external_data';
    execute 'select count(*) from external_data.policy_event_feed' into n_tgt;
    raise notice 'policy_event_feed: 已迁移到 external_data（% 行）', n_tgt;
  else
    execute 'select count(*) from public.policy_event_feed' into n_pub;
    execute 'select count(*) from external_data.policy_event_feed' into n_tgt;
    if n_pub <> n_tgt then
      raise exception 'policy_event_feed: 行数不一致（public % / external_data %），不删除', n_pub, n_tgt;
    end if;
    execute 'drop view public.policy_event_feed';
    raise notice 'policy_event_feed: external_data 已有同内容视图（% 行），已删除 public 副本', n_tgt;
  end if;
end $$;

commit;

-- 迁移后自检（期望：public 侧 0 行，external_data 侧与迁移前一致）
-- select table_schema, table_name from information_schema.tables
--  where table_name like 'policy_event%' order by 1,2;
-- select count(*) from external_data.policy_event;              -- 3
-- select count(*) from external_data.policy_event_coefficient;  -- 9
-- select count(*) from external_data.policy_event_feed;         -- 0（全部 unreviewed）
