-- trustabl.repeated_model_call_failures -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/repeated_model_call_failures.yaml
-- Standard OpenTelemetry names: error.type, the span status (StatusCode, StatusMessage),
--   gen_ai.operation.name, and for the evidence gen_ai.request.model, gen_ai.agent.id. No trustabl.*
--   label.
-- Fires per run (trace) in which at least min_failures inference spans (chat, text_completion or
-- generate_content) failed: status ERROR or error.type set. The model's SDK retries a failed request
-- inside one call (OpenAI's and Anthropic's Python SDKs retry twice by default), so a failed
-- inference span is a call that failed after those retries. A failure whose error.type or status
-- message matches ignore_pattern (a cancelled call) does not count.
-- Each failure gets a class from failure_classes (the first pattern that matches error.type and the
--   status message, lower-cased): quota (tried first: a 429 for an exhausted quota is not a rate
--   limit to wait out), rate_limit, overloaded, timeout, connection, server, auth, bad_request; other
--   when none matches. The row lists the classes and error types seen and
--   whether a later inference call in the run succeeded (recovered).
-- A run is a trace, as in truncation_loop. The query reads only spans inside lookback_s, so a run
-- still in progress can fire, and each evaluation re-reads the same window: dedupe by trace_id.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   inference span whose parent is also an inference span is skipped (the Anthropic Python SDK's own
--   chat span inside OpenLIT's; the outer counts).
-- Evidence agent_ids: each failed span's own gen_ai.agent.id or, when it is empty, that of its
--   nearest ancestor (by ParentSpanId, up to 32 levels) that has one.
-- Content capture off: status and error.type are written either way; the rule needs no content.
-- Spans are matched by gen_ai.operation.name or by SpanName (the name's first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s       how far back to read (default 600, 10 min).
--   min_failures     failed inference spans in one run needed to fire (default 2).
--   ignore_pattern   RE2 pattern (lower case) for failures that are not the provider's: a cancel.
--   failure_classes  (class, RE2 pattern) pairs tried in order against error.type and the status
--                    message, lower-cased.

WITH
  600 AS lookback_s,
  2 AS min_failures,
  'cancel' AS ignore_pattern,
  [('quota', 'insufficient[ _-]?quota|quota|billing|credit[ _-]?balance|spend[ _-]?limit'),
   ('rate_limit', 'ratelimit|rate[ _-]?limit|\\b429\\b|too many requests|resource[ _-]?exhausted|throttl'),
   ('overloaded', 'overload|\\b529\\b|\\b503\\b|unavailable'),
   ('timeout', 'time[ds]?[ _-]?out|deadline'),
   ('connection', 'connection|connecterror|network'),
   ('server', 'internal[ _-]?server|\\b50[0-9]\\b|api[ _-]?error|server[ _-]?error'),
   ('auth', 'authentication|permission|\\b40[13]\\b|unauthori[sz]ed|forbidden'),
   ('bad_request', 'bad[ _-]?request|invalid[ _-]?request|\\b40[0-9]\\b|\\b422\\b|unprocessable|not[ _-]?found|context[ _-]?length')]
    AS failure_classes,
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
    groupArrayIf(SpanId, op IN ('chat', 'text_completion', 'generate_content')) AS same_type_span_ids
  FROM spans
  GROUP BY TraceId
),
inference AS (
  SELECT
    s.TraceId AS TraceId,
    s.Timestamp AS Timestamp,
    s.SpanAttributes['error.type'] AS error_type,
    lower(concat(s.SpanAttributes['error.type'], ' ', s.StatusMessage)) AS error_text,
    (s.StatusCode = 'STATUS_CODE_ERROR' OR s.SpanAttributes['error.type'] != '')
      AND NOT match(error_text, ignore_pattern) AS failed,
    if(failed, ifNull(nullIf(arrayFirst(c -> match(error_text, c.2), failure_classes).1, ''), 'other'), '')
      AS failure_class,
    s.SpanAttributes['gen_ai.request.model'] AS model,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('chat', 'text_completion', 'generate_content')
    AND NOT has(t.same_type_span_ids, s.ParentSpanId)
)
SELECT
  TraceId                                                       AS trace_id,
  countIf(failed)                                               AS failed_calls,
  count()                                                       AS model_calls,
  arraySort(groupUniqArrayIf(failure_class, failed))            AS failure_classes_seen,
  arraySort(groupUniqArrayIf(error_type, failed AND error_type != '')) AS error_types,
  minIf(Timestamp, failed)                                      AS first_failed_at,
  maxIf(Timestamp, failed)                                      AS last_failed_at,
  maxIf(Timestamp, NOT failed) > maxIf(Timestamp, failed)       AS recovered,
  arraySort(groupUniqArrayIf(model, failed AND model != ''))    AS models,
  arraySort(groupUniqArrayIf(agent_id, failed AND agent_id != '')) AS agent_ids,
  'trustabl.repeated_model_call_failures'                       AS rule_id,
  'medium'                                                      AS severity
FROM inference
GROUP BY TraceId
HAVING failed_calls >= min_failures
ORDER BY trace_id;
