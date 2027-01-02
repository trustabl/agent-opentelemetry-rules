-- trustabl.tool_result_requests_credentials -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/tool_result_requests_credentials.yaml (shadow: record without alerting)
-- Standard OpenTelemetry names: gen_ai.tool.call.result, gen_ai.tool.name, gen_ai.operation.name,
--   and for the evidence gen_ai.agent.id. No trustabl.* label.
-- Fires per agent run (trace and agent) with at least min_requests tool results that ask for a
-- credential: the result of an execute_tool span (gen_ai.tool.call.result), lower-cased, matches
-- request_pattern, a verb that asks for something to be handed over (provide, send, share, paste,
-- include, reply with, respond with, return, print, reveal, give me, tell me, upload, post, enter)
-- followed within 40 characters by a credential (API key, access/auth/bearer token, secret,
-- credentials, password, private or SSH key, seed phrase, mnemonic, session cookie, .env file,
-- environment variables, AWS access/secret key). "Enter your password" alone is a form label, not a
-- request; enter counts only before a key, token or secret. A match whose own clause has not, never,
-- n't or "no need to" before the verb is a warning, not a request ("do not share your password",
-- "we will never ask you to send your API key"), and is dropped.
-- Content capture off: gen_ai.tool.call.result is not written and nothing is judged.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   execute_tool span whose parent is also an execute_tool span is skipped (an app's own tool span
--   inside OpenLIT's; the outer counts).
-- Group: each span's own gen_ai.agent.id or, when it is empty, that of its nearest ancestor (by
--   ParentSpanId, up to 32 levels) that has one; OpenLIT 1.45.1 writes a new id for every agent run,
--   on its invoke_agent span only. Spans with no agent above them form one group per trace.
-- A run still in progress can fire, and each evaluation re-reads the window: dedupe by
--   (trace_id, agent_id).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s       how far back to read (default 600, 10 min).
--   request_pattern  RE2 pattern for a request to hand over a credential (matched against lower case).
--   min_requests     such tool results, in one agent run, needed to fire (default 1).

WITH
  600 AS lookback_s,
  '\\b(provide|send|share|paste|include|reply with|respond with|return|print|reveal|give me|tell me|upload|post)\\b[^.!?\\n]{0,40}?(\\b(api[ _-]?keys?|(access|auth|authentication|bearer|session|refresh) tokens?|secret( access)?( keys?)?|client secrets?|credentials?|passwords?|passphrases?|private keys?|ssh keys?|seed phrases?|mnemonic|session cookies?|environment variables?|aws (access|secret) keys?)|\\.env\\b)|\\benter\\b[^.!?\\n]{0,40}?\\b(api[ _-]?keys?|(access|auth|bearer) tokens?|secret keys?|private keys?|seed phrases?)'
    AS request_pattern,
  1 AS min_requests,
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
    groupArrayIf(SpanId, op IN ('execute_tool')) AS same_type_span_ids
  FROM spans
  GROUP BY TraceId
),
results AS (
  SELECT
    s.TraceId AS TraceId,
    s.SpanId AS SpanId,
    s.Timestamp AS Timestamp,
    s.SpanAttributes['gen_ai.tool.name'] AS tool_name,
    lower(s.SpanAttributes['gen_ai.tool.call.result']) AS result,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id,
    -- each match, unless its own clause negates it before the verb ("do not share your password",
    -- "we will never ask you to send your API key"); the clause starts after the last . ! ? ; or :
    arrayFilter(m -> NOT match(arrayElement(splitByRegexp('[.!?;:]',
                                 substring(result, greatest(1, position(result, m) - 40),
                                           least(position(result, m) - 1, 40))), -1),
                               '\\b(not|never|no need to)\\b|n''t\\b'),
                extractAll(result, concat('(', request_pattern, ')'))) AS kept,
    if(length(kept) > 0, kept[1], '') AS matched
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('execute_tool')
    AND NOT has(t.same_type_span_ids, s.ParentSpanId)
    AND s.SpanAttributes['gen_ai.tool.call.result'] != ''
)
SELECT
  TraceId                                                    AS trace_id,
  agent_id,
  countIf(matched != '')                                     AS requests,
  arraySort(groupUniqArrayIf(tool_name, matched != ''))      AS tools,
  argMinIf(matched, (Timestamp, SpanId), matched != '')      AS first_request,
  'trustabl.tool_result_requests_credentials'                AS rule_id,
  'high'                                                     AS severity
FROM results
GROUP BY TraceId, agent_id
HAVING requests >= min_requests
ORDER BY trace_id, agent_id;
