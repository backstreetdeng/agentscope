# 迁移前留底 2026-11-19

## 行数 / 行指纹
- public.policy_event: 3 行, md5=bbb9cb9577bdc1977ba75b662a274bba
- public.policy_event_coefficient: 9 行, md5=92093c0f824bcd99575fa057be04fc5d
- public.policy_event_feed: 0 行, md5=d41d8cd98f00b204e9800998ecf8427e
- external_data.policy_event: 104 行, md5=dcff3ba2c66ec6baf9c8765af612641b

## 数据导出
- public.policy_event -> policy_event.csv (2051 bytes)
- public.policy_event_coefficient -> policy_event_coefficient.csv (1103 bytes)
- public.policy_event_feed -> policy_event_feed.csv (111 bytes)
- external_data.policy_event -> external_data_policy_event_legacy.csv (43315 bytes)

## 列定义
### public.policy_event
- event_id text NOT NULL
- tier text NOT NULL
- title text NOT NULL
- doc_no text NULL
- issuer text NOT NULL
- publish_date date NOT NULL
- url text NOT NULL
- geo_level text NOT NULL
- geo_codes text[] NOT NULL
- powertrain_scope text NOT NULL
- vehicle_limited boolean NOT NULL
- vehicle_note text NULL
- direction text NOT NULL
- effective_start date NULL
- start_rule text NOT NULL
- effective_end date NULL
- end_rule text NOT NULL
- included_in_forecast boolean NOT NULL
- source_status text NOT NULL
- review_status text NOT NULL
- reviewed_by text NULL
- reviewed_at timestamp with time zone NULL
- last_verified date NULL
- note text NULL
- created_at timestamp with time zone NOT NULL
- updated_at timestamp with time zone NOT NULL
### public.policy_event_coefficient
- event_id text NOT NULL
- scenario text NOT NULL
- layer text NOT NULL
- multiplier numeric NULL
- strength_status text NOT NULL
- basis text NULL
- updated_at timestamp with time zone NOT NULL
### public.policy_event_feed
- event_id text NULL
- scope text NULL
- date_start text NULL
- date_end text NULL
- mult_base numeric NULL
- mult_bull numeric NULL
- mult_bear numeric NULL
- evidence_url text NULL
- tier text NULL
- source_status text NULL
- review_status text NULL

