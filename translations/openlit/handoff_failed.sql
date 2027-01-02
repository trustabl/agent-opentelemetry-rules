-- trustabl.handoff_failed -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/handoff_failed.yaml
-- Standard OpenTelemetry names: gen_ai.operation.name, gen_ai.agent.name, gen_ai.agent.id,
--   gen_ai.tool.name, gen_ai.tool.call.result, error.type, gen_ai.usage.output_tokens,
--   gen_ai.output.messages, the span status (StatusCode, StatusMessage). OpenLIT's own:
--   gen_ai.agent.source (the agent handing off, on its handoff span). No trustabl.* label.
-- Fires once per handoff that did not deliver:
--   handoff_error: the handoff span's status is ERROR or it carries error.type (the OpenAI Agents SDK
--     writes "Handoff invocation failed" when its on_handoff callback or input parsing fails and a
--     failure_error_function answers the model, and "Multiple handoffs requested" when the model asks
--     for two at once and only the first is taken);
--   no_target: the handoff span never named its target (OpenLIT writes "invoke_agent unknown" with no
--     gen_ai.agent.name when on_handoff raises and the run fails);
--   target_no_output: the agent handed to produced nothing. Its run is the first agent run span
--     (invoke_agent with gen_ai.agent.id) of that name in the trace starting at or after the handoff;
--     it made no inference call with output and either made inference calls or ended in ERROR. An
--     inference call has no output when its status is ERROR, gen_ai.usage.output_tokens is 0, or
--     gen_ai.output.messages holds no text and no tool call; when none of these says so it counts as
--     output (a streamed reply often carries no usage);
--   empty_result: a handoff tool span (below) whose gen_ai.tool.call.result is present but blank.
-- Handoffs read: OpenLIT's handoff span (invoke_agent carrying gen_ai.agent.source and no
--   gen_ai.agent.id), and execute_tool spans whose tool name, lower-cased, matches
--   handoff_tool_pattern (frameworks that hand off through a tool, such as transfer_to_<agent>).
--   For a tool span, handoff_error is its error and target_no_output is not read.
-- One handoff counted once: a row repeating a (TraceId, SpanId) already read is dropped; the reasons
--   for one handoff come in one row.
-- Source agent: the handoff span's nearest ancestor gen_ai.agent.id (OpenLIT: the run handing off).
-- A run still in progress can fire (a target that has not started is not judged), and each
--   evaluation re-reads the window: dedupe by (trace_id, handoff_span_id).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s            how far back to read (default 600, 10 min).
--   handoff_tool_pattern  RE2 pattern for a tool that performs a handoff (matched against lower case).

WITH
  600 AS lookback_s,
  '^transfer_(back_)?to_|^handoff_to_|^delegate_work|delegate work to coworker' AS handoff_tool_pattern,
