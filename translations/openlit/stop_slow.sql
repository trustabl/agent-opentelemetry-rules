-- trustabl.stop_slow -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/stop_slow.yaml
-- SHADOW: reads trustabl.stop.duration_s, a proposed label that is not in the attribute spec.
-- Fires on a stop span whose duration_s (seconds, decimal) is above a threshold. A span with
-- trustabl.pep is one PEP's time to stop (threshold pep_max_s); a span with a command id and no
-- trustabl.pep is the overall time (threshold overall_max_s). A span with no duration_s is
-- unknown, not slow, and is skipped.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as
--   text (cast with toFloat64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Stop Everywhere data model: one span (or span event flattened to a span) per stop command and
--   per PEP result, carrying trustabl.stop.command_id and, on a PEP result, trustabl.pep and
--   trustabl.stop.pep_status. The stopped agent is gen_ai.agent.id. A PEP that was pending and
--   later acks is a NEW span; every query reads the LATEST status per command, PEP and agent.
-- Parameters: the WITH line below is the only thing to edit. Each default is the rule default.
--   lookback_s     how far back to read (default 86400, 24 h).
--   pep_max_s      per-PEP time to stop, seconds (default 10).
--   overall_max_s  overall time to stop, seconds (default 30).

WITH
  86400 AS lookback_s,
  10    AS pep_max_s,
  30    AS overall_max_s
SELECT
  SpanAttributes['trustabl.stop.command_id'] AS command_id,
  SpanAttributes['trustabl.pep']             AS pep,
  SpanAttributes['gen_ai.agent.id']          AS agent_id,
  if(pep = '', 'overall', 'pep')             AS measured,
  toFloat64OrZero(SpanAttributes['trustabl.stop.duration_s']) AS duration_s,
  if(pep = '', overall_max_s, pep_max_s)     AS threshold_s,
  'trustabl.stop_slow' AS rule_id,
  'medium'             AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.stop.duration_s'] != ''
  AND SpanAttributes['trustabl.stop.command_id'] != ''
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
  AND toFloat64OrZero(SpanAttributes['trustabl.stop.duration_s']) > if(pep = '', overall_max_s, pep_max_s)
ORDER BY duration_s DESC;
