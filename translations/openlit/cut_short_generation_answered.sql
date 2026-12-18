-- trustabl.cut_short_generation_answered -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/cut_short_generation_answered.yaml
-- Standard OpenTelemetry names: gen_ai.response.finish_reasons (semantic-conventions-genai PR #678,
--   commit e2f2e2dc), gen_ai.operation.name. Label: trustabl.exit_reason (labels SDK mark_run_end).
-- Fires per run (trace) whose root invoke_agent span (ParentSpanId = '', so a nested or sub-agent
-- invoke_agent span does not count) has trustabl.exit_reason = 'final_answer'
-- while the LAST inference span of the trace (chat, text_completion or generate_content, by span
-- start time) has a finish reason in cut_short_reasons. Only the last inference span is judged: a
-- cut-short call that a later call redid is silent. If that span has no finish_reasons, it is silent.
-- A run is a trace. The root invoke_agent span only exports when it ends, so a row means the run
-- has finished. Spans are matched by gen_ai.operation.name or by SpanName (the name's first word).
-- Types: SpanAttributes is Map(String, String), so the string[] attribute arrives as JSON text
--   (["stop","length"]); a bare value (length) or a comma list is read as well.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s          how far back to read (default 600, 10 min).
--   cut_short_reasons   finish reasons that mean the generation did not end by itself.

WITH
  600 AS lookback_s,
  ['length', 'interrupted', 'error', 'content_filter'] AS cut_short_reasons,
roots AS (
  SELECT TraceId, SpanAttributes['trustabl.run_id'] AS run_id
  FROM otel.otel_traces
  WHERE (SpanName = 'invoke_agent' OR SpanAttributes['gen_ai.operation.name'] = 'invoke_agent')
    AND ParentSpanId = ''
    AND SpanAttributes['trustabl.exit_reason'] = 'final_answer'
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
),
last_inference AS (
  SELECT
    TraceId,
    argMax(SpanAttributes['gen_ai.response.finish_reasons'], Timestamp) AS raw_reasons
  FROM otel.otel_traces
  WHERE (SpanAttributes['gen_ai.operation.name'] IN ('chat', 'text_completion', 'generate_content')
         OR (SpanAttributes['gen_ai.operation.name'] = ''
             AND splitByChar(' ', SpanName)[1] IN ('chat', 'text_completion', 'generate_content')))
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
  GROUP BY TraceId
),
parsed AS (
  SELECT
    TraceId,
    raw_reasons,
    if(isValidJSON(raw_reasons),
       JSONExtract(raw_reasons, 'Array(String)'),
       arrayFilter(x -> x != '', arrayMap(x -> trim(x), splitByChar(',', raw_reasons)))) AS reasons
  FROM last_inference
)
SELECT
  r.run_id,
  p.TraceId AS trace_id,
  p.reasons AS finish_reasons,
  arrayFilter(x -> has(cut_short_reasons, x), p.reasons) AS cut_short,
  'trustabl.cut_short_generation_answered' AS rule_id,
  'medium'                                 AS severity
FROM roots AS r
INNER JOIN parsed AS p ON r.TraceId = p.TraceId
WHERE hasAny(p.reasons, cut_short_reasons)
GROUP BY r.run_id, p.TraceId, p.reasons
ORDER BY trace_id;