spans AS (
  SELECT
    TraceId,
    SpanId,
    ParentSpanId,
    Timestamp,
    StatusCode,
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
    groupArrayIf(SpanId, op IN ('chat', 'text_completion', 'generate_content')) AS inference_span_ids
  FROM spans
  GROUP BY TraceId
),
tagged AS (
  SELECT
    s.*,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id,
    arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2
      AS parent_agent_id,
    s.op IN ('chat', 'text_completion', 'generate_content')
      AND NOT has(t.inference_span_ids, s.ParentSpanId) AS is_inference
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
),
handoffs AS (
  SELECT
    TraceId,
    SpanId AS handoff_span_id,
    Timestamp,
    op = 'execute_tool' AS by_tool,
    parent_agent_id AS source_agent_id,
    if(by_tool, '', SpanAttributes['gen_ai.agent.source']) AS source_agent,
    if(by_tool, SpanAttributes['gen_ai.tool.name'], SpanAttributes['gen_ai.agent.name']) AS target,
    StatusCode = 'STATUS_CODE_ERROR' OR SpanAttributes['error.type'] != '' AS errored,
    if(SpanAttributes['error.type'] != '', SpanAttributes['error.type'], StatusMessage) AS error_text,
    by_tool AND mapContains(SpanAttributes, 'gen_ai.tool.call.result')
      AND trim(SpanAttributes['gen_ai.tool.call.result']) = '' AS empty_result
  FROM tagged
  WHERE (op = 'invoke_agent' AND mapContains(SpanAttributes, 'gen_ai.agent.source')
         AND SpanAttributes['gen_ai.agent.id'] = '')
     OR (op = 'execute_tool' AND match(lower(SpanAttributes['gen_ai.tool.name']), handoff_tool_pattern))
),
agent_runs AS (
  SELECT TraceId, SpanId AS run_span_id, Timestamp AS run_ts, SpanAttributes['gen_ai.agent.name'] AS name,
         SpanAttributes['gen_ai.agent.id'] AS run_agent_id, StatusCode = 'STATUS_CODE_ERROR' AS run_errored
  FROM tagged
  WHERE op = 'invoke_agent' AND SpanAttributes['gen_ai.agent.id'] != ''
),
outputs AS (
  SELECT
    TraceId,
    agent_id,
    countIf(is_inference) AS inference_calls,
    countIf(is_inference AND StatusCode != 'STATUS_CODE_ERROR' AND NOT (
      ifNull(toFloat64OrNull(SpanAttributes['gen_ai.usage.output_tokens']) = 0, 0)
      OR (isValidJSON(SpanAttributes['gen_ai.output.messages'])
          AND NOT arrayExists(p -> JSONExtractString(p, 'type') = 'tool_call'
                                   OR (JSONExtractString(p, 'type') = 'text' AND trim(JSONExtractString(p, 'content')) != ''),
                arrayFlatten(arrayMap(msg -> JSONExtractArrayRaw(msg, 'parts'),
                                      JSONExtractArrayRaw(SpanAttributes['gen_ai.output.messages']))))))) AS calls_with_output
  FROM tagged
  GROUP BY TraceId, agent_id
),
targets AS (
  SELECT
    h.TraceId AS TraceId,
    h.handoff_span_id AS handoff_span_id,
    argMinIf(r.run_agent_id, r.run_ts, r.run_ts >= h.Timestamp AND r.run_agent_id != '') AS target_agent_id,
    argMinIf(r.run_errored, r.run_ts, r.run_ts >= h.Timestamp AND r.run_agent_id != '') AS target_errored
  FROM handoffs AS h
  LEFT JOIN agent_runs AS r ON r.TraceId = h.TraceId AND r.name = h.target
  WHERE NOT h.by_tool
  GROUP BY TraceId, handoff_span_id
),
judged AS (
  SELECT
    h.TraceId AS TraceId,
    h.handoff_span_id AS handoff_span_id,
    h.source_agent_id AS source_agent_id,
    h.source_agent AS source_agent,
    h.target AS target,
    h.errored AS errored,
    h.error_text AS error_text,
    h.empty_result AS empty_result,
    g.target_agent_id AS target_agent_id,
    o.inference_calls AS target_inference_calls,
    NOT h.by_tool AND h.target IN ('', 'unknown') AS no_target,
    NOT h.by_tool AND g.target_agent_id != '' AND o.calls_with_output = 0
      AND (o.inference_calls > 0 OR g.target_errored) AS target_no_output
  FROM handoffs AS h
  LEFT JOIN targets AS g ON g.TraceId = h.TraceId AND g.handoff_span_id = h.handoff_span_id
  LEFT JOIN outputs AS o ON o.TraceId = h.TraceId AND o.agent_id = g.target_agent_id
)
SELECT
  TraceId                                                      AS trace_id,
  handoff_span_id,
  source_agent_id,
  source_agent,
  target,
  arrayFilter(x -> x != '', [if(errored, 'handoff_error', ''), if(no_target, 'no_target', ''),
                             if(target_no_output, 'target_no_output', ''), if(empty_result, 'empty_result', '')])
                                                               AS reasons,
  if(errored, error_text, '')                                  AS error_text,
  target_agent_id,
  target_inference_calls,
  'trustabl.handoff_failed'                                    AS rule_id,
  'medium'                                                     AS severity
FROM judged
WHERE errored OR no_target OR target_no_output OR empty_result
ORDER BY trace_id, handoff_span_id;
