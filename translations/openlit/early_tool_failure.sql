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
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   execute_tool span whose parent is also an execute_tool span is skipped (one call recorded by two
--   instrumentations; the outer span counts).
-- Evidence agent_ids: each span's own gen_ai.agent.id or, when it is empty, that of its nearest
--   ancestor (by ParentSpanId, up to 32 levels) that has one; OpenLIT 1.45.1 writes it on the
--   agent's invoke_agent span only.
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
spans AS (
  SELECT
    TraceId,
    SpanId,
    ParentSpanId,
    Timestamp,
    SpanAttributes,
    if(SpanAttributes['gen_ai.operation.name'] != '', SpanAttributes['gen_ai.operation.name'],
       splitByChar(' ', SpanName)[1]) AS op
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
  LIMIT 1 BY TraceId, SpanId
),
trees AS (
  SELECT
    TraceId,
    CAST((groupArray(SpanId), groupArray((ParentSpanId, SpanAttributes['gen_ai.agent.id']))),
         'Map(String, Tuple(String, String))') AS up,
    groupArrayIf(SpanId, op IN ('execute_tool')) AS same_type_span_ids
  FROM spans
  GROUP BY TraceId
),
roots AS (
  SELECT DISTINCT TraceId
  FROM spans
  WHERE ParentSpanId = ''
),
tools AS (
  SELECT
    s.TraceId AS TraceId,
    s.Timestamp AS Timestamp,
    s.SpanId AS SpanId,
    s.SpanAttributes['gen_ai.tool.name'] AS tool_name,
    s.SpanAttributes['error.type'] AS error_type,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('execute_tool')
    AND NOT has(t.same_type_span_ids, s.ParentSpanId)
    AND s.TraceId IN (SELECT TraceId FROM roots)
),
early AS (
  SELECT
    TraceId,
    arraySlice(arraySort(x -> (x.1, x.2),
      groupArray((Timestamp, SpanId, tool_name, error_type, agent_id))), 1, max_tool_calls) AS first_calls,
    count() AS tool_calls
  FROM tools
  GROUP BY TraceId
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
