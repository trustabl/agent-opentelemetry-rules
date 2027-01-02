-- trustabl.oversized_tool_result -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/oversized_tool_result.yaml (shadow: record without alerting)
-- Standard OpenTelemetry names: gen_ai.tool.call.result, gen_ai.tool.name, gen_ai.operation.name,
--   and for the evidence gen_ai.agent.id. No trustabl.* label.
-- Fires per agent run (trace and agent) with at least min_oversized_results tool calls whose result
-- (gen_ai.tool.call.result on an execute_tool span) is max_result_bytes long or longer.
-- Content capture off: gen_ai.tool.call.result is not written and nothing is judged. With OpenLIT's
--   max_content_length set the result is cut short, so this rule misses exactly the results it looks
--   for: leave max_content_length unset where it matters.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   execute_tool span whose parent is also an execute_tool span is skipped (an app's own tool span
--   inside OpenLIT's; the outer counts).
-- Group: each span's own gen_ai.agent.id or, when it is empty, that of its nearest ancestor (by
--   ParentSpanId, up to 32 levels) that has one; OpenLIT 1.45.1 writes a new id for every agent run,
--   on its invoke_agent span only. Spans with no agent above them form one group per trace.
-- A run still in progress can fire, and each evaluation re-reads the window: dedupe by
--   (trace_id, agent_id).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s             how far back to read (default 600, 10 min).
--   max_result_bytes       results this long or longer count (default 32768, 32 KiB).
--   min_oversized_results  such tool calls, in one agent run, needed to fire (default 1).

WITH
  600 AS lookback_s,
  32768 AS max_result_bytes,
  1 AS min_oversized_results,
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
results AS (
  SELECT
    s.TraceId AS TraceId,
    s.SpanAttributes['gen_ai.tool.name'] AS tool_name,
    length(s.SpanAttributes['gen_ai.tool.call.result']) AS result_bytes,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('execute_tool')
    AND NOT has(t.same_type_span_ids, s.ParentSpanId)
    AND mapContains(s.SpanAttributes, 'gen_ai.tool.call.result')
)
SELECT
  TraceId                                                    AS trace_id,
  agent_id,
  countIf(result_bytes >= max_result_bytes)                  AS oversized_results,
  count()                                                    AS tool_results,
  max(result_bytes)                                          AS max_result_bytes_seen,
  arraySort(groupUniqArrayIf(tool_name, result_bytes >= max_result_bytes)) AS tools,
  'trustabl.oversized_tool_result'                           AS rule_id,
  'low'                                                      AS severity
FROM results
GROUP BY TraceId, agent_id
HAVING oversized_results >= min_oversized_results
ORDER BY trace_id, agent_id;
