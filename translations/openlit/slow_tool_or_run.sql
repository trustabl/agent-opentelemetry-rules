-- trustabl.slow_tool_or_run -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/slow_tool_or_run.yaml
-- Standard OpenTelemetry names: the span's own duration and status, gen_ai.operation.name,
--   gen_ai.tool.name, mcp.method.name (and OpenLIT's mcp.operation.name, mcp.request.payload for the
--   tool name of an MCP call), and for the evidence gen_ai.agent.id. No trustabl.* label.
-- Fires, one row each, for:
--   kind 'tool': a tool call (an execute_tool span, or an MCP tools/call span) that took at least
--     its limit: the tool's entry in tool_max_seconds, else max_tool_seconds.
--   kind 'run':  a run's root span (a span with no parent, in a trace that holds a GenAI or MCP span)
--     that took at least max_run_seconds.
-- A limit of 0 turns that check off. The row gives the duration, the limit and whether the span
-- ended with status ERROR (a call cut off by its own timeout is slow and failed).
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and a tool span
--   inside another span of the same tool (the app's own span inside OpenLIT's, or an SDK's) is part
--   of that call; the call's duration is its outermost span's.
-- When it is judged: a span is written when it ends, with its start time as Timestamp. A span is
--   read when it ended inside lookback_s, whenever it started, up to longest_span_s before that. A
--   run or call that lasted longer than longest_span_s is not seen: raise it for long runs. A run
--   still going has no root span yet and is not judged; its slow tool calls are. Each evaluation
--   re-reads the window: dedupe by (trace_id, kind, span_id).
-- Evidence agent_ids: for a tool call, its span's gen_ai.agent.id or, when it is empty, that of its
--   nearest ancestor (by ParentSpanId, up to 32 levels) that has one; for a run, every agent id in the
--   trace's spans read.
-- Content capture off: durations and status are written either way; the rule needs no content.
-- Spans are matched by gen_ai.operation.name or by SpanName (the name's first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`,
--   Duration in nanoseconds). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s        read spans that ended this far back (default 600, 10 min).
--   max_tool_seconds  seconds one tool call may take (default 60; 0 = off).
--   tool_max_seconds  (tool name, seconds) pairs that replace max_tool_seconds for that tool (default
--                     none), for a tool that is slow by design, or one that should be quick.
--   max_run_seconds   seconds one run may take (default 600; 0 = off).
--   longest_span_s    how long before the lookback a span may have started (default 7200, 2 hours).

WITH
  600 AS lookback_s,
  60 AS max_tool_seconds,
  CAST([], 'Array(Tuple(String, Float64))') AS tool_max_seconds,
  600 AS max_run_seconds,
  7200 AS longest_span_s,
  ['chat', 'text_completion', 'generate_content', 'embeddings', 'execute_tool', 'invoke_agent',
   'create_agent', 'invoke_workflow'] AS genai_ops,
candidates AS (
  -- traces holding a span that ended inside the lookback and lasted at least the smallest limit
  SELECT DISTINCT TraceId
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s + longest_span_s)
    AND Timestamp + toIntervalNanosecond(Duration) >= now() - toIntervalSecond(lookback_s)
    AND Duration >= 1e9 * arrayMin(arrayFilter(x -> x > 0,
          arrayConcat([toFloat64(max_tool_seconds), toFloat64(max_run_seconds)],
                      arrayMap(p -> p.2, tool_max_seconds), [1e12])))
),
spans AS (
  SELECT
    TraceId,
    SpanId,
    ParentSpanId,
    Timestamp,
    Duration,
    SpanName,
    StatusCode,
    SpanAttributes,
    if(SpanAttributes['gen_ai.operation.name'] != '', SpanAttributes['gen_ai.operation.name'],
       splitByChar(' ', SpanName)[1]) AS op,
    SpanAttributes['mcp.method.name'] = 'tools/call' OR SpanAttributes['mcp.operation.name'] = 'tools_call'
      AS is_mcp_call,
    Timestamp + toIntervalNanosecond(Duration) >= now() - toIntervalSecond(lookback_s) AS ended_in_window
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s + longest_span_s)
    AND TraceId IN (SELECT TraceId FROM candidates)
  LIMIT 1 BY TraceId, SpanId
),
named AS (
  SELECT
    *,
    multiIf(SpanAttributes['gen_ai.tool.name'] != '', SpanAttributes['gen_ai.tool.name'],
            JSONExtractString(SpanAttributes['mcp.request.payload'], 'params', 'args', 1) != '',
            JSONExtractString(SpanAttributes['mcp.request.payload'], 'params', 'args', 1),
            JSONExtractString(SpanAttributes['mcp.request.payload'], 'params', 'name') != '',
            JSONExtractString(SpanAttributes['mcp.request.payload'], 'params', 'name'),
            extract(SpanName, 'tools/call\\s+(\\S+)'))                    AS tool_name
  FROM spans
  WHERE op = 'execute_tool' OR is_mcp_call
),
trees AS (
  SELECT
    s.TraceId AS TraceId,
    CAST((groupArray(s.SpanId), groupArray((s.ParentSpanId, s.SpanAttributes['gen_ai.agent.id']))),
         'Map(String, Tuple(String, String))') AS up_agent,
    CAST((groupArray(s.SpanId), groupArray((s.ParentSpanId, ifNull(n.tool_name, '')))),
         'Map(String, Tuple(String, String))') AS up,
    countIf(s.op IN genai_ops OR startsWith(s.SpanName, 'mcp') OR s.is_mcp_call) > 0 AS has_genai,
    arraySort(groupUniqArrayIf(s.SpanAttributes['gen_ai.agent.id'], s.SpanAttributes['gen_ai.agent.id'] != ''))
      AS trace_agent_ids
  FROM spans AS s
  LEFT JOIN named AS n ON n.TraceId = s.TraceId AND n.SpanId = s.SpanId
  GROUP BY s.TraceId
),
calls AS (
  SELECT
    n.TraceId AS TraceId,
    -- one call: an app's span, or an SDK's, inside another span of the same tool is part of it
    arrayFold((acc, i) -> (t.up[acc.1].1,
                           if(t.up[acc.1].1 != '' AND t.up[t.up[acc.1].1].2 = n.tool_name, t.up[acc.1].1, acc.2)),
              range(32), (n.SpanId, n.SpanId)).2                          AS call_id,
    n.tool_name AS tool_name,
    n.Timestamp AS Timestamp,
    n.Duration AS Duration,
    n.ended_in_window AS ended_in_window,
    n.StatusCode = 'STATUS_CODE_ERROR' OR n.SpanAttributes['error.type'] != '' AS span_failed,
    if(n.SpanAttributes['gen_ai.agent.id'] != '', n.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up_agent[acc.1]), range(32), (n.ParentSpanId, '')).2)
      AS agent_id
  FROM named AS n
  INNER JOIN trees AS t ON t.TraceId = n.TraceId
  WHERE n.tool_name != ''
),
slow_calls AS (
  SELECT
    TraceId                                                       AS trace_id,
    'tool'                                                        AS kind,
    call_id                                                       AS span_id,
    any(tool_name)                                                AS name,
    round(max(Duration) / 1e9, 3)                                 AS duration_s,
    toFloat64(ifNull(nullIf(arrayFirst(p -> p.1 = name, tool_max_seconds).2, 0),
                     max_tool_seconds))                           AS limit_s,
    argMax(span_failed, Duration)                                 AS failed,
    min(Timestamp)                                                AS started_at,
    arraySort(groupUniqArrayIf(agent_id, agent_id != ''))         AS agent_ids
  FROM calls
  GROUP BY TraceId, call_id
  HAVING max(ended_in_window) AND limit_s > 0 AND duration_s >= limit_s
),
slow_runs AS (
  SELECT
    s.TraceId                                                     AS trace_id,
    'run'                                                         AS kind,
    s.SpanId                                                      AS span_id,
    s.SpanName                                                    AS name,
    round(s.Duration / 1e9, 3)                                    AS duration_s,
    toFloat64(max_run_seconds)                                    AS limit_s,
    s.StatusCode = 'STATUS_CODE_ERROR' OR s.SpanAttributes['error.type'] != '' AS failed,
    s.Timestamp                                                   AS started_at,
    t.trace_agent_ids                                             AS agent_ids
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.ParentSpanId = '' AND s.ended_in_window AND t.has_genai
    AND max_run_seconds > 0 AND s.Duration / 1e9 >= max_run_seconds
)
SELECT
  trace_id, kind, span_id, name, duration_s, limit_s, failed, started_at, agent_ids,
  'trustabl.slow_tool_or_run' AS rule_id,
  'low'                       AS severity
FROM (SELECT * FROM slow_calls UNION ALL SELECT * FROM slow_runs)
ORDER BY trace_id, kind, span_id;
