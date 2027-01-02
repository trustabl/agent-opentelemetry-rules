-- trustabl.next_page_not_fetched -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/next_page_not_fetched.yaml (shadow: record without alerting)
-- Standard OpenTelemetry names: gen_ai.tool.name, gen_ai.tool.call.result, error.type,
--   gen_ai.response.finish_reasons, gen_ai.output.messages, gen_ai.operation.name, the span status.
--   Label: trustabl.exit_reason (attribute-profile.yaml), read when present.
--   For the evidence: gen_ai.agent.id of the agents whose calls are reported (each span's own, or its
--   nearest ancestor's, up to 32 levels).
-- Why shadow: often the first page is all the user asked for ("the latest order"). The rule stays silent
--   when the answer says the list is partial, but how often it fires on correct runs is not known yet.
-- Fires per run (trace) and tool when a tool result said there were more pages, the same tool was not
-- called again afterwards, and the run then answered without saying the list was partial.
-- More pages: an execute_tool span with no error.type and status not ERROR whose result is a JSON
--   object with, at the top level or one object down (keys lower-cased, "_" removed, nested keys
--   joined with "."):
--     a key in more_keys set to true (has_more, is_truncated, pagination.has_more, ...), or
--     a key in next_page_keys holding a non-empty string (next_page_token, nextCursor, next_link,
--     @odata.nextLink, links.next, response_metadata.next_cursor, ...). MCP's nextCursor counts
--     even when it is "": the MCP specification treats only a missing cursor as the end.
-- Fetched: any later call of the same tool in the trace, whatever its outcome. The rule does not read
--   whether the cursor was passed on.
-- Answered: as in soft_tool_failure_answered (finished run, root not ERROR, exit_reason absent or
--   final_answer, last inference call after the paged result, not ERROR, not asking for tools), and
--   the text of that last call's output does not match partial_pattern ("first 20", "more results",
--   "showing the top", ...). When the output text is not recorded the answer is taken as not saying so.
-- Run: the trace. One call counted once: a row repeating a (TraceId, SpanId) already read is dropped,
--   and a tool span inside another span of the same tool (an app's span inside OpenLIT's) is part of
--   that call, not a later call.
-- Content capture off: gen_ai.tool.call.result is not written and nothing is judged. With OpenLIT's
--   max_content_length set, a long page is cut short, no longer parses as JSON, and its pointer is
--   lost: leave max_content_length unset where it matters.
-- Each evaluation re-reads the window: dedupe by (trace_id, tool_name).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s         how far back to read (default 600, 10 min).
--   more_keys          boolean fields that mean more pages exist (lower case, no "_").
--   next_page_keys     string fields that hold the next page's token or link (lower case, no "_").
--   partial_pattern    RE2 pattern for an answer that says the list is partial (lower case).
--   tool_call_reasons  finish reasons that mean the model asked for tools (lower case).

