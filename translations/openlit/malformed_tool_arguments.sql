-- trustabl.malformed_tool_arguments -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/malformed_tool_arguments.yaml
-- Standard OpenTelemetry names: gen_ai.output.messages, gen_ai.operation.name, and for the evidence
--   gen_ai.response.finish_reasons ("length" there means the reply was cut off mid-call),
--   gen_ai.request.model, gen_ai.agent.id. No trustabl.* label.
-- Fires per agent run (trace and agent) in which the model asked for tool calls whose arguments are
-- not a JSON object, at least min_malformed_calls times.
-- A tool call is a part of type tool_call in an inference span's gen_ai.output.messages (chat,
--   text_completion or generate_content). Its arguments are judged as the model wrote them:
--     - a string (the raw text): malformed when it is not a JSON object;
--     - an object whose only key is "raw" holding a string: the instrumentation could not parse
--       the model's text and kept it there (OpenLIT 1.45.1 does this for OpenAI, Anthropic,
--       Mistral, Google AI Studio and others): malformed when that text is not a JSON object;
--     - any other object: parsed, so well formed.
--   Only text starting with { or [ (after spaces) is judged: a free-form tool's plain-text input and
--   a tool's own "raw" parameter are not JSON by design. Empty text is a call with no arguments.
-- Not read: gen_ai.tool.call.arguments on execute_tool spans. Frameworks write it in their own
--   format there (Python repr, a plain string for a one-input tool), so it is not the model's text.
-- Content capture off: gen_ai.output.messages is not written and nothing is judged.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   inference span whose parent is also an inference span is skipped (the Anthropic Python SDK's
--   own chat span inside OpenLIT's; the outer counts).
-- Group: each span's own gen_ai.agent.id or, when it is empty, that of its nearest ancestor (by
--   ParentSpanId, up to 32 levels) that has one; OpenLIT 1.45.1 writes a new id for every agent run,
--   on its invoke_agent span only. Spans with no agent above them form one group per trace.
-- A run still in progress can fire, and each evaluation re-reads the window: dedupe by
--   (trace_id, agent_id).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s           how far back to read (default 600, 10 min).
--   min_malformed_calls  tool calls with malformed arguments, in one agent run, needed to fire
--                        (default 1).

WITH
  600 AS lookback_s,
  1 AS min_malformed_calls,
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
    groupArrayIf(SpanId, op IN ('chat', 'text_completion', 'generate_content')) AS same_type_span_ids
  FROM spans
  GROUP BY TraceId
),
calls AS (
  SELECT
    s.TraceId AS TraceId,
    s.SpanId AS SpanId,
    s.Timestamp AS Timestamp,
    s.SpanAttributes['gen_ai.request.model'] AS model,
    s.SpanAttributes['gen_ai.response.finish_reasons'] AS finish_reasons,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id,
    arrayJoin(arrayFilter(p -> JSONExtractString(p, 'type') = 'tool_call',
      arrayFlatten(arrayMap(msg -> JSONExtractArrayRaw(msg, 'parts'),
                            JSONExtractArrayRaw(s.SpanAttributes['gen_ai.output.messages']))))) AS part
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('chat', 'text_completion', 'generate_content')
    AND NOT has(t.same_type_span_ids, s.ParentSpanId)
    AND isValidJSON(s.SpanAttributes['gen_ai.output.messages'])
),
judged AS (
  SELECT
    *,
    JSONExtractString(part, 'name') AS tool_name,
    toString(JSONType(part, 'arguments')) AS args_type,
    args_type = 'Object' AND JSONLength(part, 'arguments') = 1
      AND toString(JSONType(part, 'arguments', 'raw')) = 'String' AS raw_kept,
    multiIf(args_type = 'String', JSONExtractString(part, 'arguments'),
            raw_kept, JSONExtractString(part, 'arguments', 'raw'), '') AS args_text,
    (args_type = 'String' OR raw_kept)
      AND match(args_text, '^\\s*[\\[{]')
      AND NOT (isValidJSON(args_text) AND toString(JSONType(args_text)) = 'Object') AS malformed
  FROM calls
)
SELECT
  TraceId                                                  AS trace_id,
  agent_id,
  countIf(malformed)                                       AS malformed_calls,
  count()                                                  AS tool_calls,
  arraySort(groupUniqArrayIf(tool_name, malformed))        AS tools,
  substring(argMinIf(args_text, (Timestamp, SpanId), malformed), 1, 200) AS first_malformed_arguments,
  arraySort(groupUniqArrayArrayIf(arrayMap(x -> lower(trim(x)),
    if(isValidJSON(finish_reasons), JSONExtract(finish_reasons, 'Array(String)'),
       arrayFilter(x -> x != '', splitByChar(',', finish_reasons)))), malformed)) AS finish_reasons,
  arraySort(groupUniqArrayIf(model, malformed AND model != ''))         AS models,
  'trustabl.malformed_tool_arguments'                      AS rule_id,
  'medium'                                                 AS severity
FROM judged
GROUP BY TraceId, agent_id
HAVING malformed_calls >= min_malformed_calls
ORDER BY trace_id, agent_id;