## 索引 / 约束
- INDEX public.policy_event policy_event_pkey: CREATE UNIQUE INDEX policy_event_pkey ON public.policy_event USING btree (event_id)
- INDEX public.policy_event_coefficient policy_event_coefficient_pkey: CREATE UNIQUE INDEX policy_event_coefficient_pkey ON public.policy_event_coefficient USING btree (event_id, scenario)
- CONSTRAINT public.policy_event policy_event_direction_check [c]: CHECK ((direction = ANY (ARRAY['positive'::text, 'negative'::text, 'neutral'::text, 'mixed'::text])))
- CONSTRAINT public.policy_event policy_event_end_rule [c]: CHECK (((effective_end IS NOT NULL) OR (end_rule = 'open_ended'::text)))
- CONSTRAINT public.policy_event policy_event_end_rule_check [c]: CHECK ((end_rule = ANY (ARRAY['explicit_date'::text, 'open_ended'::text, 'derived'::text])))
- CONSTRAINT public.policy_event policy_event_geo [c]: CHECK ((((geo_level = 'national'::text) AND (cardinality(geo_codes) = 0)) OR ((geo_level <> 'national'::text) AND (cardinality(geo_codes) > 0))))
- CONSTRAINT public.policy_event policy_event_geo_level_check [c]: CHECK ((geo_level = ANY (ARRAY['national'::text, 'province'::text, 'city'::text])))
- CONSTRAINT public.policy_event policy_event_l1_doc_no [c]: CHECK (((tier <> 'L1'::text) OR (doc_no IS NOT NULL)))
- CONSTRAINT public.policy_event policy_event_pkey [p]: PRIMARY KEY (event_id)
- CONSTRAINT public.policy_event policy_event_powertrain_scope_check [c]: CHECK ((powertrain_scope = ANY (ARRAY['all'::text, 'nev'::text, 'bev'::text, 'phev'::text, 'hev'::text, 'ice'::text])))
- CONSTRAINT public.policy_event policy_event_review_status_check [c]: CHECK ((review_status = ANY (ARRAY['unreviewed'::text, 'reviewed'::text, 'rejected'::text])))
- CONSTRAINT public.policy_event policy_event_reviewed [c]: CHECK (((review_status <> 'reviewed'::text) OR ((reviewed_by IS NOT NULL) AND (reviewed_at IS NOT NULL))))
- CONSTRAINT public.policy_event policy_event_source_status_check [c]: CHECK ((source_status = ANY (ARRAY['official_text'::text, 'official_derived'::text, 'scenario_assumption'::text])))
- CONSTRAINT public.policy_event policy_event_start_rule [c]: CHECK (((effective_start IS NOT NULL) OR (start_rule = 'from_publish'::text)))
- CONSTRAINT public.policy_event policy_event_start_rule_check [c]: CHECK ((start_rule = ANY (ARRAY['explicit_date'::text, 'from_publish'::text, 'derived'::text])))
- CONSTRAINT public.policy_event policy_event_tier_check [c]: CHECK ((tier = ANY (ARRAY['L1'::text, 'L2'::text, 'L3'::text, 'L4'::text])))
- CONSTRAINT public.policy_event policy_event_url_check [c]: CHECK ((url ~ '^https?://'::text))
- CONSTRAINT public.policy_event policy_event_vehicle [c]: CHECK (((NOT vehicle_limited) OR (vehicle_note IS NOT NULL)))
- CONSTRAINT public.policy_event policy_event_window [c]: CHECK (((effective_end IS NULL) OR (effective_start IS NULL) OR (effective_end >= effective_start)))
- CONSTRAINT public.policy_event_coefficient policy_event_coefficient_event_id_fkey [f]: FOREIGN KEY (event_id) REFERENCES policy_event(event_id) ON DELETE CASCADE
- CONSTRAINT public.policy_event_coefficient policy_event_coefficient_layer_check [c]: CHECK ((layer = 'powertrain'::text))
- CONSTRAINT public.policy_event_coefficient policy_event_coefficient_multiplier_check [c]: CHECK (((multiplier IS NULL) OR ((multiplier > (0)::numeric) AND (multiplier <= (3)::numeric))))
- CONSTRAINT public.policy_event_coefficient policy_event_coefficient_pkey [p]: PRIMARY KEY (event_id, scenario)
- CONSTRAINT public.policy_event_coefficient policy_event_coefficient_scenario_check [c]: CHECK ((scenario = ANY (ARRAY['base'::text, 'bull'::text, 'bear'::text])))
- CONSTRAINT public.policy_event_coefficient policy_event_coefficient_strength [c]: CHECK (((multiplier IS NULL) = (strength_status = 'unset'::text)))
- CONSTRAINT public.policy_event_coefficient policy_event_coefficient_strength_status_check [c]: CHECK ((strength_status = ANY (ARRAY['unset'::text, 'assumed'::text, 'estimated'::text])))

## 视图定义原文
已写入 policy_event_feed.viewdef.sql（883 字符）

## 依赖（引用这三张对象的视图/规则）
- public.policy_event_feed (relkind=v)

## 属主 / 权限
- external_data.policy_event kind=r owner=postgres
- public.policy_event kind=r owner=user_insight_loader
- public.policy_event_coefficient kind=r owner=user_insight_loader
- public.policy_event_coefficient_pkey kind=i owner=user_insight_loader
- public.policy_event_feed kind=v owner=user_insight_loader
- public.policy_event_pkey kind=i owner=user_insight_loader