WITH
  600 AS lookback_s,
  ['hasmore', 'istruncated', 'moreresults', 'pagination.hasmore', 'meta.hasmore', 'pageinfo.hasnextpage']
    AS more_keys,
  ['nextpagetoken', 'nextcursor', 'nexttoken', 'nextpage', 'nextlink', '@odata.nextlink', 'nextpageurl',
   'nextcontinuationtoken', 'links.next', 'paging.next', 'responsemetadata.nextcursor',
   'pagination.nextcursor', 'pagination.nextpagetoken', 'meta.nextcursor', 'pageinfo.endcursor'] AS next_page_keys,
  '\\b(first|top|latest|most recent) (page|\\d+|few|ten|twenty|fifty)\\b|\\bmore (results|items|records|pages|entries|matches|rows) (are |may be )?(available|remain|exist|left|not shown)|\\bthere (are|may be|were) more\\b|\\bpartial (list|results?)\\b|\\bshowing (only )?(the )?(first|top|\\d+)|\\b(only )?(the )?first page\\b|\\bnot (the )?(full|complete) (list|set)|\\bpage 1\\b'
    AS partial_pattern,
  ['tool_calls', 'tool_call', 'tool_use', 'function_call'] AS tool_call_reasons,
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
              OR arrayExists(p -> JSONExtractString(p, 'type') = 'tool_call', parts),
            arrayStringConcat(arrayMap(p -> JSONExtractString(p, 'content'),
                                       arrayFilter(p -> JSONExtractString(p, 'type') = 'text', parts)), ' ')),
           (s.Timestamp, s.SpanId))                                       AS last_call
  FROM (
    SELECT *, arrayFlatten(arrayMap(msg -> JSONExtractArrayRaw(msg, 'parts'),
                                    JSONExtractArrayRaw(SpanAttributes['gen_ai.output.messages']))) AS parts
    FROM spans
  ) AS s
  LEFT JOIN (SELECT TraceId, groupArray(SpanId) AS ids FROM spans
             WHERE op IN ('chat', 'text_completion', 'generate_content') GROUP BY TraceId) AS infs
    ON infs.TraceId = s.TraceId
  WHERE s.op IN ('chat', 'text_completion', 'generate_content')
    AND NOT has(infs.ids, s.ParentSpanId)
  GROUP BY s.TraceId
),
trees AS (
  SELECT
    TraceId,
    CAST((groupArray(SpanId), groupArray((ParentSpanId, SpanAttributes['gen_ai.agent.id']))),
         'Map(String, Tuple(String, String))') AS up_agent,
    CAST((groupArray(SpanId), groupArray((ParentSpanId, if(op IN ('execute_tool'), SpanAttributes['gen_ai.tool.name'], '')))),
         'Map(String, Tuple(String, String))') AS up
  FROM spans
  GROUP BY TraceId
),
calls AS (
  SELECT
    s.TraceId AS TraceId,
    s.Timestamp AS Timestamp,
    -- one call: an app's span inside another span of the same tool is part of it
    arrayFold((acc, i) -> (t.up[acc.1].1,
                           if(t.up[acc.1].1 != '' AND t.up[t.up[acc.1].1].2 = s.SpanAttributes['gen_ai.tool.name'],
                              t.up[acc.1].1, acc.2)),
              range(32), (s.SpanId, s.SpanId)).2                          AS call_id,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up_agent[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id,
    s.SpanAttributes['gen_ai.tool.name']                                  AS tool_name,
    s.SpanAttributes['error.type'] = '' AND s.StatusCode != 'STATUS_CODE_ERROR' AS succeeded,
    trim(s.SpanAttributes['gen_ai.tool.call.result'])                     AS result,
    arrayMap(kv -> (replaceAll(lower(kv.1), '_', ''), kv.2), JSONExtractKeysAndValuesRaw(result)) AS top,
    arrayConcat(top, arrayFlatten(arrayMap(kv -> arrayMap(x -> (concat(kv.1, '.', replaceAll(lower(x.1), '_', '')), x.2),
                                                          JSONExtractKeysAndValuesRaw(kv.2)),
                                           arrayFilter(kv -> startsWith(kv.2, '{'), top)))) AS fields,
    arrayFirst(kv -> (has(more_keys, kv.1) AND kv.2 = 'true')
                  OR (has(next_page_keys, kv.1) AND startsWith(kv.2, '"') AND (kv.2 != '""' OR kv.1 = 'nextcursor')),
               fields)                                                    AS more
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('execute_tool')
    AND tool_name != ''
),
per_call AS (
  SELECT
    TraceId,
    tool_name,
    call_id,
    min(Timestamp)                                                        AS started,
    argMin(agent_id, Timestamp)                                           AS call_agent,
    min(succeeded)                                                        AS call_ok,
    argMaxIf(more, Timestamp, more.1 != '')                               AS call_more
  FROM calls
  GROUP BY TraceId, tool_name, call_id
),
per_tool AS (
  SELECT
    TraceId,
    tool_name,
    maxIf(started, call_ok AND call_more.1 != '')                         AS last_paged,
    argMaxIf(call_more.1, started, call_ok AND call_more.1 != '')         AS more_field,
    argMaxIf(substring(call_more.2, 1, 120), started, call_ok AND call_more.1 != '') AS more_value,
    countIf(call_ok AND call_more.1 != '')                                AS paged_results,
    max(started)                                                          AS last_call_at,
    count()                                                               AS calls,
    arraySort(groupUniqArrayIf(call_agent, call_ok AND call_more.1 != '' AND call_agent != '')) AS agent_ids
  FROM per_call
  GROUP BY TraceId, tool_name
  HAVING paged_results > 0 AND last_call_at = last_paged
)
SELECT
  p.TraceId                                                               AS trace_id,
  p.tool_name                                                             AS tool_name,
  p.more_field                                                            AS more_field,
  p.more_value                                                            AS more_value,
  p.agent_ids                                                             AS agent_ids,
  p.calls                                                                 AS calls,
  p.last_paged                                                            AS paged_at,
  i.last_call.1                                                           AS answered_at,
  substring(i.last_call.4, 1, 200)                                        AS answer_text,
  'trustabl.next_page_not_fetched'                                        AS rule_id,
  'low'                                                                   AS severity
FROM per_tool AS p
INNER JOIN roots AS r ON r.TraceId = p.TraceId
INNER JOIN inference AS i ON i.TraceId = p.TraceId
WHERE r.root_status != 'STATUS_CODE_ERROR'
  AND r.exit_reason IN ('', 'final_answer')
  AND i.last_call.1 > p.last_paged
  AND NOT i.last_call.2
  AND NOT i.last_call.3
  AND NOT match(lower(i.last_call.4), partial_pattern)
ORDER BY trace_id, tool_name;
