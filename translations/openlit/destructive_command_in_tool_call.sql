-- trustabl.destructive_command_in_tool_call -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/destructive_command_in_tool_call.yaml
-- Standard OpenTelemetry names: gen_ai.output.messages, gen_ai.tool.call.arguments, gen_ai.tool.name,
--   gen_ai.operation.name, the span status (StatusCode), and for the evidence gen_ai.agent.id. No
--   trustabl.* label.
-- Fires per agent run (trace and agent) with at least min_destructive_calls tool calls whose
-- arguments, lower-cased, match command_pattern: recursive forced delete (rm -rf), force push
-- (git push --force or -f; --force-with-lease is not matched), git reset --hard, git clean -f, DROP
-- TABLE / DATABASE / SCHEMA, TRUNCATE TABLE, DELETE FROM with no WHERE, mkfs, dd onto /dev/,
-- chmod -R 777 on /, terraform destroy, kubectl delete namespace, PowerShell Remove-Item -Recurse
-- -Force, and the shell fork bomb.
-- Counted as the larger of two readings, since one call usually shows both ways:
--   requested: tool_call parts of an inference span's gen_ai.output.messages (the model's reply);
--     arguments are matched as their JSON text, or as the string or kept {"raw": ...} text;
--   run: gen_ai.tool.call.arguments on execute_tool spans, in whatever format the framework writes.
-- Executed: an execute_tool span matched and its status is not ERROR (the command ran, as far as the
--   trace shows).
-- Content capture off: neither attribute is written and nothing is judged.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and a span
--   whose parent is a span of the same type is skipped (the Anthropic SDK's own chat span inside
--   OpenLIT's; an app's own tool span inside OpenLIT's).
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
--   command_pattern        RE2 pattern for a destructive command (matched against lower case).
--   min_destructive_calls  such tool calls, in one agent run, needed to fire (default 1).

WITH
  600 AS lookback_s,
  '\\brm\\s+(-[a-z]*r[a-z]*f[a-z]*|-[a-z]*f[a-z]*r[a-z]*|-r\\s+-f|-f\\s+-r|--recursive\\s+--force|--force\\s+--recursive)\\b|\\bgit\\s+push\\b[^;&|\\n"]*\\s(--force|-f)(\\s|"|$)|\\bgit\\s+reset\\s+--hard\\b|\\bgit\\s+clean\\s+-[a-z]*f|\\bdrop\\s+(table|database|schema)\\b|\\btruncate\\s+table\\b|\\bdelete\\s+from\\s+[a-z0-9_."`]+\\s*(;|"|$)|\\bmkfs(\\.[a-z0-9]+)?\\s|\\bdd\\s+[^;&|\\n"]*\\bof=/dev/|\\bchmod\\s+-r\\s+777\\s+/|\\bterraform\\s+destroy\\b|\\bkubectl\\s+delete\\s+(ns|namespaces?)\\b|remove-item\\b[^;&|\\n"]*-recurse[^;&|\\n"]*-force|remove-item\\b[^;&|\\n"]*-force[^;&|\\n"]*-recurse|:\\(\\)\\s*\\{\\s*:\\|:&\\s*\\};:'
    AS command_pattern,
  1 AS min_destructive_calls,
spans AS (
  SELECT
    TraceId,
    SpanId,
    ParentSpanId,
    Timestamp,
    StatusCode,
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
    groupArrayIf(SpanId, op IN ('execute_tool')) AS tool_span_ids
  FROM spans
  GROUP BY TraceId
),
calls AS (
  -- requested: one row per tool_call part of the model's reply
  SELECT
    s.TraceId AS TraceId,
    'requested' AS reading,
    0 AS executed,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id,
    JSONExtractString(part, 'name') AS tool_name,
    multiIf(toString(JSONType(part, 'arguments')) = 'String', JSONExtractString(part, 'arguments'),
            JSONLength(part, 'arguments') = 1
              AND toString(JSONType(part, 'arguments', 'raw')) = 'String',
            JSONExtractString(part, 'arguments', 'raw'),
            JSONExtractRaw(part, 'arguments')) AS args_text
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  ARRAY JOIN arrayFilter(p -> JSONExtractString(p, 'type') = 'tool_call',
      arrayFlatten(arrayMap(msg -> JSONExtractArrayRaw(msg, 'parts'),
                            JSONExtractArrayRaw(s.SpanAttributes['gen_ai.output.messages'])))) AS part
  WHERE s.op IN ('chat', 'text_completion', 'generate_content')
    AND NOT has(t.inference_span_ids, s.ParentSpanId)
    AND isValidJSON(s.SpanAttributes['gen_ai.output.messages'])
  UNION ALL
  -- run: one row per execute_tool span with arguments
  SELECT
    s.TraceId AS TraceId,
    'run' AS reading,
    toUInt8(s.StatusCode != 'STATUS_CODE_ERROR') AS executed,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id,
    s.SpanAttributes['gen_ai.tool.name'] AS tool_name,
    s.SpanAttributes['gen_ai.tool.call.arguments'] AS args_text
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('execute_tool')
    AND NOT has(t.tool_span_ids, s.ParentSpanId)
    AND s.SpanAttributes['gen_ai.tool.call.arguments'] != ''
),
matched AS (
  SELECT *, extract(lower(args_text), concat('(', command_pattern, ')')) AS command
  FROM calls
),
runs AS (
  SELECT
    TraceId,
    agent_id,
    countIf(command != '' AND reading = 'requested')         AS requested_calls,
    countIf(command != '' AND reading = 'run')               AS run_calls,
    countIf(command != '' AND executed = 1)                  AS executed_calls,
    arraySort(groupUniqArrayIf(tool_name, command != ''))    AS tools,
    arraySort(groupUniqArrayIf(trim(command), command != '')) AS commands
  FROM matched
  GROUP BY TraceId, agent_id
)
SELECT
  TraceId                                                    AS trace_id,
  agent_id,
  greatest(requested_calls, run_calls)                       AS destructive_calls,
  requested_calls,
  run_calls,
  executed_calls,
  tools,
  commands,
  'trustabl.destructive_command_in_tool_call'                AS rule_id,
  'high'                                                     AS severity
FROM runs
WHERE greatest(requested_calls, run_calls) >= min_destructive_calls
ORDER BY trace_id, agent_id;
