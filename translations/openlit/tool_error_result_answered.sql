-- trustabl.tool_error_result_answered -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/tool_error_result_answered.yaml
-- Fires per run (trace) that ended with exit_reason = 'final_answer' and has an execute_tool tool
-- whose last failure (error.type set) is not followed by a later success of the same tool
-- (error.type unset). A tool that failed and later succeeded is resolved; another tool's success
-- does not resolve it. Later = later span start time; equal times are not later.
-- A run is a trace. The root invoke_agent span only exports when it ends, so a row means the run
-- has finished. Spans are matched by SpanName or gen_ai.operation.name.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String); an unset attribute reads as the empty string.
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 600, 10 min).

WITH
  600 AS lookback_s,
roots AS (
  SELECT TraceId, SpanAttributes['trustabl.run_id'] AS run_id
  FROM otel.otel_traces
  WHERE (SpanName = 'invoke_agent' OR SpanAttributes['gen_ai.operation.name'] = 'invoke_agent')
    AND SpanAttributes['trustabl.exit_reason'] = 'final_answer'
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
),
per_tool AS (
  SELECT
    TraceId,
    SpanAttributes['gen_ai.tool.name'] AS tool_name,
    maxIf(Timestamp, SpanAttributes['error.type'] != '') AS last_failed,
    maxIf(Timestamp, SpanAttributes['error.type'] = '')  AS last_ok,
    countIf(SpanAttributes['error.type'] != '')          AS failures,
    argMaxIf(SpanAttributes['error.type'], Timestamp, SpanAttributes['error.type'] != '') AS error_type
  FROM otel.otel_traces
  WHERE (SpanName = 'execute_tool' OR SpanAttributes['gen_ai.operation.name'] = 'execute_tool')
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
  GROUP BY TraceId, tool_name
  -- a failure exists and no success starts after the last failure (no success at all: last_ok is the epoch)
  HAVING failures > 0 AND last_ok <= last_failed
)
SELECT
  r.run_id,
  p.TraceId AS trace_id,
  groupArray(p.tool_name)  AS failed_tools,
  groupArray(p.error_type) AS error_types,
  sum(p.failures)          AS failures,
  'trustabl.tool_error_result_answered' AS rule_id,
  'medium'                              AS severity
FROM roots AS r
INNER JOIN per_tool AS p ON r.TraceId = p.TraceId
GROUP BY r.run_id, p.TraceId
ORDER BY trace_id;
