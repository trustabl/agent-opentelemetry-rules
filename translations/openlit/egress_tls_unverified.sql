-- trustabl.egress_tls_unverified -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/egress_tls_unverified.yaml
-- Reads the span attribute trustabl.egress.tls_verify (agent-reliability-otel-labels, profile
--   1.4.0; written by mark_egress_tls on the client span of a model or tool request), and the
--   standard server.address and gen_ai.provider.name.
-- Fires once per span whose trustabl.egress.tls_verify is off (certificate not checked) or
--   not_tls (plain HTTP). full and custom_ca stay silent. Reports the posture, the host the
--   request went to and the provider, the rule's evidence. A downgraded retry fires here and in
--   egress_tls_retry_unverified.
-- SHADOW: an unverified connection is clearly a finding only when a credential rode on it, and no
--   label says so yet. Without it, a local model server on http://localhost is reported too. Keep
--   it record-only until OTL-029 adds trustabl.egress.credential; the rule then becomes active,
--   joined to that label.
-- Limits: only hosts that call mark_egress_tls are seen. Repeat calls on one span keep the
--   weakest posture, so a row cannot say how many calls on the span were unverified.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String); a missing server.address or gen_ai.provider.name
--   comes back empty. Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  TraceId,
  SpanId,
  SpanName,
  SpanAttributes['trustabl.egress.tls_verify'] AS tls_verify,
  SpanAttributes['server.address']             AS server_address,
  SpanAttributes['gen_ai.provider.name']       AS provider,
  'trustabl.egress_tls_unverified' AS rule_id,
  'medium'                         AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.egress.tls_verify'] IN ('off', 'not_tls')
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY Timestamp DESC;
