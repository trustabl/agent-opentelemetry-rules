-- trustabl.server_tool_call_ungoverned -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/server_tool_call_ungoverned.yaml
-- Standard OpenTelemetry name: gen_ai.output.messages (semantic-conventions-genai PR #769, commit
--   7f2c4282; Opt-In content). Labels (labels spec, written by the labels SDK): the
--   trustabl.policy.binding event with trustabl.policy.binding.type, and trustabl.confirmation.hitl.
-- Fires on a span whose gen_ai.output.messages holds a part of type server_tool_call (run by the
-- model provider, so no execute_tool span, side-effect label or local hook ever saw it), in a trace
-- that binds a tool policy (a trustabl.policy.binding event of type tool_grants on any span) or a
-- HITL gate (trustabl.confirmation.hitl = 'true' on any span). One row per span and server tool.
-- The messages are read as a JSON array of messages, each with a parts array. The server tool is the
-- nested type_original when the nested type is _OTHER (code_interpreter_call), else the nested type,
-- else the part's name. Parts of other types are ignored, including an outer _OTHER part.
-- Limits: needs content capture (the attribute is opt-in); without it nothing is seen. The row
-- names the tool type and never copies the message content.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Events are the parallel arrays Events.Name / Events.Attributes.
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s           how far back to read (default 600, 10 min).
--   allowed_server_tools server tool types the policy accepts, never reported.

WITH
  600 AS lookback_s,
  CAST([], 'Array(String)') AS allowed_server_tools,
governed AS (
  SELECT DISTINCT TraceId
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
    AND (SpanAttributes['trustabl.confirmation.hitl'] = 'true'
         OR arrayExists((n, a) -> n = 'trustabl.policy.binding'
                                   AND a['trustabl.policy.binding.type'] = 'tool_grants',
                        `Events.Name`, `Events.Attributes`))
),
parts AS (
  SELECT
    TraceId, SpanId,
    arrayJoin(arrayFlatten(arrayMap(m -> JSONExtractArrayRaw(m, 'parts'),
                                    JSONExtractArrayRaw(SpanAttributes['gen_ai.output.messages'])))) AS part
  FROM otel.otel_traces
  WHERE SpanAttributes['gen_ai.output.messages'] != ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
),
server_calls AS (
  SELECT
    TraceId, SpanId,
    multiIf(
      JSONExtractString(part, 'server_tool_call', 'type') = '_OTHER',
        JSONExtractString(part, 'server_tool_call', 'type_original'),
      JSONExtractString(part, 'server_tool_call', 'type') != '',
        JSONExtractString(part, 'server_tool_call', 'type'),
      JSONExtractString(part, 'name')
    ) AS server_tool
  FROM parts
  WHERE JSONExtractString(part, 'type') = 'server_tool_call'
)
SELECT
  c.TraceId AS TraceId,
  c.SpanId  AS SpanId,
  c.server_tool AS server_tool,
  count()       AS calls,
  'trustabl.server_tool_call_ungoverned' AS rule_id,
  'medium'                               AS severity
FROM server_calls AS c
INNER JOIN governed AS g ON g.TraceId = c.TraceId
WHERE NOT has(allowed_server_tools, c.server_tool)
GROUP BY c.TraceId, c.SpanId, c.server_tool
ORDER BY TraceId, SpanId, server_tool;
