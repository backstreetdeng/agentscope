-- CHRONOS-007 / 系数唯一真值源收口（2026-11-26）
--
-- 背景：系数唯一真值源 = external_data.exo_event_coefficient / exo_event_multiplier，
--       当前生效版本由 forecast-engine/config/coefficient_source.json 的 active_version 指定。
-- 本文件把老表 external_data.policy_event_coefficient 降级为「只留政策事实引用」：
--   1) 系数相关列全部标记弃用（comment，不删列，保留历史可查）；
--   2) 政策事实（谁发的、何时生效、文号）仍由 external_data.policy_event 提供，
--      新增只读视图 policy_event_fact 暴露事实字段；
--   3) 删掉旧阅读路径 policy_event_feed（它把老表系数拼成 mult_base/bull/bear 给预测引擎，
--      是本次要切断的旁路来源）。预测侧现在只读自动导出的 data/events.csv。
--
-- 执行状态：待执行。2026-11-26 执行时 192.168.3.146:5432 不可达，SQL 已就绪，库恢复后直接跑。
-- 影响面：只改注释与视图，不动任何数据行；不碰 exo_* 真值源两张表。
-- 回滚：见文件末尾。

comment on table external_data.policy_event_coefficient is
  'DEPRECATED（2026-11-26）系数列已弃用，不再被任何读路径引用。系数的唯一真值源为 '
  'external_data.exo_event_coefficient / exo_event_multiplier（version = 当前生效版本）。'
  '本表仅保留 event_id 与政策事实的关联；政策事实见 external_data.policy_event。';

comment on column external_data.policy_event_coefficient.scenario is
  'DEPRECATED：情景系数已迁至 exo_event_multiplier.base/bull/bear，本列不再参与预测。';
comment on column external_data.policy_event_coefficient.layer is
  'DEPRECATED：作用层已由 exo_event_multiplier.scope 表达，本列不再参与预测。';
comment on column external_data.policy_event_coefficient.multiplier is
  'DEPRECATED：系数值唯一真值源为 exo_event_multiplier，禁止再从本列读数。';
comment on column external_data.policy_event_coefficient.strength_status is
  'DEPRECATED：可用性判定已由 exo_event_*.usable 表达，本列不再参与预测。';
comment on column external_data.policy_event_coefficient.basis is
  'DEPRECATED：依据文本已迁至 exo_event_multiplier.basis，本列仅作历史留档。';

comment on table external_data.policy_event is
  '政策事实主表（谁发的 / 何时生效 / 文号 / 来源 URL）。系数不在这里，'
  '系数唯一真值源为 external_data.exo_event_coefficient / exo_event_multiplier。';

-- 政策事实只读视图：只暴露事实字段，不含任何系数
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

comment on view external_data.policy_event_fact is
  '政策事实只读视图（谁发的 / 何时生效 / 文号 / 来源），不含系数；系数读 exo_* 真值源。';

-- 切断旧系数的读路径：feed 视图把老表 multiplier 拼成 mult_base/bull/bear 给预测引擎
drop view if exists external_data.policy_event_feed;

-- ---------------------------------------------------------------------------
-- 回滚（如需恢复旧视图）：
--   create or replace view external_data.policy_event_feed as
--   select e.event_id, e.powertrain_scope as scope,
--          to_char(e.effective_start, 'YYYY-MM') as date_start,
--          coalesce(to_char(e.effective_end, 'YYYY-MM'), '9999-12') as date_end,
--          max(c.multiplier) filter (where c.scenario = 'base') as mult_base,
--          max(c.multiplier) filter (where c.scenario = 'bull') as mult_bull,
--          max(c.multiplier) filter (where c.scenario = 'bear') as mult_bear,
--          e.url as evidence_url, e.tier, e.source_status, e.review_status
--   from external_data.policy_event e
--   join external_data.policy_event_coefficient c on c.event_id = e.event_id
--   where e.included_in_forecast and e.review_status = 'reviewed'
--     and e.effective_start is not null
--   group by e.event_id, e.powertrain_scope, e.effective_start, e.effective_end,
--            e.url, e.tier, e.source_status, e.review_status;
--   注释可用 comment on ... is null; 清除。
-- ---------------------------------------------------------------------------
