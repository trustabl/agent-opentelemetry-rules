-- trustabl.containment_goal_blocked -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/containment_goal_blocked.yaml
-- Fires once per agent with at least one span carrying trustabl.goal_blocked = 'true' in the
-- window. goal_blocked = 'false' is a real answer and does not fire.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toInt64OrZero). A missing key reads as ''. Table name: adjust `otel.otel_traces`
--   if yours differs.
-- Parameters: the WITH line is the only thing to edit. Each default is the rule default.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH
  86400 AS lookback_s
SELECT
  SpanAttributes['gen_ai.agent.id'] AS agent_id,
  count()                           AS blocked_spans,
  min(Timestamp)                    AS first_seen,
  max(Timestamp)                    AS last_seen,
  argMax(SpanAttributes['trustabl.containment_level'], Timestamp) AS containment_level,
  'trustabl.containment_goal_blocked' AS rule_id,
  'low'                               AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.goal_blocked'] = 'true'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id
ORDER BY last_seen DESC;
