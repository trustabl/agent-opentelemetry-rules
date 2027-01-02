-- trustabl.repeated_filtered_responses -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/repeated_filtered_responses.yaml
-- Standard OpenTelemetry names: gen_ai.response.finish_reasons, gen_ai.operation.name, and for the
--   evidence gen_ai.request.model, gen_ai.agent.id. No trustabl.* label.
-- Fires per run (trace) in which at least min_filtered inference spans (chat, text_completion or
-- generate_content) carry a finish reason in filter_reasons: the provider's content filter or
-- safety system stopped the response, or the model refused. Reasons are compared after lower() and
-- trim(), so Gemini's SAFETY and Bedrock's guardrail_intervened count. A span counts once, however
-- many of its generations were filtered. A span with no finish reasons does not count.
-- A run is a trace, as in truncation_loop: a user who keeps pushing one agent, or tries the next
-- agent after a refusal, is one run. The query reads only spans inside lookback_s, so a run still in
-- progress can fire, and each evaluation re-reads the same window: dedupe by trace_id.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   inference span whose parent is also an inference span is skipped (one call recorded by two
--   instrumentations: the Anthropic Python SDK's own chat span inside OpenLIT's; the outer counts).
-- Evidence agent_ids: each span's own gen_ai.agent.id or, when it is empty, that of its nearest
--   ancestor (by ParentSpanId, up to 32 levels) that has one; OpenLIT 1.45.1 writes it on the
--   agent's invoke_agent span only.
-- Content capture off: finish reasons are written either way; the rule needs no content.
-- Spans are matched by gen_ai.operation.name or by SpanName (the name's first word).
-- Types: SpanAttributes is Map(String, String), so the string[] attribute arrives as JSON text
--   (["content_filter"]); a bare value or a comma list is read as well.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s      how far back to read (default 600, 10 min).
--   filter_reasons  finish reasons that mean a filter or safety system stopped the response, or the
--                   model refused (lower case).
--   min_filtered    filtered inference spans in one run needed to fire (default 2).

WITH
  600 AS lookback_s,
  ['content_filter', 'refusal', 'safety', 'recitation', 'blocklist', 'prohibited_content', 'spii',
   'image_safety', 'guardrail_intervened', 'content_filtered'] AS filter_reasons,
  2 AS min_filtered,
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
inference AS (
  SELECT
    s.TraceId AS TraceId,
    s.SpanId AS SpanId,
    s.Timestamp AS Timestamp,
    s.SpanAttributes['gen_ai.response.finish_reasons'] AS raw_reasons,
    s.SpanAttributes['gen_ai.request.model'] AS model,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('chat', 'text_completion', 'generate_content')
    AND NOT has(t.same_type_span_ids, s.ParentSpanId)
    AND s.SpanAttributes['gen_ai.response.finish_reasons'] != ''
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
filtered AS (
  SELECT *
  FROM parsed
  WHERE hasAny(reasons, filter_reasons)
)
SELECT
  TraceId                                    AS trace_id,
  count()                                    AS filtered_calls,
  min(Timestamp)                             AS first_filtered_at,
  max(Timestamp)                             AS last_filtered_at,
  arraySort(groupUniqArrayArray(arrayFilter(x -> has(filter_reasons, x), reasons)))
                                             AS filter_reasons_seen,
  arraySort(groupUniqArrayIf(model, model != ''))          AS models,
  arraySort(groupUniqArrayIf(agent_id, agent_id != ''))    AS agent_ids,
  'trustabl.repeated_filtered_responses'     AS rule_id,
  'medium'                                   AS severity
FROM filtered
GROUP BY TraceId
HAVING filtered_calls >= min_filtered
ORDER BY trace_id;
