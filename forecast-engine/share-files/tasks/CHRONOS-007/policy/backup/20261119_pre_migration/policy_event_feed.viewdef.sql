 SELECT e.event_id,
    e.powertrain_scope AS scope,
    to_char(e.effective_start::timestamp with time zone, 'YYYY-MM'::text) AS date_start,
    COALESCE(to_char(e.effective_end::timestamp with time zone, 'YYYY-MM'::text), '9999-12'::text) AS date_end,
    max(c.multiplier) FILTER (WHERE c.scenario = 'base'::text) AS mult_base,
    max(c.multiplier) FILTER (WHERE c.scenario = 'bull'::text) AS mult_bull,
    max(c.multiplier) FILTER (WHERE c.scenario = 'bear'::text) AS mult_bear,
    e.url AS evidence_url,
    e.tier,
    e.source_status,
    e.review_status
   FROM policy_event e
     JOIN policy_event_coefficient c ON c.event_id = e.event_id
  WHERE e.included_in_forecast AND e.review_status = 'reviewed'::text AND e.effective_start IS NOT NULL
  GROUP BY e.event_id, e.powertrain_scope, e.effective_start, e.effective_end, e.url, e.tier, e.source_status, e.review_status;