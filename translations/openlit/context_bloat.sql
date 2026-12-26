-- trustabl.context_bloat -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/context_bloat.yaml
-- Standard OpenTelemetry names: gen_ai.usage.input_tokens, gen_ai.agent.id, gen_ai.operation.name,
--   and for the evidence gen_ai.request.model. No trustabl.* label.
-- Fires per agent in a run (TraceId and gen_ai.agent.id; '' when no agent id is written) whose
-- inference spans (chat, text_completion, generate_content) with input_tokens above 0 number at
-- least min_calls, whose first such span (by start time) has at least min_first_tokens, whose last
-- has at least min_last_tokens, and where last / first >= growth_factor.
-- Spans without a numeric input_tokens are skipped (read with toFloat64OrNull, so "" is NULL).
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
calls AS (
  SELECT
    TraceId,
    SpanId,
    Timestamp,
    SpanAttributes['gen_ai.agent.id'] AS agent_id,
    SpanAttributes['gen_ai.request.model'] AS model,
    toFloat64OrNull(SpanAttributes['gen_ai.usage.input_tokens']) AS input_tokens
  FROM otel.otel_traces
  WHERE (SpanAttributes['gen_ai.operation.name'] IN ('chat', 'text_completion', 'generate_content')
         OR (SpanAttributes['gen_ai.operation.name'] = ''
             AND splitByChar(' ', SpanName)[1] IN ('chat', 'text_completion', 'generate_content')))
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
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
