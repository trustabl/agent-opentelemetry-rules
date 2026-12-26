-- trustabl.truncation_loop -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/truncation_loop.yaml
-- Standard OpenTelemetry names: gen_ai.response.finish_reasons, gen_ai.operation.name, and for the
--   evidence gen_ai.request.max_tokens, gen_ai.request.model, gen_ai.agent.id. No trustabl.* label.
-- Fires per run (trace) in which at least min_truncations inference spans (chat, text_completion or
-- generate_content) carry a finish reason in truncation_reasons. Reasons are compared after
-- lower() and trim(), so MAX_TOKENS and " length" count. A span counts once, however many of its
-- generations were truncated. A span with no finish reasons does not count.
-- A run is a trace. The query reads only spans inside lookback_s, so a run still in progress can
-- fire, and each evaluation re-reads the same window: dedupe by trace_id.
-- Spans are matched by gen_ai.operation.name or by SpanName (the name's first word).
-- Types: SpanAttributes is Map(String, String), so the string[] attribute arrives as JSON text
--   (["stop","length"]); a bare value (length) or a comma list is read as well.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s          how far back to read (default 600, 10 min).
--   truncation_reasons  finish reasons that mean the output hit a token limit (lower case).
--   min_truncations     truncated inference spans in one run needed to fire (default 2).

WITH
  600 AS lookback_s,
  ['length', 'max_tokens', 'model_length', 'max_output_tokens'] AS truncation_reasons,
  2 AS min_truncations,
inference AS (
  SELECT
    TraceId,
    SpanId,
    Timestamp,
    SpanAttributes['gen_ai.response.finish_reasons'] AS raw_reasons,
    SpanAttributes['gen_ai.request.max_tokens'] AS max_tokens,
    SpanAttributes['gen_ai.request.model'] AS model,
    SpanAttributes['gen_ai.agent.id'] AS agent_id
  FROM otel.otel_traces
  WHERE (SpanAttributes['gen_ai.operation.name'] IN ('chat', 'text_completion', 'generate_content')
         OR (SpanAttributes['gen_ai.operation.name'] = ''
             AND splitByChar(' ', SpanName)[1] IN ('chat', 'text_completion', 'generate_content')))
    AND SpanAttributes['gen_ai.response.finish_reasons'] != ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
),
parsed AS (
  SELECT
    *,
    arrayMap(x -> lower(trim(x)),
      if(isValidJSON(raw_reasons),
         JSONExtract(raw_reasons, 'Array(String)'),
         arrayFilter(x -> x != '', splitByChar(',', raw_reasons)))) AS reasons
  FROM inference
),
truncated AS (
  SELECT *
  FROM parsed
  WHERE hasAny(reasons, truncation_reasons)
)
SELECT
  TraceId                                    AS trace_id,
  count()                                    AS truncations,
  min(Timestamp)                             AS first_truncation_at,
  max(Timestamp)                             AS last_truncation_at,
  arraySort(groupUniqArrayArray(arrayFilter(x -> has(truncation_reasons, x), reasons)))
                                             AS truncation_reasons_seen,
  arraySort(groupUniqArrayIf(model, model != ''))          AS models,
  arraySort(groupUniqArrayIf(max_tokens, max_tokens != '')) AS max_tokens_requested,
  arraySort(groupUniqArrayIf(agent_id, agent_id != ''))    AS agent_ids,
  'trustabl.truncation_loop'                 AS rule_id,
  'medium'                                   AS severity
FROM truncated
GROUP BY TraceId
HAVING truncations >= min_truncations
ORDER BY trace_id;
