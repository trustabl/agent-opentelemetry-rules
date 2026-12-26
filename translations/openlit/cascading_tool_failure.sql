-- trustabl.cascading_tool_failure -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/cascading_tool_failure.yaml
-- Standard OpenTelemetry names: error.type, gen_ai.tool.name, gen_ai.operation.name, and for the
--   evidence gen_ai.agent.id. No trustabl.* label.
-- Fires per run (trace) whose execute_tool spans, ordered by start time (then span id), end in a
-- streak of at least min_failures failed calls (error.type set) spanning at least
-- min_distinct_tools tool names. The streak is everything after the last successful call
-- (error.type empty), so a run that recovered is silent.
-- A run still going is judged on the calls so far; each evaluation re-reads the window: dedupe by
-- trace_id.
-- Spans are matched by gen_ai.operation.name or, when it is empty, by SpanName (the name's first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s          how far back to read (default 600, 10 min).
--   min_failures        failed calls in the trailing streak needed to fire (default 3).
--   min_distinct_tools  distinct tool names in the streak needed to fire (default 2).

WITH
  600 AS lookback_s,
  3 AS min_failures,
  2 AS min_distinct_tools,
tools AS (
  SELECT
    TraceId,
    groupArray((Timestamp, SpanId, SpanAttributes['gen_ai.tool.name'],
                SpanAttributes['error.type'], SpanAttributes['gen_ai.agent.id'])) AS raw
  FROM otel.otel_traces
  WHERE (SpanAttributes['gen_ai.operation.name'] = 'execute_tool'
         OR (SpanAttributes['gen_ai.operation.name'] = ''
             AND splitByChar(' ', SpanName)[1] = 'execute_tool'))
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
  GROUP BY TraceId
),
ordered AS (
  SELECT
    TraceId,
    arraySort(x -> (x.1, x.2), raw) AS calls,
    arrayLastIndex(x -> x.4 = '', calls) AS last_ok_index
  FROM tools
),
streaks AS (
  SELECT
    TraceId,
    arraySlice(calls, last_ok_index + 1) AS streak,
    length(calls) AS tool_calls
  FROM ordered
)
SELECT
  TraceId                                          AS trace_id,
  length(streak)                                   AS consecutive_failures,
  tool_calls,
  arraySort(arrayDistinct(arrayMap(x -> x.3, streak))) AS tools,
  arraySort(arrayDistinct(arrayMap(x -> x.4, streak))) AS error_types,
  arraySort(arrayDistinct(arrayFilter(a -> a != '', arrayMap(x -> x.5, streak)))) AS agent_ids,
  streak[1].1                                      AS first_failure_at,
  'trustabl.cascading_tool_failure'                AS rule_id,
  'high'                                           AS severity
FROM streaks
WHERE length(streak) >= min_failures
  AND length(arrayDistinct(arrayMap(x -> x.3, streak))) >= min_distinct_tools
ORDER BY trace_id;
