-- trustabl.collab_subagent_exceeds_parent -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/collab_subagent_exceeds_parent.yaml
-- The collection's trigger needs "exceeds parent limits". No label carries it, so the signal is a
-- STAND-IN constant (exceeds_parent_signal): 0 returns nothing, 1 reports every subagent span.
-- Do not set it to 1 in production; supply a real signal first.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s            how far back to read (default 86400, 24 h).
--   exceeds_parent_signal 0 = no signal available (default), 1 = treat every subagent as exceeding.

WITH
  86400 AS lookback_s,
  0     AS exceeds_parent_signal
SELECT
  SpanAttributes['gen_ai.agent.id']                 AS agent_id,
  anyLast(SpanAttributes['trustabl.collab.contract_id']) AS contract_id,
  anyLast(SpanAttributes['trustabl.collab.parent_contract_id']) AS parent_contract_id,
  count()                                           AS spans,
  'trustabl.collab_subagent_exceeds_parent'         AS rule_id,
  'high'                                            AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.subagent'] = 'true'
  AND exceeds_parent_signal = 1
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id
ORDER BY agent_id;
