-- trustabl.cascading_tool_failure -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/cascading_tool_failure.yaml
-- Standard OpenTelemetry names: error.type, gen_ai.tool.name, gen_ai.operation.name,
--   gen_ai.agent.id. No trustabl.* label.
-- Fires per agent in a run (TraceId and agent id) whose execute_tool spans, ordered by start time
-- (then span id), end in a streak of at least min_failures failed calls (error.type set) spanning
-- at least min_distinct_tools tool names. The streak is everything after the agent's last
-- successful call (error.type empty), so an agent that recovered is silent, and three sub-agents
-- that each failed once are three agents with one failure, not one streak of three.
-- Agent id: the span's own gen_ai.agent.id or, when it is empty, that of its nearest ancestor (by
--   ParentSpanId, up to 32 levels) that has one. OpenLIT 1.45.1 writes gen_ai.agent.id on the
--   agent's invoke_agent span only, not on its tool spans. Tool spans with no agent in their
--   ancestry form one group per trace (agent_id '').
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   execute_tool span whose parent is also an execute_tool span is skipped (one call recorded by two
--   instrumentations; the outer span counts).
-- A run still going is judged on the calls so far; each evaluation re-reads the window: dedupe by
-- trace_id and agent_id.
-- Spans are matched by gen_ai.operation.name or, when it is empty, by SpanName (the name's first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s          how far back to read (default 600, 10 min).
--   min_failures        failed calls in the agent's trailing streak needed to fire (default 3).
--   min_distinct_tools  distinct tool names in the streak needed to fire (default 2).

WITH
  600 AS lookback_s,
  3 AS min_failures,
  2 AS min_distinct_tools,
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
),
ordered AS (
  SELECT
    TraceId,
    agent_id,
    arraySort(x -> (x.1, x.2), groupArray((Timestamp, SpanId, tool_name, error_type))) AS calls,
    arrayLastIndex(x -> x.4 = '', calls) AS last_ok_index
  FROM tools
  GROUP BY TraceId, agent_id
),
streaks AS (
  SELECT
    TraceId,
    agent_id,
    arraySlice(calls, last_ok_index + 1) AS streak,
    length(calls) AS tool_calls
  FROM ordered
)
SELECT
  TraceId                                          AS trace_id,
  agent_id,
  length(streak)                                   AS consecutive_failures,
  tool_calls,
  arraySort(arrayDistinct(arrayMap(x -> x.3, streak))) AS tools,
  arraySort(arrayDistinct(arrayMap(x -> x.4, streak))) AS error_types,
  streak[1].1                                      AS first_failure_at,
  'trustabl.cascading_tool_failure'                AS rule_id,
  'high'                                           AS severity
FROM streaks
WHERE length(streak) >= min_failures
  AND length(arrayDistinct(arrayMap(x -> x.3, streak))) >= min_distinct_tools
ORDER BY trace_id, agent_id;
