-- trustabl.egress_tls_retry_unverified -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/egress_tls_retry_unverified.yaml
-- Reads the span attributes trustabl.egress.tls_downgrade and trustabl.egress.tls_verify
--   (agent-reliability-otel-labels, profile 1.4.0; written by mark_egress_tls on the client span
--   of a model or tool request), and the standard server.address and gen_ai.provider.name.
-- Fires once per span whose trustabl.egress.tls_downgrade is retry_unverified: a request was
--   retried with TLS verification turned off (the nanobot pattern, GHSA-mxwj-93g9-cc5r). Reports
--   the weakest posture on the span (off or not_tls), the host the request went to and the
--   provider.
-- Limits: only hosts that call mark_egress_tls are seen. The helper sets retry_unverified by
--   itself only when the span's posture so far is verified (full/custom_ca) and this call is off;
--   otherwise only when the caller marks it. The span keeps no call history: once an unverified
--   posture is recorded a later off is not a new downgrade, and a later not_tls is not detected.
--   egress_tls_unverified (shadow until OTL-029 adds trustabl.egress.credential) reports the same
--   spans and every other unverified one.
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
  'trustabl.egress_tls_retry_unverified' AS rule_id,
  'high'                                 AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.egress.tls_downgrade'] = 'retry_unverified'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY Timestamp DESC;
