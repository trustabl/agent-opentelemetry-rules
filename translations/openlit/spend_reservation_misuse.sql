-- trustabl.spend_reservation_misuse -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/spend_reservation_misuse.yaml
-- Fires per reservation_id for either reason:
--   multiple_agents       the token is on spans of more than one gen_ai.agent.id.
--   spend_after_residual  a span with the reservation_id (and not itself returning a residual)
--                         comes after the span that returned the residual.
-- Not detected: a second use by the same agent with no residual sweep; no label marks a settlement.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  reservation_id,
  multiIf(agents > 1 AND uses_after_residual > 0, 'multiple_agents,spend_after_residual',
          agents > 1, 'multiple_agents', 'spend_after_residual') AS reason,
  agents,
  uses_after_residual,
  'trustabl.spend_reservation_misuse' AS rule_id,
  'critical'                          AS severity
FROM (
  SELECT
    reservation_id,
    uniqExactIf(agent_id, agent_id != '') AS agents,
    countIf(has_residual AND NOT is_residual AND Timestamp > residual_at) AS uses_after_residual
  FROM (
    SELECT
      SpanAttributes['trustabl.spend.reservation_id'] AS reservation_id,
      SpanAttributes['gen_ai.agent.id']               AS agent_id,
      SpanAttributes['trustabl.spend.residual_returned'] != '' AS is_residual,
      Timestamp,
      -- When the residual went back, per reservation (first such span).
      minIf(Timestamp, SpanAttributes['trustabl.spend.residual_returned'] != '')
        OVER (PARTITION BY SpanAttributes['trustabl.spend.reservation_id']) AS residual_at,
      countIf(SpanAttributes['trustabl.spend.residual_returned'] != '')
        OVER (PARTITION BY SpanAttributes['trustabl.spend.reservation_id']) > 0 AS has_residual
    FROM otel.otel_traces
    WHERE SpanAttributes['trustabl.spend.reservation_id'] != ''
      AND Timestamp >= now() - toIntervalSecond(lookback_s)
  )
  GROUP BY reservation_id
)
WHERE agents > 1 OR uses_after_residual > 0
ORDER BY reservation_id;
