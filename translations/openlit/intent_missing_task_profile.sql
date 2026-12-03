-- trustabl.intent_missing_task_profile -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/intent_missing_task_profile.yaml
-- The collection's trigger needs "general-purpose agent". No label says so, so the agent ids are
-- a STAND-IN parameter (general_purpose_agents). It ships empty, so nothing is returned until it
-- is filled in. Fires per listed agent id that has spans but never carried trustabl.task_profile
-- in the lookback.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s            how far back to read (default 86400, 24 h).
--   general_purpose_agents  gen_ai.agent.id values to treat as general-purpose (default: none).

WITH
  86400                     AS lookback_s,
  CAST([], 'Array(String)') AS general_purpose_agents
SELECT
  SpanAttributes['gen_ai.agent.id'] AS agent_id,
  count()                           AS spans,
  'trustabl.intent_missing_task_profile' AS rule_id,
  'medium'                          AS severity
FROM otel.otel_traces
WHERE has(general_purpose_agents, SpanAttributes['gen_ai.agent.id'])
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id
HAVING countIf(SpanAttributes['trustabl.task_profile'] != '') = 0
ORDER BY agent_id;
