== 1. 事务内迁移 ==
- 主表、系数表 SET SCHEMA 完成
- external_data.policy_event_feed 视图已重建

== 2. 行数与指纹 ==
- external_data.policy_event: 3 行, md5=bbb9cb9577bdc1977ba75b662a274bba
- external_data.policy_event_coefficient: 9 行, md5=92093c0f824bcd99575fa057be04fc5d
- external_data.policy_event_feed: 0 行（迁移前同为 0，全部 unreviewed）

== 3. 索引 / 约束逐项比对（对照迁移前留底）==
- 索引：期望 2，实际 2，完全一致=True
- 约束：期望 24，实际 24，完全一致=True

== 4. CHECK 约束回归（7 类非法行，逐条 savepoint 回滚）==
- PASS L1 缺文号：new row for relation "policy_event" violates check constraint "policy_event_l1_doc_no"
- PASS 结束早于开始：new row for relation "policy_event" violates check constraint "policy_event_window"
- PASS 全国带行政区划：new row for relation "policy_event" violates check constraint "policy_event_geo"
- PASS 限车型无说明：new row for relation "policy_event" violates check constraint "policy_event_vehicle"
- PASS 已评审无评审人：new row for relation "policy_event" violates check constraint "policy_event_reviewed"
- PASS 无结束月却标 explicit_date：new row for relation "policy_event" violates check constraint "policy_event_end_rule"
- PASS 空乘数配 assumed：new row for relation "policy_event_coefficient" violates check constraint "policy_event_coefficient_strength"
- 回归合计：7/7 拦截

== 5. feed 视图逐行比对（临时置为 reviewed，比对后回滚）==
- 旧视图 1 行，新视图 1 行，逐行一致=True

== 6. 视图定义语义比对（去 schema 前缀与空白）==
- 与迁移前定义一致=True

== 7. 读账号授权 ==
- 已 GRANT SELECT 给 vectordb

提交完成。
