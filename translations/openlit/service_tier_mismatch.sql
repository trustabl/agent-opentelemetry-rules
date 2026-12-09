-- trustabl.service_tier_mismatch -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/service_tier_mismatch.yaml
-- Fires per inference span where gen_ai.request.service_tier and gen_ai.response.service_tier are
-- both set, the request tier is not in skip_request_tiers (default 'auto') and the two differ.
-- Values are compared as sent, case sensitive. The span is not matched by operation name: only
-- inference spans carry these attributes.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String); an unset attribute reads as the empty string.
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s          how far back to read (default 86400, 24 h).
--   skip_request_tiers  request tiers whose served tier may legitimately differ.

WITH
  86400    AS lookback_s,
  ['auto'] AS skip_request_tiers
SELECT
  TraceId                                       AS trace_id,
  SpanId                                        AS span_id,
  SpanAttributes['gen_ai.request.model']        AS model,
  SpanAttributes['gen_ai.provider.name']        AS provider,
  SpanAttributes['gen_ai.request.service_tier']  AS request_tier,
  SpanAttributes['gen_ai.response.service_tier'] AS response_tier,
  'trustabl.service_tier_mismatch'              AS rule_id,
  'low'                                         AS severity
FROM otel.otel_traces
WHERE SpanAttributes['gen_ai.request.service_tier'] != ''
  AND SpanAttributes['gen_ai.response.service_tier'] != ''
  AND SpanAttributes['gen_ai.response.service_tier'] != SpanAttributes['gen_ai.request.service_tier']
  AND NOT has(skip_request_tiers, SpanAttributes['gen_ai.request.service_tier'])
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY trace_id, span_id;
