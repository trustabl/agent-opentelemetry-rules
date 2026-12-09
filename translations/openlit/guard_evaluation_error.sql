-- trustabl.guard_evaluation_error -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/guard_evaluation_error.yaml
-- Names are OpenLIT's own: the span event `guard.evaluation` and its attributes guard.name,
--   guard.action, guard.phase, guard.classification (openlit sdk/python/src/openlit/guard/
--   _pipeline.py at commit 340f2391). No trustabl.* key.
-- Fires once per guard.evaluation event whose guard.classification = 'guard_error': a deny guard
--   raised while evaluating and the pipeline turned it into a fail-closed deny. Reports the guard's
--   name, action and phase.
-- Limits: fail-open redact/warn guard errors are recorded as allow with no classification, so they
--   are not seen (the static rule from batch 11 covers that side). With guard_fail_open off the
--   error is re-raised and no event is written.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`). Span events are the parallel arrays Events.Name / Events.Attributes.
-- Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  TraceId,
  SpanId,
  SpanName,
  `Events.Attributes`[i]['guard.name']   AS guard_name,
  `Events.Attributes`[i]['guard.action'] AS guard_action,
  `Events.Attributes`[i]['guard.phase']  AS guard_phase,
  'trustabl.guard_evaluation_error' AS rule_id,
  'medium'                          AS severity
FROM otel.otel_traces
ARRAY JOIN arrayEnumerate(`Events.Name`) AS i
WHERE `Events.Name`[i] = 'guard.evaluation'
  AND `Events.Attributes`[i]['guard.classification'] = 'guard_error'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY Timestamp DESC;
