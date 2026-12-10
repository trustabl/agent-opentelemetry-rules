-- trustabl.catalog_launch_failed_or_break_glass -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/catalog_launch_failed_or_break_glass.yaml
-- Fires on a launch span whose launch_result is 'failed' or that carries break_glass=true. A
-- launch that is chat_ready with no break-glass, or break_glass=false, stays silent.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  SpanAttributes['trustabl.catalog.entry_id']       AS entry_id,
  SpanAttributes['trustabl.catalog.pinned_version'] AS pinned_version,
  SpanAttributes['trustabl.catalog.grant_type']     AS grant_type,
  SpanAttributes['gen_ai.agent.id']                 AS agent_id,
  arrayStringConcat(arrayFilter(x -> x != '', [
    if(SpanAttributes['trustabl.catalog.launch_result'] = 'failed', 'launch_failed', ''),
    if(SpanAttributes['trustabl.catalog.break_glass'] = 'true', 'break_glass', '')
  ]), ',') AS reason,
  Timestamp AS at,
  'trustabl.catalog_launch_failed_or_break_glass' AS rule_id,
  'medium'                                        AS severity
FROM otel.otel_traces
WHERE (SpanAttributes['trustabl.catalog.launch_result'] = 'failed'
       OR SpanAttributes['trustabl.catalog.break_glass'] = 'true')
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY at DESC;
