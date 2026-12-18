-- trustabl.usage_breakdown_exceeds_total -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/usage_breakdown_exceeds_total.yaml
-- Standard OpenTelemetry names only: gen_ai.usage.input_tokens, gen_ai.usage.cache_read.input_tokens,
--   gen_ai.usage.cache_write.input_tokens (openlit PR #1754, commit 411d40b9; the convention says
--   the two cache counts SHOULD be included in input_tokens). No trustabl.* key.
-- Fires on a span where cache_read + cache_write is greater than input_tokens: a subset larger than
-- its total, so input_tokens does not include the cached part and token or cost totals undercount.
-- Judged only when input_tokens is present and numeric and at least one cache count is present and
-- numeric; a cache count that is absent or not a number counts as zero. Equal is not a hit.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   SpanAttributes is Map(String, String); the counts are read with toFloat64OrNull.
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 600, 10 min).

WITH
  600 AS lookback_s,
counts AS (
  SELECT
    TraceId, SpanId, SpanName,
    toFloat64OrNull(SpanAttributes['gen_ai.usage.input_tokens'])             AS input_tokens,
    toFloat64OrNull(SpanAttributes['gen_ai.usage.cache_read.input_tokens'])  AS cache_read,
    toFloat64OrNull(SpanAttributes['gen_ai.usage.cache_write.input_tokens']) AS cache_write
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
    AND SpanAttributes['gen_ai.usage.input_tokens'] != ''
)
SELECT
  TraceId,
  SpanId,
  SpanName,
  input_tokens,
  cache_read,
  cache_write,
  'trustabl.usage_breakdown_exceeds_total' AS rule_id,
  'low'                                    AS severity
FROM counts
WHERE input_tokens IS NOT NULL
  AND (cache_read IS NOT NULL OR cache_write IS NOT NULL)
  AND ifNull(cache_read, 0) + ifNull(cache_write, 0) > input_tokens
ORDER BY TraceId, SpanId;
