-- trustabl.tool_call_volume_high -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/tool_call_volume_high.yaml
-- Standard OpenTelemetry names: gen_ai.operation.name, gen_ai.tool.name, gen_ai.tool.call.arguments,
--   error.type, the span status message, mcp.method.name (and OpenLIT's mcp.operation.name,
--   mcp.request.payload for an MCP call's tool name and arguments), and for the evidence
--   gen_ai.agent.id. No trustabl.* label.
-- Fires per agent run (trace and agent) that made at least max_tool_calls distinct tool calls. Two
-- calls are the same when they have the same tool name and the same arguments text; a call whose
-- arguments were not recorded (content capture off) counts as distinct. Repeats of one call are
-- tool_loop's (and tool_thrashing's for a cycle); this rule counts breadth: many different calls.
-- Not judged: a trace in which a span carries an error naming a step limit (ceiling_error_pattern,
--   the same as step_ceiling's): the framework's limit stopped the run and step_ceiling reports it.
-- Tool calls: execute_tool spans and MCP tools/call spans. One call counted once: a row repeating a
--   (TraceId, SpanId) already read is dropped, and a tool span inside another span of the same tool
--   (the app's own span inside OpenLIT's, or an MCP client's and server's spans) is part of that call.
-- Agent: the outermost span's gen_ai.agent.id or, when it is empty, that of its nearest ancestor (by
--   ParentSpanId, up to 32 levels) that has one; spans with none are one group per trace. On OpenLIT
--   with the OpenAI Agents SDK the agent id is new for each agent run.
-- The query reads only spans inside lookback_s, so a run longer than the lookback is judged on its
-- recent calls, a run still in progress can fire, and each evaluation re-reads the window: dedupe by
-- (trace_id, agent_id).
-- Content capture off: arguments are not recorded, so every call counts as distinct and a run that
--   repeats one call max_tool_calls times fires here as well as in the repeat rules. With capture on,
--   OpenLIT cuts content at max_content_length: calls whose arguments differ only past the cut count
--   as one.
-- Spans are matched by gen_ai.operation.name or by SpanName (the name's first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s             how far back to read (default 600, 10 min).
--   max_tool_calls         distinct tool calls in one agent run that fire (default 30).
--   ceiling_error_pattern  RE2 pattern (lower case) for a step-limit error, as in step_ceiling.

WITH
  600 AS lookback_s,
  30 AS max_tool_calls,
  'max(imum)?[ _-]?(number[ _-]of[ _-])?(turns|iterations|steps)[ _-]?(\\(\\d+\\)[ _-]?)?(exceeded|reached)|(reached|exceeded)[ _-](the[ _-])?max(imum)?[ _-](number[ _-]of[ _-])?(turns|iterations|steps)|recursion[ _-]?limit|iteration[ _-]limit|maxturnsexceeded|graphrecursionerror'
    AS ceiling_error_pattern,
spans AS (
  SELECT
    TraceId,
    SpanId,
    ParentSpanId,
    Timestamp,
    SpanName,
    StatusMessage,
    SpanAttributes,
    if(SpanAttributes['gen_ai.operation.name'] != '', SpanAttributes['gen_ai.operation.name'],
       splitByChar(' ', SpanName)[1]) AS op,
    SpanAttributes['mcp.method.name'] = 'tools/call' OR SpanAttributes['mcp.operation.name'] = 'tools_call'
      AS is_mcp_call
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
  LIMIT 1 BY TraceId, SpanId
),
stopped AS (
  SELECT DISTINCT TraceId
  FROM spans
  WHERE match(lower(SpanAttributes['error.type']), ceiling_error_pattern)
     OR match(lower(StatusMessage), ceiling_error_pattern)
),
named AS (
  SELECT
    *,
    multiIf(SpanAttributes['gen_ai.tool.name'] != '', SpanAttributes['gen_ai.tool.name'],
            JSONExtractString(SpanAttributes['mcp.request.payload'], 'params', 'args', 1) != '',
            JSONExtractString(SpanAttributes['mcp.request.payload'], 'params', 'args', 1),
            JSONExtractString(SpanAttributes['mcp.request.payload'], 'params', 'name') != '',
            JSONExtractString(SpanAttributes['mcp.request.payload'], 'params', 'name'),
            extract(SpanName, 'tools/call\\s+(\\S+)'))                    AS tool_name,
    if(SpanAttributes['gen_ai.tool.call.arguments'] != '', SpanAttributes['gen_ai.tool.call.arguments'],
       JSONExtractRaw(SpanAttributes['mcp.request.payload'], 'params', 'arguments'))  AS args
  FROM spans
  WHERE op = 'execute_tool' OR is_mcp_call
),
trees AS (
  SELECT
    s.TraceId AS TraceId,
    CAST((groupArray(s.SpanId), groupArray((s.ParentSpanId, s.SpanAttributes['gen_ai.agent.id']))),
         'Map(String, Tuple(String, String))') AS up_agent,
    CAST((groupArray(s.SpanId), groupArray((s.ParentSpanId, ifNull(n.tool_name, '')))),
         'Map(String, Tuple(String, String))') AS up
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
    n.SpanId AS SpanId,
    n.tool_name AS tool_name,
    n.args AS args,
    n.Timestamp AS Timestamp,
    if(n.SpanAttributes['gen_ai.agent.id'] != '', n.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up_agent[acc.1]), range(32), (n.ParentSpanId, '')).2)
      AS agent_id
  FROM named AS n
  INNER JOIN trees AS t ON t.TraceId = n.TraceId
  WHERE n.tool_name != ''
),
per_call AS (
  SELECT
    TraceId,
    call_id,
    any(tool_name)                              AS tool,
    -- the outermost span's agent (the call's own span), else any of its spans'
    ifNull(nullIf(anyIf(agent_id, SpanId = call_id), ''), anyIf(agent_id, agent_id != '')) AS agent,
    anyIf(args, args != '')                     AS call_args,
    min(Timestamp)                              AS started_at
  FROM calls
  GROUP BY TraceId, call_id
)
SELECT
  TraceId                                                       AS trace_id,
  agent                                                         AS agent_id,
  uniqExact(if(call_args != '', concat(tool, '\0', call_args), concat('call\0', call_id))) AS distinct_calls,
  count()                                                       AS tool_calls,
  countIf(call_args = '')                                       AS calls_without_arguments,
  arrayMap(x -> (x.1, x.2),
    arraySlice(arrayReverseSort(x -> x.2, arrayMap(n -> (n, countEqual(groupArray(tool), n)),
                                                   groupUniqArray(tool))), 1, 5)) AS top_tools,
  min(started_at)                                               AS first_call_at,
  max(started_at)                                               AS last_call_at,
  'trustabl.tool_call_volume_high'                              AS rule_id,
  'low'                                                         AS severity
FROM per_call
WHERE TraceId NOT IN (SELECT TraceId FROM stopped)
GROUP BY TraceId, agent
HAVING distinct_calls >= max_tool_calls
ORDER BY trace_id, agent_id;
