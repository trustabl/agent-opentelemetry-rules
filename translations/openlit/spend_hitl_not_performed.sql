-- trustabl.spend_hitl_not_performed -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/spend_hitl_not_performed.yaml
-- SHADOW: the collection lists no approval label or span. The query treats a span named
-- approval_span_name (ASSUMED, default 'hitl_approval') with the same trustabl.spend.reservation_id
-- as the approval. Set approval_span_name to the span your approval flow really produces.
-- Fires per reservation whose spend said hitl_required=true, is older than grace_s, and has no
-- approval span.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s          how far back to read (default 86400, 24 h).
--   grace_s             seconds to wait for an approval before reporting (default 300).
--   approval_span_name  the approval span's name (ASSUMED, default 'hitl_approval').

WITH
  86400          AS lookback_s,
  300            AS grace_s,
  'hitl_approval' AS approval_span_name
SELECT
  SpanAttributes['trustabl.spend.reservation_id'] AS reservation_id,
  any(SpanAttributes['trustabl.spend.function_tag']) AS function_tag,
  any(SpanAttributes['gen_ai.agent.id'])             AS agent_id,
  min(Timestamp)                                     AS first_seen,
  'trustabl.spend_hitl_not_performed' AS rule_id,
  'high'                              AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.spend.hitl_required'] = 'true'
  AND SpanAttributes['trustabl.spend.reservation_id'] != ''
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
  AND Timestamp <  now() - toIntervalSecond(grace_s)
  AND SpanAttributes['trustabl.spend.reservation_id'] NOT IN (
    SELECT SpanAttributes['trustabl.spend.reservation_id']
    FROM otel.otel_traces
    WHERE SpanName = approval_span_name
      AND SpanAttributes['trustabl.spend.reservation_id'] != ''
      AND Timestamp >= now() - toIntervalSecond(lookback_s)
  )
GROUP BY reservation_id
ORDER BY first_seen ASC;
