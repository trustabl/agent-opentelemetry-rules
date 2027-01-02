-- trustabl.side_effect_repeated_after_success -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/side_effect_repeated_after_success.yaml
-- Labels read: trustabl.tool.side_effect, trustabl.tool.input_fp, trustabl.tool.error_class,
--   trustabl.run_id (all defined in attribute-profile.yaml; set by the app's labels SDK).
-- Standard OpenTelemetry names: gen_ai.tool.name, gen_ai.tool.call.arguments, error.type,
--   gen_ai.operation.name, the span status (StatusCode), and for the evidence gen_ai.agent.id.
-- Fires per run and call when a tool call whose trustabl.tool.side_effect is in side_effect_classes
-- (write, irreversible) succeeded and the same call was made again later in the same run, at least
-- min_repeats times.
-- The same call: same gen_ai.tool.name and same trustabl.tool.input_fp or, when the span has no
--   fingerprint, the same gen_ai.tool.call.arguments text. A span with neither is not judged.
-- Succeeded: status not ERROR, and no error.type and no trustabl.tool.error_class. A repeat after a
--   failure is a retry and is not counted; a repeat after the retry succeeded is.
-- Run: trustabl.run_id when the span has one, else the trace. Not per agent: a payment repeated by a
--   second agent after a handoff is still a second payment.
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
--   lookback_s           how far back to read (default 600, 10 min).
--   side_effect_classes  trustabl.tool.side_effect values whose repeat counts (default write, irreversible).
--   min_repeats          calls of the same kind after its first success needed to fire (default 1).

WITH
  600 AS lookback_s,
  ['write', 'irreversible'] AS side_effect_classes,
  1 AS min_repeats,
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
    groupArrayIf(SpanId, op IN ('execute_tool') AND SpanAttributes['trustabl.tool.side_effect'] != '')
      AS labelled_tool_span_ids
  FROM spans
  GROUP BY TraceId
),
calls AS (
  SELECT
    if(s.SpanAttributes['trustabl.run_id'] != '', s.SpanAttributes['trustabl.run_id'], s.TraceId) AS run_id,
    s.TraceId AS TraceId,
    s.SpanId AS SpanId,
    s.Timestamp AS Timestamp,
    s.SpanAttributes['gen_ai.tool.name'] AS tool_name,
    s.SpanAttributes['trustabl.tool.side_effect'] AS side_effect,
    if(s.SpanAttributes['trustabl.tool.input_fp'] != '', concat('fp:', s.SpanAttributes['trustabl.tool.input_fp']),
       if(s.SpanAttributes['gen_ai.tool.call.arguments'] != '',
          concat('args:', s.SpanAttributes['gen_ai.tool.call.arguments']), '')) AS call_key,
    s.StatusCode != 'STATUS_CODE_ERROR' AND s.SpanAttributes['error.type'] = ''
      AND s.SpanAttributes['trustabl.tool.error_class'] = '' AS succeeded,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('execute_tool')
    AND has(side_effect_classes, s.SpanAttributes['trustabl.tool.side_effect'])
    AND NOT has(t.labelled_tool_span_ids, s.ParentSpanId)
),
keyed AS (
  SELECT
    run_id,
    tool_name,
    call_key,
    any(side_effect)                                           AS side_effect,
    arraySort(x -> (x.1, x.2), groupArray((Timestamp, SpanId, succeeded, agent_id))) AS seq,
    arrayFirstIndex(x -> x.3, seq)                             AS first_success
  FROM calls
  WHERE call_key != ''
  GROUP BY run_id, tool_name, call_key
)
SELECT
  run_id,
  tool_name,
  substring(call_key, 1, 120)                                  AS call_key,
  side_effect,
  length(seq) - first_success                                  AS repeats,
  length(seq)                                                  AS calls,
  countEqual(arrayMap(x -> x.3, arraySlice(seq, first_success + 1)), 1) AS repeats_succeeded,
  seq[first_success].1                                         AS first_success_at,
  dateDiff('millisecond', seq[first_success].1, seq[first_success + 1].1) / 1000 AS seconds_to_repeat,
  arraySort(arrayDistinct(arrayFilter(x -> x != '', arrayMap(x -> x.4, seq)))) AS agent_ids,
  'trustabl.side_effect_repeated_after_success'                AS rule_id,
  'high'                                                       AS severity
FROM keyed
WHERE first_success > 0
  AND length(seq) - first_success >= min_repeats
ORDER BY run_id, tool_name, call_key;
