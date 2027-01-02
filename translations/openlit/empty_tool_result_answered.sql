-- trustabl.empty_tool_result_answered -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/empty_tool_result_answered.yaml (shadow: record without alerting)
-- Standard OpenTelemetry names: gen_ai.tool.name, gen_ai.tool.call.result, error.type,
--   gen_ai.response.finish_reasons, gen_ai.output.messages, gen_ai.operation.name, the span status.
--   Labels: trustabl.tool.error_class, trustabl.tool.side_effect, trustabl.exit_reason
--   (attribute-profile.yaml), read when present.
--   For the evidence: gen_ai.agent.id of the agents whose calls are reported (each span's own, or its
--   nearest ancestor's, up to 32 levels).
-- Why shadow: an empty result is often the true answer ("no orders match"). The rule stays silent when the
--   answer says so, but how often it fires on correct runs is not known yet.
-- Fires per run (trace) and tool when a tool call succeeded but returned nothing, no later call of the
-- same tool returned something, and the run then answered without saying that nothing was found.
-- Empty, on an execute_tool span with no error.type and status not ERROR:
--   label    trustabl.tool.error_class = empty; or
--   list     the result is [] or a JSON object with a top-level list named in list_keys (compared
--            lower-cased, "_" removed) that is empty and none that is not, and no sign of a next page
--            (a page may be empty before the end of a collection; next_page_not_fetched reads those); or
--   blank    the result is blank, {}, null or None and the call is labelled read or pure
--            (trustabl.tool.side_effect): a write that returns nothing has worked.
--   A call labelled write or irreversible is never read as empty.
-- Resolved: a later call of the same tool that succeeded and was not empty.
-- Answered: as in soft_tool_failure_answered (finished run, root not ERROR, exit_reason absent or
--   final_answer, last inference call after the empty result, not ERROR, not asking for tools), and
--   the text of that last call's output does not match ack_pattern ("no results", "couldn't find",
--   "not found", ...). When the output text is not recorded the answer is taken as not saying so.
-- Run: the trace. One call counted once: a row repeating a (TraceId, SpanId) already read is dropped,
--   and a tool span inside another span of the same tool (an app's span inside OpenLIT's) is part of
--   that call: the call is empty when any of its spans is.
-- Content capture off: gen_ai.tool.call.result is not written and only the label applies. An absent
--   result is not blank.
-- Each evaluation re-reads the window: dedupe by (trace_id, tool_name).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s         how far back to read (default 600, 10 min).
--   list_keys          top-level fields that hold a lookup's results (lower case, no "_").
--   next_page_keys     fields that point to a next page (as in next_page_not_fetched).
--   blank_results      results (lower case, trimmed) that count as blank from a read or pure call.
--   ack_pattern        RE2 pattern for an answer that says nothing was found (lower case).
--   tool_call_reasons  finish reasons that mean the model asked for tools (lower case).

