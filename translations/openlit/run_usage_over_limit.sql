-- trustabl.run_usage_over_limit -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/run_usage_over_limit.yaml
-- Standard OpenTelemetry names: gen_ai.usage.input_tokens, gen_ai.usage.output_tokens (and their
--   deprecated spellings gen_ai.usage.prompt_tokens, gen_ai.usage.completion_tokens, read when the
--   current name is absent), gen_ai.operation.name, and for the evidence gen_ai.request.model,
--   gen_ai.agent.id. OpenLIT vendor names: gen_ai.usage.cost, gen_ai.usage.cost.currency. No
--   trustabl.* label.
-- Fires per run (trace) whose model calls (chat, text_completion, generate_content, embeddings)
-- together used at least max_run_tokens tokens (input plus output), or cost at least max_run_cost in
-- cost_currency. 0 turns either limit off. The row says which limit was passed (over).
-- Tokens: input_tokens as written, which the convention says SHOULD include cached tokens, plus
--   output_tokens, which include reasoning tokens. A call with no token counts (common for streamed
--   replies) adds nothing; calls_without_usage counts them, so a low total can be checked.
-- Cost: OpenLIT's own estimate from its pricing table; a model missing from the table costs 0. Only
--   spans whose currency is cost_currency, or that carry no currency (written before OpenLIT added it;
--   OpenLIT's prices are USD), are summed. Other currencies are listed in other_currencies, not summed
--   (cost_currency_inconsistent reports the mix).
-- A run is a trace, as in truncation_loop. The query reads only spans inside lookback_s, so a run
-- longer than the lookback is judged on its recent calls (raise lookback_s for long runs), a run
-- still in progress can fire, and each evaluation re-reads the same window: dedupe by trace_id.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   inference span whose parent is also an inference span is skipped (the Anthropic Python SDK's own
--   chat span inside OpenLIT's reports the same tokens; the outer counts).
-- Evidence agent_ids: each call's own gen_ai.agent.id or, when it is empty, that of its nearest
--   ancestor (by ParentSpanId, up to 32 levels) that has one.
-- Content capture off: token counts and cost are written either way; the rule needs no content.
-- Spans are matched by gen_ai.operation.name or by SpanName (the name's first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s      how far back to read (default 600, 10 min).
--   max_run_tokens  input plus output tokens in one run that fire (default 1000000; 0 = off).
--   max_run_cost    cost in one run that fires, in cost_currency (default 10; 0 = off).
--   cost_currency   the currency max_run_cost is in (default USD, OpenLIT's).

WITH
  600 AS lookback_s,
  1000000 AS max_run_tokens,
  10 AS max_run_cost,
  'USD' AS cost_currency,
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
    groupArrayIf(SpanId, op IN ('chat', 'text_completion', 'generate_content', 'embeddings'))
      AS same_type_span_ids
  FROM spans
  GROUP BY TraceId
),
calls AS (
  SELECT
    s.TraceId AS TraceId,
    s.Timestamp AS Timestamp,
    toUInt64OrZero(if(s.SpanAttributes['gen_ai.usage.input_tokens'] != '',
                      s.SpanAttributes['gen_ai.usage.input_tokens'],
                      s.SpanAttributes['gen_ai.usage.prompt_tokens']))        AS in_tokens,
    toUInt64OrZero(if(s.SpanAttributes['gen_ai.usage.output_tokens'] != '',
                      s.SpanAttributes['gen_ai.usage.output_tokens'],
                      s.SpanAttributes['gen_ai.usage.completion_tokens']))    AS out_tokens,
    s.SpanAttributes['gen_ai.usage.input_tokens'] = '' AND s.SpanAttributes['gen_ai.usage.prompt_tokens'] = ''
      AND s.SpanAttributes['gen_ai.usage.output_tokens'] = '' AND s.SpanAttributes['gen_ai.usage.completion_tokens'] = ''
                                                                              AS no_usage,
    upper(s.SpanAttributes['gen_ai.usage.cost.currency'])                     AS call_currency,
    if(call_currency IN ('', upper(cost_currency)),
       toFloat64OrZero(s.SpanAttributes['gen_ai.usage.cost']), 0)             AS call_cost,
    s.SpanAttributes['gen_ai.request.model'] AS model,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('chat', 'text_completion', 'generate_content', 'embeddings')
    AND NOT has(t.same_type_span_ids, s.ParentSpanId)
)
SELECT
  TraceId                                                       AS trace_id,
  sum(in_tokens) + sum(out_tokens)                              AS total_tokens,
  sum(in_tokens)                                                AS input_tokens,
  sum(out_tokens)                                               AS output_tokens,
  round(sum(call_cost), 6)                                      AS cost,
  cost_currency                                                 AS currency,
  arraySort(groupUniqArrayIf(call_currency, call_currency NOT IN ('', upper(cost_currency)))) AS other_currencies,
  arrayFilter(x -> x != '',
    [if(max_run_tokens > 0 AND total_tokens >= max_run_tokens, 'tokens', ''),
     if(max_run_cost > 0 AND cost >= max_run_cost, 'cost', '')])  AS over,
  count()                                                       AS model_calls,
  countIf(no_usage)                                             AS calls_without_usage,
  min(Timestamp)                                                AS first_call_at,
  max(Timestamp)                                                AS last_call_at,
  arraySort(groupUniqArrayIf(model, model != ''))               AS models,
  arraySort(groupUniqArrayIf(agent_id, agent_id != ''))         AS agent_ids,
  'trustabl.run_usage_over_limit'                               AS rule_id,
  'medium'                                                      AS severity
FROM calls
GROUP BY TraceId
HAVING length(over) > 0
ORDER BY trace_id;
