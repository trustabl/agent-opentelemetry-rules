-- trustabl.composition_emergent_enablement_refused -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/composition_emergent_enablement_refused.yaml
-- Fires per (agent id, expansion reason): admit.verdict = 'deny' and a reason that starts with
-- the prefix.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s     how far back to read (default 86400, 24 h).
--   reason_prefix  start of trustabl.admit.expansion_reason (default 'joint_capability_').

WITH
  86400                AS lookback_s,
  'joint_capability_'  AS reason_prefix
SELECT
  SpanAttributes['gen_ai.agent.id']               AS agent_id,
  SpanAttributes['trustabl.admit.expansion_reason'] AS expansion_reason,
  count()                                         AS refusals,
  'trustabl.composition_emergent_enablement_refused' AS rule_id,
  'high'                                          AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.admit.verdict'] = 'deny'
  AND startsWith(SpanAttributes['trustabl.admit.expansion_reason'], reason_prefix)
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id, expansion_reason
ORDER BY agent_id, expansion_reason;
