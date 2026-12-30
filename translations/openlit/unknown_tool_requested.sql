-- trustabl.unknown_tool_requested -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/unknown_tool_requested.yaml
-- Standard OpenTelemetry names: gen_ai.output.messages, gen_ai.tool.definitions, error.type, the
--   span status message (StatusMessage), gen_ai.operation.name, and for the evidence
--   gen_ai.request.model, gen_ai.agent.id.
--   OpenLIT's own names: gen_ai.agent.handoffs (the agent's handoff targets) and gen_ai.tool.name on
--   an inference span (the tools it asked for, comma-joined). No trustabl.* label.
-- Fires per agent run (trace and agent) in which the model asked for tools the agent was not
-- offered at least min_unknown_requests times, counted as the larger of:
--   names: tool names an inference span (chat, text_completion or generate_content) asked for that
--     are not among the tools offered (below);
--   errors: spans other than execute_tool whose error.type or status message, lower-cased, matches
--     not_found_pattern. The OpenAI Agents SDK marks the turn "Tool not found" whether it stops the
--     run (the default) or returns the error to the model. This reads with content capture off, and
--     when OpenLIT kept only one of several tool calls in a reply (its Responses API path records
--     the last function_call only).
--   The larger, not the sum: the same request usually shows both ways.
-- Asked for: the names of the tool_call parts of gen_ai.output.messages or, when that attribute is
--   missing or not JSON, the inference span's gen_ai.tool.name split on ", ".
-- Offered: the inference span's own gen_ai.tool.definitions when it has that attribute; otherwise
--   the nearest ancestor (by ParentSpanId, up to 32 levels) that is an agent span (it carries
--   gen_ai.agent.id, gen_ai.tool.definitions or gen_ai.agent.handoffs): the names in its
--   gen_ai.tool.definitions ("name", or "function"."name" in the provider's format), plus each name
--   in gen_ai.agent.handoffs and the tool the OpenAI Agents SDK makes for it (transfer_to_ and the
--   name lower-cased, with characters other than a-z, 0-9 and _ turned into _).
-- Names not judged (no row, not a pass): an inference span with no offered list (the agent span has
--   neither attribute: content capture is off, or the agent has no tools and no handoffs), or whose
--   list has max_listed_tools names or more (OpenLIT 1.45.1 writes at most 20 of each, so a longer
--   list is cut short).
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   inference span whose parent is also an inference span is skipped (the Anthropic Python SDK's
--   own chat span inside OpenLIT's; the outer counts).
-- Group: each span's own gen_ai.agent.id or, when it is empty, that of its nearest ancestor that
--   has one; OpenLIT 1.45.1 writes a new id for every agent run, on its invoke_agent span only.
--   Spans with no agent above them form one group per trace.
-- A run still in progress can fire, and each evaluation re-reads the window: dedupe by
--   (trace_id, agent_id).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s            how far back to read (default 600, 10 min).
--   not_found_pattern     RE2 pattern for a "no such tool" error (matched against lower-case text).
--   min_unknown_requests  requests for tools not offered, in one agent run, needed to fire (default 1).
--   max_listed_tools      an offered list this long or longer may be cut short and is not judged
--                         (default 20, OpenLIT's cap).

WITH
  600 AS lookback_s,
  1 AS min_unknown_requests,
  'tool not found|tool [^ ]+ not found|unknown tool|no tool named' AS not_found_pattern,
  20 AS max_listed_tools,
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
    CAST((groupArray(SpanId), groupArray((ParentSpanId,
            toUInt8(SpanAttributes['gen_ai.agent.id'] != ''
                    OR mapContains(SpanAttributes, 'gen_ai.tool.definitions')
                    OR mapContains(SpanAttributes, 'gen_ai.agent.handoffs')),
            SpanAttributes['gen_ai.tool.definitions'], SpanAttributes['gen_ai.agent.handoffs']))),
         'Map(String, Tuple(String, UInt8, String, String))') AS scopes,
    groupArrayIf(SpanId, op IN ('chat', 'text_completion', 'generate_content')) AS same_type_span_ids
  FROM spans
  GROUP BY TraceId
),
inference AS (
  SELECT
    s.TraceId AS TraceId,
    s.SpanId AS SpanId,
    s.SpanAttributes['gen_ai.request.model'] AS model,
    s.SpanAttributes['gen_ai.output.messages'] AS out,
    s.SpanAttributes['gen_ai.tool.name'] AS tool_name_list,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id,
    -- the nearest agent span above (cur, found): stops at the first span whose flag is set
    arrayFold((acc, i) -> if(acc.2 != '' OR acc.1 = '', acc,
                             if(t.scopes[acc.1].2 = 1, (acc.1, acc.1), (t.scopes[acc.1].1, ''))),
              range(32), (s.ParentSpanId, '')).2 AS scope_span_id,
    mapContains(s.SpanAttributes, 'gen_ai.tool.definitions') AS own_list,
    if(own_list, s.SpanAttributes['gen_ai.tool.definitions'], t.scopes[scope_span_id].3) AS defs_json,
    if(own_list, '', t.scopes[scope_span_id].4) AS handoffs_json
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('chat', 'text_completion', 'generate_content')
    AND NOT has(t.same_type_span_ids, s.ParentSpanId)
),
parsed AS (
  SELECT
    TraceId,
    SpanId,
    model,
    agent_id,
    arrayFilter(x -> x != '',
      arrayMap(d -> if(JSONExtractString(d, 'name') != '', JSONExtractString(d, 'name'),
                       JSONExtractString(d, 'function', 'name')),
               JSONExtractArrayRaw(defs_json))) AS offered_tools,
    arrayFilter(x -> x != '',
      arrayMap(h -> if(JSONType(h) = 'String', JSONExtractString(h), JSONExtractString(h, 'name')),
               JSONExtractArrayRaw(handoffs_json))) AS handoffs,
    arrayConcat(offered_tools, handoffs,
      arrayMap(h -> concat('transfer_to_', replaceRegexpAll(lower(h), '[^a-z0-9_]', '_')), handoffs))
      AS known,
    if(isValidJSON(out),
       arrayMap(p -> JSONExtractString(p, 'name'),
         arrayFilter(p -> JSONExtractString(p, 'type') = 'tool_call',
           arrayFlatten(arrayMap(msg -> JSONExtractArrayRaw(msg, 'parts'), JSONExtractArrayRaw(out))))),
       arrayFilter(x -> x != '', arrayMap(x -> trim(x), splitByString(', ', tool_name_list))))
      AS requested
  FROM inference
),
judged AS (
  SELECT
    TraceId,
    agent_id,
    model,
    offered_tools,
    known,
    arrayFilter(n -> n != '' AND NOT has(known, n), requested) AS unknown
  FROM parsed
  WHERE (length(offered_tools) > 0 OR length(handoffs) > 0)
    AND length(offered_tools) < max_listed_tools
    AND length(handoffs) < max_listed_tools
),
not_found AS (
  SELECT
    s.TraceId AS TraceId,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id,
    count() AS errors
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op NOT IN ('execute_tool')
    AND (match(lower(s.SpanAttributes['error.type']), not_found_pattern)
         OR match(lower(s.StatusMessage), not_found_pattern))
  GROUP BY TraceId, agent_id
),
by_name AS (
  SELECT
    TraceId,
    agent_id,
    sum(length(unknown))                               AS name_requests,
    groupUniqArrayArray(unknown)                       AS unknown_tools,
    groupUniqArrayArray(known)                         AS offered_tools,
    count()                                            AS judged_calls,
    groupUniqArrayIf(model, model != '')               AS models
  FROM judged
  GROUP BY TraceId, agent_id
)
SELECT
  if(n.TraceId != '', n.TraceId, e.TraceId)              AS trace_id,
  if(n.TraceId != '', n.agent_id, e.agent_id)            AS agent_id,
  greatest(n.name_requests, e.errors)                    AS unknown_requests,
  n.name_requests                                        AS unknown_by_name,
  e.errors                                               AS not_found_errors,
  arraySort(n.unknown_tools)                             AS unknown_tools,
  arraySort(n.offered_tools)                             AS offered_tools,
  n.judged_calls                                         AS inference_calls,
  arraySort(n.models)                                    AS models,
  'trustabl.unknown_tool_requested'                      AS rule_id,
  'high'                                                 AS severity
FROM by_name AS n
FULL OUTER JOIN not_found AS e ON n.TraceId = e.TraceId AND n.agent_id = e.agent_id
WHERE greatest(n.name_requests, e.errors) >= min_unknown_requests
ORDER BY trace_id, agent_id;
