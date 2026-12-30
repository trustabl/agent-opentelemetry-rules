-- trustabl.step_ceiling -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/step_ceiling.yaml
-- Standard OpenTelemetry names: error.type, gen_ai.response.finish_reasons, gen_ai.output.messages,
--   gen_ai.operation.name, the span status message (StatusMessage), and for the evidence
--   gen_ai.agent.id. No trustabl.* label.
-- Fires per agent run (trace and agent) that was stopped by a step limit rather than finishing:
--   (a) a span of the run carries an error that names a step limit: error.type or the status
--       message, lower-cased, matches ceiling_error_pattern (the OpenAI Agents SDK's "Max turns
--       exceeded", LangGraph's GraphRecursionError "Recursion limit of 25 reached", LangChain's
--       "iteration limit", "Reached max steps", "Maximum iterations reached"); or
--   (b) the run has finished (its trace's root span started inside the lookback), made at least
--       min_model_calls inference calls, and its last inference call (by start time, then span id)
--       asked for tools: a finish reason in tool_call_reasons, or a tool_call part in its
--       gen_ai.output.messages (OpenLIT 1.45.1 writes the Responses API's status, "completed", as the
--       finish reason of a reply that asks for tools). The loop was cut off with work still pending,
--       by a limit that recorded no error.
-- Inference spans: chat, text_completion or generate_content. Finish reasons are compared after
--   lower() and trim(); the attribute arrives as JSON text (["tool_calls"]), a bare value or a comma
--   list.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   inference span whose parent is also an inference span is skipped (the Anthropic Python SDK's
--   own chat span inside OpenLIT's; the outer counts). Tool calls are counted for the evidence the
--   same way (execute_tool inside execute_tool is skipped).
-- Group: each span's own gen_ai.agent.id or, when it is empty, that of its nearest ancestor (by
--   ParentSpanId, up to 32 levels) that has one; OpenLIT 1.45.1 writes a new id for every agent run,
--   on its invoke_agent span only. Spans with no agent above them form one group per trace.
--   The OpenAI Agents SDK counts turns across handoffs; its error lands on the agent that was
--   running, and that agent's run fires.
-- Each evaluation re-reads the window: dedupe by (trace_id, agent_id).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s             how far back to read (default 600, 10 min).
--   ceiling_error_pattern  RE2 pattern for a step-limit error (matched against lower-case text).
--   tool_call_reasons      finish reasons that mean the model asked for tools (lower case).
--   min_model_calls        inference calls before a cut-off loop counts without an error
--                          (default 10, the OpenAI Agents SDK's default max_turns).

WITH
  600 AS lookback_s,
  'max(imum)?[ _-]?(number[ _-]of[ _-])?(turns|iterations|steps)[ _-]?(\\(\\d+\\)[ _-]?)?(exceeded|reached)|(reached|exceeded)[ _-](the[ _-])?max(imum)?[ _-](number[ _-]of[ _-])?(turns|iterations|steps)|recursion[ _-]?limit|iteration[ _-]limit|maxturnsexceeded|graphrecursionerror'
    AS ceiling_error_pattern,
  ['tool_calls', 'tool_call', 'tool_use', 'function_call'] AS tool_call_reasons,
  10 AS min_model_calls,
spans AS (
  SELECT
    TraceId,
    SpanId,
    ParentSpanId,
    Timestamp,
    StatusMessage,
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
    groupArrayIf(SpanId, op IN ('chat', 'text_completion', 'generate_content')) AS inference_span_ids,
    groupArrayIf(SpanId, op IN ('execute_tool')) AS tool_span_ids,
    countIf(ParentSpanId = '') > 0 AS has_root
  FROM spans
  GROUP BY TraceId
),
grouped AS (
  SELECT
    s.TraceId AS TraceId,
    s.SpanId AS SpanId,
    s.Timestamp AS Timestamp,
    t.has_root AS has_root,
    s.op IN ('chat', 'text_completion', 'generate_content')
      AND NOT has(t.inference_span_ids, s.ParentSpanId) AS is_inference,
    s.op IN ('execute_tool') AND NOT has(t.tool_span_ids, s.ParentSpanId) AS is_tool,
    arrayMap(x -> lower(trim(x)),
      if(isValidJSON(s.SpanAttributes['gen_ai.response.finish_reasons']),
         JSONExtract(s.SpanAttributes['gen_ai.response.finish_reasons'], 'Array(String)'),
         arrayFilter(x -> x != '', splitByChar(',', s.SpanAttributes['gen_ai.response.finish_reasons']))))
      AS reasons,
    hasAny(reasons, tool_call_reasons)
      OR arrayExists(p -> JSONExtractString(p, 'type') = 'tool_call',
           arrayFlatten(arrayMap(msg -> JSONExtractArrayRaw(msg, 'parts'),
                                 JSONExtractArrayRaw(s.SpanAttributes['gen_ai.output.messages'])))) AS asks_tools,
    arrayFirst(x -> match(lower(x), ceiling_error_pattern),
               [s.SpanAttributes['error.type'], s.StatusMessage]) AS ceiling_error,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
),
runs AS (
  SELECT
    TraceId,
    agent_id,
    any(has_root)                                              AS finished,
    countIf(is_inference)                                      AS model_calls,
    countIf(is_tool)                                           AS tool_calls,
    argMaxIf(reasons, (Timestamp, SpanId), is_inference)       AS last_finish_reasons,
    argMaxIf(asks_tools, (Timestamp, SpanId), is_inference)    AS last_asks_tools,
    argMinIf(ceiling_error, (Timestamp, SpanId), ceiling_error != '') AS ceiling_error
  FROM grouped
  GROUP BY TraceId, agent_id
)
SELECT
  TraceId                                                      AS trace_id,
  agent_id,
  if(ceiling_error != '', 'limit_error', 'cut_off_mid_loop')   AS how,
  ceiling_error,
  model_calls,
  tool_calls,
  last_finish_reasons,
  'trustabl.step_ceiling'                                      AS rule_id,
  'high'                                                       AS severity
FROM runs
WHERE ceiling_error != ''
   OR (finished AND model_calls >= min_model_calls AND last_asks_tools)
ORDER BY trace_id, agent_id;
