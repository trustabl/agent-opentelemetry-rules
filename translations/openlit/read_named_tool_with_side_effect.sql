-- trustabl.read_named_tool_with_side_effect -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/read_named_tool_with_side_effect.yaml
-- Fires per execute_tool span whose gen_ai.tool.name starts with a read verb and whose
-- trustabl.tool.side_effect is 'write' or 'irreversible'. The prefix test is case sensitive and
-- on the start of the name only.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String); an unset attribute reads as the empty string.
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s     how far back to read (default 86400, 24 h).
--   read_prefixes  name prefixes treated as read verbs.

WITH
  86400 AS lookback_s,
  ['get_', 'list_', 'read_', 'search_', 'fetch_', 'describe_'] AS read_prefixes
SELECT
  TraceId                                       AS trace_id,
  SpanId                                        AS span_id,
  SpanAttributes['trustabl.run_id']             AS run_id,
  SpanAttributes['gen_ai.tool.name']            AS tool_name,
  SpanAttributes['trustabl.tool.side_effect']   AS side_effect,
  'trustabl.read_named_tool_with_side_effect'   AS rule_id,
  'medium'                                      AS severity
FROM otel.otel_traces
WHERE (SpanName = 'execute_tool' OR SpanAttributes['gen_ai.operation.name'] = 'execute_tool')
  AND SpanAttributes['trustabl.tool.side_effect'] IN ('write', 'irreversible')
  AND arrayExists(p -> startsWith(SpanAttributes['gen_ai.tool.name'], p), read_prefixes)
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY trace_id, span_id;
