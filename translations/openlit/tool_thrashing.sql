-- trustabl.tool_thrashing -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/tool_thrashing.yaml
-- SHADOW: record without alerting. Tool names alone also match ordinary work (a coding agent that
--   reads and edits three different files cycles read, edit three times); observe its rate first.
-- Standard OpenTelemetry names: gen_ai.tool.name, gen_ai.operation.name, gen_ai.agent.id. No
--   trustabl.* label.
-- Fires per agent in a run (TraceId and agent id) whose execute_tool spans, ordered by start time
-- (then span id), contain somewhere a short cycle of tool names repeated back to back: a pattern
-- of L calls (min_cycle_length <= L <= max_cycle_length) with at least two distinct tools, seen
-- min_repetitions times in a row (search, fetch, search, fetch, search, fetch is L = 2 three
-- times). Every window of the run is checked, so a cycle the agent later broke out of fires. The
-- row reports the latest such window; at the same end, the shortest cycle.
-- Agent id: the span's own gen_ai.agent.id or, when it is empty, that of its nearest ancestor (by
--   ParentSpanId, up to 32 levels) that has one. OpenLIT 1.45.1 writes it on each agent run's
--   invoke_agent span, so on OpenLIT the group is one agent run. Spans with no agent in their
--   ancestry form one group per trace (agent_id '').
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   execute_tool span whose parent is also an execute_tool span is skipped.
-- A run still going can fire; each evaluation re-reads the window: dedupe by trace_id and agent_id.
-- Spans are matched by gen_ai.operation.name or, when it is empty, by SpanName (the name's first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s        how far back to read (default 600, 10 min).
--   min_cycle_length  shortest cycle, in calls (default 2; 1 would be tool_loop's repeat).
--   max_cycle_length  longest cycle, in calls (default 4).
--   min_repetitions   times the cycle must repeat back to back (default 3).

WITH
  600 AS lookback_s,
  2 AS min_cycle_length,
  4 AS max_cycle_length,
  3 AS min_repetitions,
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
    arraySort(x -> (x.1, x.2), groupArray((Timestamp, SpanId, tool_name))) AS calls,
    arrayMap(x -> x.3, calls) AS names,
    length(names) AS n
  FROM tools
  GROUP BY TraceId, agent_id
),
matches AS (
  -- Every (cycle length L, window start s) whose window of L * min_repetitions calls repeats its
  -- first L names and holds at least two distinct names among them.
  SELECT
    TraceId,
    agent_id,
    calls,
    n,
    arrayFilter(m -> m.3,
      arrayFlatten(arrayMap(L ->
        arrayMap(s -> (L, s,
                       arrayAll(i -> names[s + i - 1] = names[s + i - 1 - L],
                                range(L + 1, L * min_repetitions + 1))
                       AND length(arrayDistinct(arraySlice(names, s, L))) >= 2),
                 range(1, greatest(n - L * min_repetitions + 2, 1))),
        range(min_cycle_length, max_cycle_length + 1)))) AS hits
  FROM ordered
),
best AS (
  SELECT
    TraceId,
    agent_id,
    calls,
    n,
    -- latest window end first; at the same end, the shortest cycle
    arraySort(m -> (-(m.2 + m.1 * min_repetitions), m.1), hits)[1] AS hit
  FROM matches
  WHERE length(hits) > 0
)
SELECT
  TraceId                                               AS trace_id,
  agent_id,
  hit.1                                                 AS cycle_length,
  arrayMap(x -> x.3, arraySlice(calls, hit.2, hit.1))   AS cycle,
  hit.1 * min_repetitions                               AS window_calls,
  n                                                     AS tool_calls,
  calls[hit.2].1                                        AS window_start_at,
  calls[hit.2 + hit.1 * min_repetitions - 1].1          AS window_end_at,
  'trustabl.tool_thrashing'                             AS rule_id,
  'medium'                                              AS severity
FROM best
ORDER BY trace_id, agent_id;
