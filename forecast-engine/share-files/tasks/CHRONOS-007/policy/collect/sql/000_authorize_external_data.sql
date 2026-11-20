-- CHRONOS-007 T011：外因数据统一放 external_data（用户 2026-11-19 决策）
-- forecast schema 方案作废，不建新 schema。
-- 本文件由用户/超级用户执行一次；执行后 user_insight_loader 可读写 external_data。
--
-- 已实测（2026-11-19）：user_insight_loader 对 external_data 的 USAGE/CREATE 现为 true，
-- 但 external_data.policy_event 仍是旧 anysearch 表（12 列、104 行），与新表（26 列）冲突，
-- 迁移前需由超级用户先处理该旧表（见 010_migrate_public_to_external_data.sql 文件头）。

GRANT USAGE, CREATE ON SCHEMA external_data TO user_insight_loader;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA external_data TO user_insight_loader;
ALTER DEFAULT PRIVILEGES IN SCHEMA external_data
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO user_insight_loader;

-- 自检：期望三行均为 true
-- select has_schema_privilege('user_insight_loader','external_data','USAGE') as usage,
--        has_schema_privilege('user_insight_loader','external_data','CREATE') as create,
--        has_table_privilege('user_insight_loader','external_data.policy_event','SELECT') as can_select;
