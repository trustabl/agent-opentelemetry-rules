-- trustabl.side_effect_retried_after_unknown_outcome -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/side_effect_retried_after_unknown_outcome.yaml
-- Labels read: trustabl.tool.side_effect, trustabl.tool.input_fp, trustabl.tool.error_class,
--   trustabl.run_id (all defined in attribute-profile.yaml; set by the app's labels SDK).
-- Standard OpenTelemetry names: gen_ai.tool.name, gen_ai.tool.call.arguments, error.type,
--   gen_ai.operation.name, the span status (StatusCode, StatusMessage), and for the evidence
--   gen_ai.agent.id.
-- Fires per run and call when a tool call labelled as a write (trustabl.tool.side_effect in
-- side_effect_classes) failed in a way that leaves its outcome unknown, and the same call was made
-- again later in the same run with no state check in between and no idempotency key.
-- Unknown outcome: the call failed (status ERROR, error.type or trustabl.tool.error_class set) and
--   either trustabl.tool.error_class is in unknown_outcome_classes (timeout, 5xx), or error.type or
--   the status message, lower-cased, matches unknown_outcome_pattern (timeouts, 502/503/504, a
--   connection reset or closed mid-request). A refusal (4xx, auth, schema) is a known outcome: nothing
--   happened, and a retry cannot do it twice.
-- The same call: same gen_ai.tool.name and same trustabl.tool.input_fp or, when the span has no
--   fingerprint, the same gen_ai.tool.call.arguments text. A span with neither is not judged.
-- State check: any execute_tool call in the same run that starts after the failed call and before the
--   retry, and is labelled read or pure, or whose tool name is in state_check_tools.
-- Idempotency key: the retry's arguments have a top-level field named in idempotency_key_fields. A
--   retry that carries one is the safe way to retry, and is silent.
-- Run: trustabl.run_id when the span has one, else the trace. Not per agent: a second agent retrying
--   the payment after a handoff still pays twice if the first went through.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   execute_tool span whose parent is an execute_tool span carrying trustabl.tool.side_effect is
--   skipped (the labelled outer span counts). An unlabelled outer span (OpenLIT's) around a labelled
--   inner one (the app's) is one call: only the labelled span is read.
-- A run still in progress can fire, and each evaluation re-reads the window: dedupe by
--   (run_id, tool_name, call_key).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s               how far back to read (default 600, 10 min).
--   side_effect_classes      trustabl.tool.side_effect values whose retry counts (default write, irreversible).
--   unknown_outcome_classes  trustabl.tool.error_class values that leave the outcome unknown.
--   unknown_outcome_pattern  RE2 pattern for error.type or a status message that leaves it unknown.
--   state_check_tools        tool names that look up the state a write changed (default none).
--   idempotency_key_fields   argument fields that carry an idempotency key.

WITH
  600 AS lookback_s,
  ['write', 'irreversible'] AS side_effect_classes,
  ['timeout', '5xx'] AS unknown_outcome_classes,
  'time[ds]?[ _-]?out|deadline[ _-]?exceeded|\\b50[234]\\b|bad[ _-]?gateway|gateway[ _-]?time|service[ _-]?unavailable|connection[ _-]?(reset|aborted|closed|lost)|remote[ _-]?(end[ _-]?closed|disconnected)|server[ _-]?disconnected|broken[ _-]?pipe|incomplete[ _-]?read|unexpected[ _-]?eof'
    AS unknown_outcome_pattern,
  CAST([], 'Array(String)') AS state_check_tools,
  ['idempotency_key', 'idempotencykey', 'idempotency-key', 'client_token', 'clienttoken', 'client_request_id',
   'clientrequestid', 'request_id', 'requestid'] AS idempotency_key_fields,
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
    groupArrayIf(SpanId, op IN ('execute_tool') AND SpanAttributes['trustabl.tool.side_effect'] != '')
      AS labelled_tool_span_ids
  FROM spans
  GROUP BY TraceId
),
tool_calls AS (
  SELECT
    if(s.SpanAttributes['trustabl.run_id'] != '', s.SpanAttributes['trustabl.run_id'], s.TraceId) AS run_id,
    s.SpanId AS SpanId,
    s.Timestamp AS Timestamp,
    s.SpanAttributes['gen_ai.tool.name'] AS tool_name,
    s.SpanAttributes['trustabl.tool.side_effect'] AS side_effect,
    s.SpanAttributes['gen_ai.tool.call.arguments'] AS args,
    if(s.SpanAttributes['trustabl.tool.input_fp'] != '', concat('fp:', s.SpanAttributes['trustabl.tool.input_fp']),
       if(args != '', concat('args:', args), '')) AS call_key,
    s.StatusCode = 'STATUS_CODE_ERROR' OR s.SpanAttributes['error.type'] != ''
      OR s.SpanAttributes['trustabl.tool.error_class'] != '' AS failed,
    failed AND (has(unknown_outcome_classes, s.SpanAttributes['trustabl.tool.error_class'])
                OR match(lower(s.SpanAttributes['error.type']), unknown_outcome_pattern)
                OR match(lower(s.StatusMessage), unknown_outcome_pattern)) AS unknown_outcome,
    arrayFirst(x -> x != '', [if(s.SpanAttributes['trustabl.tool.error_class'] != '',
                                 concat('error_class=', s.SpanAttributes['trustabl.tool.error_class']), ''),
                              s.SpanAttributes['error.type'], s.StatusMessage]) AS error_text,
    arrayExists(k -> has(idempotency_key_fields, lower(k)), JSONExtractKeys(args)) AS has_idempotency_key,
    side_effect IN ('read', 'pure') OR has(state_check_tools, tool_name) AS is_check,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('execute_tool')
    AND NOT has(t.labelled_tool_span_ids, s.ParentSpanId)
),
checks AS (
  SELECT run_id, groupArray(Timestamp) AS check_times
  FROM tool_calls
  WHERE is_check
  GROUP BY run_id
),
keyed AS (
  SELECT
    run_id,
    tool_name,
    call_key,
    any(side_effect)                                                    AS any_side_effect,
    arraySort(x -> (x.1, x.2),
              groupArray((Timestamp, SpanId, unknown_outcome, has_idempotency_key, error_text, failed, agent_id))) AS seq
  FROM tool_calls
  WHERE has(side_effect_classes, side_effect) AND call_key != ''
  GROUP BY run_id, tool_name, call_key
),
judged AS (
  SELECT
    k.run_id AS run_id,
    k.tool_name AS tool_name,
    k.call_key AS call_key,
    k.any_side_effect AS side_effect,
    k.seq AS seq,
    -- positions i whose call had an unknown outcome and whose next call is a blind retry
    arrayFilter(i -> k.seq[i].3
                     AND NOT k.seq[i + 1].4
                     AND NOT arrayExists(c -> c > k.seq[i].1 AND c < k.seq[i + 1].1, c.check_times),
                range(1, length(k.seq))) AS blind
  FROM keyed AS k
  LEFT JOIN checks AS c ON c.run_id = k.run_id
  WHERE length(k.seq) >= 2
)
SELECT
  run_id,
  tool_name,
  substring(call_key, 1, 120)                                           AS call_key,
  side_effect,
  length(blind)                                                         AS blind_retries,
  length(seq)                                                           AS calls,
  seq[blind[1]].5                                                       AS first_error,
  seq[blind[1]].1                                                       AS first_unknown_at,
  dateDiff('millisecond', seq[blind[1]].1, seq[blind[1] + 1].1) / 1000  AS seconds_to_retry,
  NOT seq[blind[1] + 1].6                                               AS retry_succeeded,
  arraySort(arrayDistinct(arrayFilter(x -> x != '', arrayMap(x -> x.7, seq)))) AS agent_ids,
  'trustabl.side_effect_retried_after_unknown_outcome'                  AS rule_id,
  'high'                                                                AS severity
FROM judged
WHERE length(blind) > 0
ORDER BY run_id, tool_name, call_key;
