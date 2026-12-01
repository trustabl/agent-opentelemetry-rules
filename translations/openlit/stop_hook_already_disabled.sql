-- trustabl.stop_hook_already_disabled -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/stop_hook_already_disabled.yaml
-- SHADOW: reads trustabl.stop.pep_reason, a proposed label that is not in the attribute spec.
-- Fires on every stop span where a PEP reported reason already_disabled: the hooks were off
-- before the stop, so the stop had nothing to deny. Reported as its own condition, not folded
-- into stop_incomplete (which also fires on the same PEP, being failed or pending).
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
--   lookback_s  how far back to read (default 86400, 24 h).

WITH
  86400 AS lookback_s
SELECT
  SpanAttributes['trustabl.stop.command_id']                AS command_id,
  SpanAttributes['trustabl.pep']                            AS pep,
  SpanAttributes['gen_ai.agent.id']                         AS agent_id,
  SpanAttributes['trustabl.stop.pep_status']                AS status,
  Timestamp,
  'trustabl.stop_hook_already_disabled' AS rule_id,
  'high'                                AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.stop.pep_reason'] = 'already_disabled'
  AND SpanAttributes['trustabl.stop.command_id'] != ''
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY Timestamp DESC;
