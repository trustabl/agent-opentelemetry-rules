-- trustabl.empty_model_response -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/empty_model_response.yaml
-- Standard OpenTelemetry names: gen_ai.response.finish_reasons, gen_ai.usage.output_tokens,
--   gen_ai.operation.name, and for the evidence gen_ai.usage.input_tokens, gen_ai.request.model,
--   gen_ai.agent.id. No trustabl.* label.
-- Fires per inference span (chat, text_completion or generate_content) whose finish reasons include
-- a normal stop (stop_reasons) and whose gen_ai.usage.output_tokens is present and numerically 0.
-- Reasons are compared after lower() and trim(), so STOP and " end_turn" count. A missing or
-- non-numeric output_tokens is not 0 (streamed responses often carry no usage), and a span with no
-- finish reasons is silent.
-- The query reads only spans inside lookback_s, and each evaluation re-reads the same window:
-- dedupe by trace_id and span_id.
-- Spans are matched by gen_ai.operation.name or by SpanName (the name's first word).
-- Types: SpanAttributes is Map(String, String). The string[] attribute arrives as JSON text
--   (["stop"]); a bare value (stop) or a comma list is read as well. output_tokens arrives as text
--   and is read with toFloat64OrNull, so "0" and "0.0" are 0 and "" is NULL.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s    how far back to read (default 600, 10 min).
--   stop_reasons  finish reasons that mean the model ended its turn by itself (lower case).

WITH
  600 AS lookback_s,
  ['stop', 'end_turn', 'stop_sequence', 'complete'] AS stop_reasons,
inference AS (
  SELECT
    TraceId,
    SpanId,
    Timestamp,
    SpanAttributes['gen_ai.response.finish_reasons'] AS raw_reasons,
    toFloat64OrNull(SpanAttributes['gen_ai.usage.output_tokens']) AS output_tokens,
    SpanAttributes['gen_ai.usage.input_tokens'] AS input_tokens,
    SpanAttributes['gen_ai.request.model'] AS model,
    SpanAttributes['gen_ai.agent.id'] AS agent_id,
    if(SpanAttributes['gen_ai.operation.name'] != '', SpanAttributes['gen_ai.operation.name'],
       splitByChar(' ', SpanName)[1]) AS operation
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
)
SELECT
  TraceId                          AS trace_id,
  SpanId                           AS span_id,
  Timestamp                        AS started_at,
  operation,
  reasons                          AS finish_reasons,
  output_tokens,
  input_tokens,
  model,
  agent_id,
  'trustabl.empty_model_response'  AS rule_id,
  'high'                           AS severity
FROM parsed
WHERE hasAny(reasons, stop_reasons)
  AND output_tokens = 0
ORDER BY trace_id, started_at;
