-- trustabl.credential_in_span_attributes -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/credential_in_span_attributes.yaml
-- Sources: CVE-2026-85273 / GHSA-h8xp-g5cq-35xw and CVE-2026-85276 / GHSA-xwg7-7579-vg67
--   (Braintrust copied call credentials into span metadata).
-- Standard names only, none of them a trustabl.* key: the query reads every attribute of the span
--   (SpanAttributes) and every attribute of every span event (Events.Attributes) and tests the VALUE.
-- One row per span attribute or event attribute whose value matches a known credential format:
--   location        'span', or the event's name when the value sat on an event
--   attribute_key   the attribute's key
--   kind            anthropic, openai, aws, github, slack, bearer or google (first match wins)
-- The row NEVER carries the value: the value is read only inside match(), and the output lists no
--   attribute map. Do not add one.
-- url.full and server.address are skipped (skip_fields): credential_in_span_identity reads them.
--   The span name is not read here either, so the two rules never report the same value.
-- Matching is a substring match, so a key inside a JSON string or a header map is found. Formats,
--   not liveness: a revoked key, a fixture or a documentation example (AKIAIOSFODNN7EXAMPLE) fires.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s   how far back to read (default 600, 10 min).
--   *_re         one RE2 expression per kind (RE2 has no lookahead); add a kind by adding an alias,
--                a line in the multiIf below, and nothing else.
--   skip_fields  attribute keys that are not read.
-- ClickHouse 24.4 features used (all old): WITH aliases, ARRAY JOIN (parallel, over mapKeys and
--   mapValues), UNION ALL, match(), multiIf, has(), toIntervalSecond. No lookahead, no table
--   function, no feature newer than 21.x.
-- Cost: every attribute value of every span in the window is matched; keep lookback_s small.

WITH
  600 AS lookback_s,
  ['url.full', 'server.address'] AS skip_fields,
  'sk-ant-[A-Za-z0-9_-]{20,}'                                  AS anthropic_re,
  '\\bsk-proj-[A-Za-z0-9_-]{20,}|\\bsk-[A-Za-z0-9]{32,}'       AS openai_re,
  '\\b(?:AKIA|ASIA)[A-Z0-9]{16}\\b'                            AS aws_re,
  '\\bghp_[A-Za-z0-9]{36}\\b|\\bgithub_pat_[A-Za-z0-9_]{22,}'  AS github_re,
  '\\bxox[bp]-[A-Za-z0-9-]{10,}'                               AS slack_re,
  '(?i:\\bbearer)[ \\t]+[A-Za-z0-9._~+/=-]{20,}'               AS bearer_re,
  '\\bAIza[0-9A-Za-z_-]{35}'                                   AS google_re,
attrs AS (
  SELECT TraceId, SpanId, 'span' AS location, k AS attribute_key, val
  FROM otel.otel_traces
  ARRAY JOIN mapKeys(SpanAttributes) AS k, mapValues(SpanAttributes) AS val
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
  UNION ALL
  SELECT TraceId, SpanId, ev_name AS location, k AS attribute_key, val
  FROM otel.otel_traces
  ARRAY JOIN `Events.Name` AS ev_name, `Events.Attributes` AS ev_attrs
  ARRAY JOIN mapKeys(ev_attrs) AS k, mapValues(ev_attrs) AS val
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
)
SELECT
  TraceId,
  SpanId,
  location,
  attribute_key,
  multiIf(
    match(val, anthropic_re), 'anthropic',
    match(val, openai_re),    'openai',
    match(val, aws_re),       'aws',
    match(val, github_re),    'github',
    match(val, slack_re),     'slack',
    match(val, bearer_re),    'bearer',
    match(val, google_re),    'google',
    ''
  ) AS kind,
  'trustabl.credential_in_span_attributes' AS rule_id,
  'high'                                   AS severity
FROM attrs
WHERE NOT has(skip_fields, attribute_key)
  AND kind != ''
ORDER BY TraceId, SpanId, location, attribute_key;