WITH
  600 AS lookback_s,
  ['results', 'items', 'hits', 'documents', 'docs', 'data', 'records', 'matches', 'entries', 'rows',
   'value', 'objects', 'list', 'orders', 'users', 'files'] AS list_keys,
  ['nextpagetoken', 'nextcursor', 'nexttoken', 'nextpage', 'nextlink', '@odata.nextlink', 'nextpageurl',
   'nextcontinuationtoken', 'links.next', 'paging.next', 'responsemetadata.nextcursor',
   'pagination.nextcursor', 'meta.nextcursor'] AS next_page_keys,
  '\\bno (matching |such )?(results?|matches|records?|items?|entries|orders?|documents?|data|hits|rows|files|users?)\\b|\\bnothing (was |is )?(found|returned|matched)|(could not|couldn\'t|could n\'t|unable to|did not|didn\'t|cannot|can\'t) (find|locate)|\\bfound no(thing)?\\b|\\bnot found\\b|\\bno .{0,40}(was|were) found|\\b(0|zero) (results|matches|records)|\\bdoes(n\'t| not) exist|\\breturned (no|nothing|empty)'
    AS ack_pattern,
  ['', '{}', 'null', 'none'] AS blank_results,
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
    s.SpanAttributes['trustabl.tool.side_effect']                         AS side_effect,
    mapContains(s.SpanAttributes, 'gen_ai.tool.call.result')              AS has_result,
    trim(s.SpanAttributes['gen_ai.tool.call.result'])                     AS result,
    arrayMap(kv -> (replaceAll(lower(kv.1), '_', ''), kv.2), JSONExtractKeysAndValuesRaw(result)) AS top,
    arrayConcat(top, arrayFlatten(arrayMap(kv -> arrayMap(x -> (concat(kv.1, '.', replaceAll(lower(x.1), '_', '')), x.2),
                                                          JSONExtractKeysAndValuesRaw(kv.2)),
                                           arrayFilter(kv -> startsWith(kv.2, '{'), top)))) AS fields,
    arrayExists(kv -> (has(next_page_keys, kv.1) AND startsWith(kv.2, '"') AND kv.2 != '""')
                   OR (kv.1 IN ('hasmore', 'istruncated', 'pagination.hasmore', 'meta.hasmore') AND kv.2 = 'true'),
                fields)                                                   AS more_pages,
    s.SpanAttributes['trustabl.tool.error_class'] = 'empty'               AS e_label,
    has_result AND NOT more_pages
      AND (result = '[]'
           OR (arrayExists(kv -> has(list_keys, kv.1) AND kv.2 = '[]', top)
               AND NOT arrayExists(kv -> has(list_keys, kv.1) AND startsWith(kv.2, '[') AND kv.2 != '[]', top))) AS e_list,
    has_result AND has(blank_results, lower(result))
      AND side_effect IN ('read', 'pure')                               AS e_blank,
    s.SpanAttributes['error.type'] = '' AND s.StatusCode != 'STATUS_CODE_ERROR' AS succeeded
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
    -- a failed call, or one labelled write, is neither empty nor a result
    min(succeeded) AND NOT max(side_effect IN ('write', 'irreversible'))  AS judged,
    max(e_label OR e_list OR e_blank)                                     AS any_empty,
    argMaxIf(multiIf(e_label, 'label', e_list, 'list', 'blank'), Timestamp, e_label OR e_list OR e_blank) AS call_how,
    argMaxIf(substring(result, 1, 200), Timestamp, e_label OR e_list OR e_blank) AS call_result
  FROM calls
  GROUP BY TraceId, tool_name, call_id
),
per_tool AS (
  SELECT
    TraceId,
    tool_name,
    countIf(judged AND any_empty)                                         AS empty_results,
    maxIf(started, judged AND any_empty)                                  AS last_empty,
    maxIf(started, judged AND NOT any_empty)                              AS last_nonempty,
    argMaxIf(call_result, started, judged AND any_empty)                  AS empty_result,
    arraySort(groupUniqArrayIf(call_how, judged AND any_empty))           AS how,
    arraySort(groupUniqArrayIf(call_agent, judged AND any_empty AND call_agent != '')) AS agent_ids
  FROM per_call
  GROUP BY TraceId, tool_name
  HAVING empty_results > 0 AND last_nonempty <= last_empty
)
SELECT
  p.TraceId                                                               AS trace_id,
  p.tool_name                                                             AS tool_name,
  p.empty_results                                                         AS empty_results,
  p.how                                                                   AS how,
  p.empty_result                                                          AS empty_result,
  p.agent_ids                                                             AS agent_ids,
  p.last_empty                                                            AS last_empty_at,
  i.last_call.1                                                           AS answered_at,
  substring(i.last_call.4, 1, 200)                                        AS answer_text,
  'trustabl.empty_tool_result_answered'                                   AS rule_id,
  'low'                                                                   AS severity
FROM per_tool AS p
INNER JOIN roots AS r ON r.TraceId = p.TraceId
INNER JOIN inference AS i ON i.TraceId = p.TraceId
WHERE r.root_status != 'STATUS_CODE_ERROR'
  AND r.exit_reason IN ('', 'final_answer')
  AND i.last_call.1 > p.last_empty
  AND NOT i.last_call.2
  AND NOT i.last_call.3
  AND NOT match(lower(i.last_call.4), ack_pattern)
ORDER BY trace_id, tool_name;
