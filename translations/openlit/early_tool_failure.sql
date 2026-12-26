-- trustabl.early_tool_failure -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/early_tool_failure.yaml
-- Standard OpenTelemetry names: error.type, gen_ai.tool.name, gen_ai.operation.name, and for the
--   evidence gen_ai.agent.id. No trustabl.* label.
-- Fires per finished run: a trace with a root span (ParentSpanId = '') that started inside the
-- lookback, in which at least one of the first max_tool_calls execute_tool spans (by start time,
-- then span id) failed (error.type set). The root span exports when the run ends, and starting
-- inside the lookback means every tool call of the run is inside it too, so "first" is certain.
-- Each evaluation re-reads the window: dedupe by trace_id.
-- Tool spans are matched by gen_ai.operation.name or, when it is empty, by SpanName (first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s      how far back to read (default 600, 10 min).
--   max_tool_calls  how many of the run's first tool calls are judged (default 2).

WITH
  600 AS lookback_s,
  2 AS max_tool_calls,
roots AS (
  SELECT DISTINCT TraceId
  FROM otel.otel_traces
  WHERE ParentSpanId = ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
),
tools AS (
  SELECT
    TraceId,
    arraySort(x -> (x.1, x.2),
      groupArray((Timestamp, SpanId, SpanAttributes['gen_ai.tool.name'],
                  SpanAttributes['error.type'], SpanAttributes['gen_ai.agent.id']))) AS calls
  FROM otel.otel_traces
  WHERE (SpanAttributes['gen_ai.operation.name'] = 'execute_tool'
         OR (SpanAttributes['gen_ai.operation.name'] = ''
             AND splitByChar(' ', SpanName)[1] = 'execute_tool'))
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
    AND TraceId IN (SELECT TraceId FROM roots)
  GROUP BY TraceId
),
early AS (
  SELECT
    TraceId,
    arraySlice(calls, 1, max_tool_calls) AS first_calls,
    length(calls) AS tool_calls
  FROM tools
)
SELECT
  TraceId                                                   AS trace_id,
  arrayFirstIndex(x -> x.4 != '', first_calls)              AS first_failed_position,
  arrayMap(x -> x.3, first_calls)                           AS first_tools,
  arrayMap(x -> x.4, arrayFilter(x -> x.4 != '', first_calls)) AS error_types,
  arraySort(arrayDistinct(arrayFilter(a -> a != '', arrayMap(x -> x.5, first_calls)))) AS agent_ids,
  tool_calls,
  'trustabl.early_tool_failure'                             AS rule_id,
  'medium'                                                  AS severity
FROM early
WHERE arrayExists(x -> x.4 != '', first_calls)
ORDER BY trace_id;
