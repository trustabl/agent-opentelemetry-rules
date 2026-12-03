-- trustabl.handshake_threshold_without_employment_check -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/handshake_threshold_without_employment_check.yaml
-- Fires per attestation jti that has a span with handoff.mode = 'threshold' and a confirmation
-- (any span carrying trustabl.confirmation.hitl, true or false), and no span named
-- employment_ok_span_name for the same jti earlier than the first confirmation.
-- SHADOW: the collection lists no label or span for the employment check. The span name
-- (employment_ok_span_name, assumed 'employment_check') and the join on the jti are ASSUMPTIONS.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true'. Table name: adjust
--   `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s               how far back to read (default 86400, 24 h).
--   employment_ok_span_name  span that records a passed employment check (default 'employment_check').

WITH
  86400              AS lookback_s,
  'employment_check' AS employment_ok_span_name
SELECT
  SpanAttributes['trustabl.attestation.jti'] AS jti,
  any(SpanAttributes['gen_ai.agent.id'])      AS agent_id,
  minIf(Timestamp, SpanAttributes['trustabl.confirmation.hitl'] != '') AS first_confirmation,
  countIf(SpanName = employment_ok_span_name)                          AS employment_checks,
  minIf(Timestamp, SpanName = employment_ok_span_name)                 AS first_employment_check,
  'trustabl.handshake_threshold_without_employment_check' AS rule_id,
  'high'                                                  AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.attestation.jti'] != ''
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY jti
HAVING countIf(SpanAttributes['trustabl.handoff.mode'] = 'threshold') > 0
   AND countIf(SpanAttributes['trustabl.confirmation.hitl'] != '') > 0
   AND (employment_checks = 0 OR first_employment_check > first_confirmation)
ORDER BY first_confirmation ASC;
