-- trustabl.soft_tool_failure_answered -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/soft_tool_failure_answered.yaml
-- Standard OpenTelemetry names: gen_ai.tool.name, gen_ai.tool.call.result, error.type,
--   gen_ai.response.finish_reasons, gen_ai.output.messages, gen_ai.operation.name, mcp.method.name,
--   the span status (StatusCode, StatusMessage). OpenLIT's MCP span names: mcp.operation.name,
--   mcp.request.payload, mcp.response.payload. Labels: trustabl.tool.error_class, trustabl.exit_reason,
--   trustabl.run_id (attribute-profile.yaml), read when present.
--   For the evidence: gen_ai.agent.id of the agents whose calls are reported (each span's own, or its
--   nearest ancestor's, up to 32 levels).
-- Fires per run (trace) and tool when a tool call failed in a way error.type does not show, the same
-- tool never succeeded after it, and the run then answered.
-- A soft failure is a tool call with no error.type where any of these holds:
--   status    the span's status is ERROR (OpenLIT's MCP wrapper, an app that sets only the status);
--   label     trustabl.tool.error_class is set to anything but empty (empty results are the
--             empty_tool_result_answered rule's);
--   result    the recorded result says it failed: a JSON object whose top-level isError / is_error is
--             true, or success or ok is false; or an error envelope: a top-level error that is an
--             object or a non-empty string, and no other top-level field with a value outside
--             envelope_keys (so {"error": "not found"} counts, and a job lookup's {"job": 7,
--             "error": "OOM"} does not: the tool worked and reports another thing's error); or a
--             status in failed_statuses (none by default, for the same reason); or plain text that
--             starts with "Error:", "Failed:", "Exception:" or a Python traceback. Keys are compared
--             lower-cased with "_" removed.
-- Tool calls read: execute_tool spans with no error.type (a failed execute_tool with error.type set is
--   tool_error_result_answered's), and MCP tools/call spans (mcp.method.name = tools/call, or OpenLIT's
--   mcp.operation.name = tools_call) that are not execute_tool spans, whatever their error.type, since
--   no tool rule reads them (the MCP Python SDK's own span sets error.type = tool_error on isError). For an
--   MCP span the tool name is gen_ai.tool.name, else the name in the request payload, else the span
--   name's last word ("tools/call refund"); its result is gen_ai.tool.call.result, else OpenLIT's
--   mcp.response.payload.
-- Resolved: a later call of the same tool (by start time) that succeeded: no error.type, status not
--   ERROR, no error_class, and no failing result.
-- Answered: the run has finished (its trace has a root span, ParentSpanId = '', inside the lookback)
--   and did not end in error (root status not ERROR; trustabl.exit_reason, when the root has it, is
--   final_answer); its last inference call (chat, text_completion, generate_content; by start time, an
--   inference span inside another not counted) started after the failure, is not ERROR and did not
--   ask for tools (no finish reason in tool_call_reasons and no tool_call part in its output).
-- Run: the trace. Not per agent: a sub-agent's unresolved failure still reached the run's answer.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and a tool
--   span inside another span of the same tool (an app's span inside OpenLIT's, the MCP SDK's span and
--   OpenLIT's second span inside OpenLIT's first) is part of that call: the call failed softly when any
--   of its spans did, and succeeded when none failed.
-- Content capture off: gen_ai.tool.call.result is not written and only the status and label tests
--   apply. With OpenLIT's max_content_length set, a long result cut short no longer parses as JSON
--   and only the text test applies to it.
-- Each evaluation re-reads the window: dedupe by (trace_id, tool_name).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s          how far back to read (default 600, 10 min).
--   failed_statuses     values of a top-level "status" field that mean the call itself failed (lower
--                       case; default none). Add 'error', 'failed' if your tools wrap results that way.
--   envelope_keys       top-level fields an error envelope may carry beside error (lower case, no "_").
--   text_error_pattern  RE2 pattern for a plain-text result that reports a failure (lower case).
--   tool_call_reasons   finish reasons that mean the model asked for tools (lower case).

WITH
  600 AS lookback_s,
  CAST([], 'Array(String)') AS failed_statuses,
  ['error', 'errors', 'message', 'code', 'status', 'statuscode', 'detail', 'details', 'type', 'title',
   'iserror', 'ok', 'success', 'requestid', 'traceid', 'content', 'structuredcontent', 'meta', 'resulttype']
    AS envelope_keys,
  '^(error|failed|failure|exception)\\s*[:!-]|^traceback \\(most recent call last\\)' AS text_error_pattern,
  ['tool_calls', 'tool_call', 'tool_use', 'function_call'] AS tool_call_reasons,
spans AS (
  SELECT
    TraceId,
    SpanId,
    ParentSpanId,
    Timestamp,
    SpanName,
    StatusCode,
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
roots AS (
  SELECT
    TraceId,
    argMin(StatusCode, (Timestamp, SpanId))                               AS root_status,
    argMin(SpanAttributes['trustabl.exit_reason'], (Timestamp, SpanId))   AS exit_reason
  FROM spans
  WHERE ParentSpanId = ''
  GROUP BY TraceId
),
inference AS (
  SELECT
    s.TraceId AS TraceId,
    argMax((s.Timestamp,
            s.StatusCode = 'STATUS_CODE_ERROR',
            hasAny(arrayMap(x -> lower(trim(x)),
                     if(isValidJSON(s.SpanAttributes['gen_ai.response.finish_reasons']),
                        JSONExtract(s.SpanAttributes['gen_ai.response.finish_reasons'], 'Array(String)'),
                        arrayFilter(x -> x != '', splitByChar(',', s.SpanAttributes['gen_ai.response.finish_reasons'])))),
                   tool_call_reasons)
              OR arrayExists(p -> JSONExtractString(p, 'type') = 'tool_call',
                   arrayFlatten(arrayMap(msg -> JSONExtractArrayRaw(msg, 'parts'),
                                         JSONExtractArrayRaw(s.SpanAttributes['gen_ai.output.messages']))))),
           (s.Timestamp, s.SpanId))                                       AS last_call
  FROM spans AS s
  LEFT JOIN (SELECT TraceId, groupArray(SpanId) AS ids FROM spans
             WHERE op IN ('chat', 'text_completion', 'generate_content') GROUP BY TraceId) AS infs
    ON infs.TraceId = s.TraceId
  WHERE s.op IN ('chat', 'text_completion', 'generate_content')
    AND NOT has(infs.ids, s.ParentSpanId)
  GROUP BY s.TraceId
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
  WHERE op IN ('execute_tool') OR is_mcp_call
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
    n.Timestamp AS Timestamp,
    n.tool_name AS tool_name,
    -- one call: an app's span, or an SDK's, inside another span of the same tool is part of it
    arrayFold((acc, i) -> (t.up[acc.1].1,
                           if(t.up[acc.1].1 != '' AND t.up[t.up[acc.1].1].2 = n.tool_name, t.up[acc.1].1, acc.2)),
              range(32), (n.SpanId, n.SpanId)).2                          AS call_id,
    if(n.SpanAttributes['gen_ai.agent.id'] != '', n.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up_agent[acc.1]), range(32), (n.ParentSpanId, '')).2)
      AS agent_id,
    n.is_mcp_call AS is_mcp_call,
    if(n.SpanAttributes['gen_ai.tool.call.result'] != '', n.SpanAttributes['gen_ai.tool.call.result'],
       n.SpanAttributes['mcp.response.payload'])                          AS result,
    arrayMap(kv -> (replaceAll(lower(kv.1), '_', ''), kv.2), JSONExtractKeysAndValuesRaw(result)) AS fields,
    n.StatusCode = 'STATUS_CODE_ERROR'                                    AS f_status,
    n.SpanAttributes['trustabl.tool.error_class'] NOT IN ('', 'empty')    AS f_label,
    arrayExists(kv -> (kv.1 = 'iserror' AND kv.2 = 'true')
                   OR (kv.1 IN ('success', 'ok') AND kv.2 = 'false')
                   OR (kv.1 = 'status' AND has(failed_statuses, lower(JSONExtractString(kv.2))))
                   OR (kv.1 = 'error' AND (startsWith(kv.2, '{') OR (startsWith(kv.2, '"') AND kv.2 != '""'))
                       AND NOT arrayExists(x -> x.1 IN ('success', 'ok') AND x.2 = 'true', fields)
                       AND NOT arrayExists(x -> NOT has(envelope_keys, x.1)
                                                AND x.2 NOT IN ('null', '""', '[]', '{}'), fields)),
                fields)
      OR (length(fields) = 0 AND match(lower(trim(result)), text_error_pattern)) AS f_result,
    n.SpanAttributes['error.type']                                        AS error_type,
    ((n.is_mcp_call AND n.op != 'execute_tool') OR error_type = '') AND (f_status OR f_label OR f_result) AS soft,
    error_type != '' OR f_status OR f_label OR f_result                   AS failed,
    multiIf(f_result, 'result', f_label, 'label', 'status')               AS how,
    multiIf(f_status AND n.StatusMessage != '', n.StatusMessage,
            f_label, concat('error_class=', n.SpanAttributes['trustabl.tool.error_class']),
            substring(result, 1, 200))                                    AS failure_text
  FROM named AS n
  INNER JOIN trees AS t ON t.TraceId = n.TraceId
  WHERE n.tool_name != ''
),
per_call AS (
  SELECT
    TraceId,
    tool_name,
    call_id,
    min(Timestamp)                                                        AS started,
    max(soft)                                                             AS call_soft,
    max(failed)                                                           AS call_failed,
    groupUniqArrayIf(how, soft)                                           AS call_how,
    argMinIf(failure_text, Timestamp, soft)                               AS call_failure_text,
    argMin(agent_id, Timestamp)                                           AS call_agent
  FROM calls
  GROUP BY TraceId, tool_name, call_id
),
per_tool AS (
  SELECT
    TraceId,
    tool_name,
    countIf(call_soft)                                                    AS soft_failures,
    maxIf(started, call_soft)                                             AS last_failed,
    maxIf(started, NOT call_failed)                                       AS last_ok,
    argMaxIf(call_failure_text, started, call_soft)                       AS failure_text,
    arraySort(arrayDistinct(arrayFlatten(groupArrayIf(call_how, call_soft)))) AS how,
    arraySort(groupUniqArrayIf(call_agent, call_soft AND call_agent != '')) AS agent_ids
  FROM per_call
  GROUP BY TraceId, tool_name
  HAVING soft_failures > 0 AND last_ok <= last_failed
)
SELECT
  p.TraceId                                                               AS trace_id,
  p.tool_name                                                             AS tool_name,
  p.soft_failures                                                         AS soft_failures,
  p.how                                                                   AS how,
  p.failure_text                                                          AS failure_text,
  p.agent_ids                                                             AS agent_ids,
  p.last_failed                                                           AS last_failed_at,
  i.last_call.1                                                           AS answered_at,
  'trustabl.soft_tool_failure_answered'                                   AS rule_id,
  'medium'                                                                AS severity
FROM per_tool AS p
INNER JOIN roots AS r ON r.TraceId = p.TraceId
INNER JOIN inference AS i ON i.TraceId = p.TraceId
WHERE r.root_status != 'STATUS_CODE_ERROR'
  AND r.exit_reason IN ('', 'final_answer')
  AND i.last_call.1 > p.last_failed
  AND NOT i.last_call.2
  AND NOT i.last_call.3
ORDER BY trace_id, tool_name;
