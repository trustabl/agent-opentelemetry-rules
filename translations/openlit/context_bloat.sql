-- trustabl.context_bloat -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/context_bloat.yaml
-- Standard OpenTelemetry names: gen_ai.usage.input_tokens, gen_ai.agent.id, gen_ai.operation.name,
--   and for the evidence gen_ai.request.model. No trustabl.* label.
-- Fires per agent in a run (TraceId and agent id) whose
-- inference spans (chat, text_completion, generate_content) with input_tokens above 0 number at
-- least min_calls, whose first such span (by start time) has at least min_first_tokens, whose last
-- has at least min_last_tokens, and where last / first >= growth_factor.
-- Spans without a numeric input_tokens are skipped (read with toFloat64OrNull, so "" is NULL).
-- Agent id: the span's own gen_ai.agent.id or, when it is empty, that of its nearest ancestor (by
--   ParentSpanId, up to 32 levels) that has one. OpenLIT 1.45.1 writes gen_ai.agent.id on the
--   agent's invoke_agent span only, not on its chat spans. Spans with no agent in their ancestry
--   form one group per trace (agent_id '').
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   inference span whose parent is also an inference span is skipped (one call recorded by two
--   instrumentations: the Anthropic Python SDK's own chat span inside OpenLIT's; the outer counts).
-- A run still going can fire; each evaluation re-reads the window: dedupe by trace_id and agent_id.
-- Spans are matched by gen_ai.operation.name or, when it is empty, by SpanName (the name's first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s        how far back to read (default 600, 10 min).
--   growth_factor     last / first input tokens needed to fire (default 3.0).
--   min_calls         inference spans with input_tokens above 0 needed (default 3).
--   min_first_tokens  the first call's minimum input tokens (default 10).
--   min_last_tokens   the last call's minimum input tokens (default 2000).

WITH
  600 AS lookback_s,
  3.0 AS growth_factor,
  3 AS min_calls,
  10 AS min_first_tokens,
  2000 AS min_last_tokens,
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
    groupArrayIf(SpanId, op IN ('chat', 'text_completion', 'generate_content')) AS same_type_span_ids
  FROM spans
  GROUP BY TraceId
),
calls AS (
  SELECT
    s.TraceId AS TraceId,
    s.SpanId AS SpanId,
    s.Timestamp AS Timestamp,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id,
    s.SpanAttributes['gen_ai.request.model'] AS model,
    toFloat64OrNull(s.SpanAttributes['gen_ai.usage.input_tokens']) AS input_tokens
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('chat', 'text_completion', 'generate_content')
    AND NOT has(t.same_type_span_ids, s.ParentSpanId)
),
per_agent AS (
  SELECT
    TraceId,
    agent_id,
    count()                                        AS calls_with_tokens,
    argMin(input_tokens, (Timestamp, SpanId))      AS first_tokens,
    argMax(input_tokens, (Timestamp, SpanId))      AS last_tokens,
    min(Timestamp)                                 AS first_call_at,
    max(Timestamp)                                 AS last_call_at,
    arrayMap(t -> toInt64(t.2),
      arraySort(t -> t.1, groupArray((Timestamp, input_tokens)))) AS token_sequence,
    arraySort(groupUniqArrayIf(model, model != '')) AS models
  FROM calls
  WHERE input_tokens > 0
  GROUP BY TraceId, agent_id
)
SELECT
  TraceId                                  AS trace_id,
  agent_id,
  calls_with_tokens,
  toInt64(first_tokens)                    AS first_tokens,
  toInt64(last_tokens)                     AS last_tokens,
  round(last_tokens / first_tokens, 2)     AS growth,
  token_sequence,
  models,
  first_call_at,
  last_call_at,
  'trustabl.context_bloat'                 AS rule_id,
  'medium'                                 AS severity
FROM per_agent
WHERE calls_with_tokens >= min_calls
  AND first_tokens >= min_first_tokens
  AND last_tokens >= min_last_tokens
  AND last_tokens / first_tokens >= growth_factor
ORDER BY trace_id, agent_id;
