-- trustabl.oversized_tool_arguments -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/oversized_tool_arguments.yaml (shadow: record without alerting)
-- Standard OpenTelemetry names: gen_ai.output.messages, gen_ai.operation.name, and for the evidence
--   gen_ai.request.model, gen_ai.agent.id. No trustabl.* label.
-- Fires per agent run (trace and agent) in which the model asked for at least min_oversized_calls
-- tool calls whose arguments are at least max_argument_bytes long, or hold a base64-like run of at
-- least min_blob_chars characters.
-- A tool call is a part of type tool_call in an inference span's gen_ai.output.messages (chat,
--   text_completion or generate_content). Its arguments text: the string as written when the
--   arguments are a string; the kept text when they are an object whose only key is "raw" (the
--   instrumentation could not parse it); otherwise the object's JSON text as stored.
-- Size: length in bytes of that text.
-- Base64-like run: the longest stretch of A-Z, a-z, 0-9, +, /, _, - and = in the text after JSON
--   line-break escapes (\n, \r) are removed, so base64 wrapped at 76 characters still reads as one
--   run. It must hold an upper-case letter, a lower-case letter and a digit: a long identifier, a
--   hex digest or one repeated character is not base64.
-- Not read: gen_ai.tool.call.arguments on execute_tool spans; the same call is already counted from
--   the model's reply, and frameworks write that attribute in their own format.
-- Content capture off: gen_ai.output.messages is not written and nothing is judged. With OpenLIT's
--   max_content_length set, the attribute is cut short and is no longer JSON: nothing is judged.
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
--   max_argument_bytes   arguments this long or longer count (default 16384, 16 KiB).
--   min_blob_chars       a base64-like run this long or longer counts (default 1024).
--   min_oversized_calls  such tool calls, in one agent run, needed to fire (default 1).

WITH
  600 AS lookback_s,
  16384 AS max_argument_bytes,
  1024 AS min_blob_chars,
  1 AS min_oversized_calls,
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
measured AS (
  SELECT
    *,
    JSONExtractString(part, 'name') AS tool_name,
    toString(JSONType(part, 'arguments')) AS args_type,
    args_type = 'Object' AND JSONLength(part, 'arguments') = 1
      AND toString(JSONType(part, 'arguments', 'raw')) = 'String' AS raw_kept,
    multiIf(args_type = 'String', JSONExtractString(part, 'arguments'),
            raw_kept, JSONExtractString(part, 'arguments', 'raw'),
            JSONExtractRaw(part, 'arguments')) AS args_text,
    length(args_text) AS args_bytes,
    arrayMax(arrayConcat([0], arrayMap(r -> length(r),
      arrayFilter(r -> match(r, '[A-Z]') AND match(r, '[a-z]') AND match(r, '[0-9]'),
        extractAll(replaceRegexpAll(args_text, '\\\\[nr]', ''), '[A-Za-z0-9+/_=-]{64,}')))))
      AS longest_blob_chars,
    args_bytes >= max_argument_bytes AS too_big,
    longest_blob_chars >= min_blob_chars AS has_blob
  FROM calls
)
SELECT
  TraceId                                                  AS trace_id,
  agent_id,
  countIf(too_big OR has_blob)                             AS oversized_calls,
  count()                                                  AS tool_calls,
  max(args_bytes)                                          AS max_argument_bytes_seen,
  max(longest_blob_chars)                                  AS longest_blob_chars,
  arraySort(arrayConcat(if(countIf(too_big) > 0, ['size'], []),
                        if(countIf(has_blob) > 0, ['base64'], [])))  AS reasons,
  arraySort(groupUniqArrayIf(tool_name, too_big OR has_blob))         AS tools,
  arraySort(groupUniqArrayIf(model, (too_big OR has_blob) AND model != '')) AS models,
  'trustabl.oversized_tool_arguments'                      AS rule_id,
  'low'                                                    AS severity
FROM measured
GROUP BY TraceId, agent_id
HAVING oversized_calls >= min_oversized_calls
ORDER BY trace_id, agent_id;
