-- trustabl.identity_child_wider_than_parent -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/identity_child_wider_than_parent.yaml
-- Fires per agent id that has a span with trustabl.identity.child_within_parent = 'false'.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  SpanAttributes['gen_ai.agent.id']                          AS agent_id,
  anyLast(SpanAttributes['trustabl.identity.delegator_id'])  AS delegator_id,
  anyLast(SpanAttributes['trustabl.identity.binding_kind'])  AS binding_kind,
  count()                                                    AS spans,
  'trustabl.identity_child_wider_than_parent'                AS rule_id,
  'high'                                                     AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.identity.child_within_parent'] = 'false'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id
ORDER BY agent_id;
