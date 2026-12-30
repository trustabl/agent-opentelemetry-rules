-- trustabl.served_model_mismatch -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/served_model_mismatch.yaml
-- Standard OpenTelemetry names: gen_ai.request.model, gen_ai.response.model, gen_ai.operation.name,
--   and for the evidence gen_ai.provider.name and gen_ai.agent.id. No trustabl.* label.
-- Fires per run (trace), agent and model pair in which an inference span (chat, text_completion,
-- generate_content) names a served model (gen_ai.response.model) that is not the requested model
-- (gen_ai.request.model) after both are reduced to a model family:
--   lower-cased and trimmed; everything up to the last '/' dropped (openrouter/openai/gpt-4o,
--   models/gemini-2.5-flash); a Bedrock region prefix (us., eu., apac., us-gov., global.) dropped;
--   one trailing version marker dropped: -latest, a date (-2024-08-06, -20250929, @20240620) with
--   an optional Bedrock -v1:0, a four-digit -0613 / -2411, a three-digit -001, or -v2:0; then a
--   trailing -0 minor version (Anthropic's claude-opus-4-0 alias for claude-opus-4-20250514).
-- So gpt-4o / gpt-4o-2024-08-06 and claude-sonnet-4-5 / claude-sonnet-4-5-20250929 match, and
-- gpt-5 / gpt-5-mini-2025-08-07 and gpt-4o / claude-3-haiku do not. A span with either model
-- empty is skipped. aliases lists (requested family, served family) pairs to treat as the same
-- model, for aliases no rule above can reduce. The default holds the documented ones:
-- gpt-4-turbo-preview, whose default snapshot is gpt-4-0125-preview. Add an Azure deployment name
-- and the model behind it, say.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   inference span whose parent is also an inference span is skipped (the Anthropic Python SDK's
--   own span inside OpenLIT's names the same two models).
-- Agent id: the span's own gen_ai.agent.id or, when it is empty, that of its nearest ancestor (by
--   ParentSpanId, up to 32 levels) that has one; '' when none.
-- Each evaluation re-reads the window: dedupe by trace_id, agent_id, requested and served model.
-- Spans are matched by gen_ai.operation.name or, when it is empty, by SpanName (the name's first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 600, 10 min).
--   aliases     (requested family, served family) pairs that are the same model (default: the
--               documented aliases above).

WITH
  600 AS lookback_s,
  CAST([('gpt-4-turbo-preview', 'gpt-4-0125-preview')], 'Array(Tuple(String, String))') AS aliases,
  '(-latest|[-@]([0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{8})(-v[0-9]+(:[0-9]+)?)?|-[0-9]{4}|-[0-9]{3}|-v[0-9]+(:[0-9]+)?)$'
    AS version_suffix,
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
    s.Timestamp AS Timestamp,
    s.SpanAttributes['gen_ai.request.model'] AS requested,
    s.SpanAttributes['gen_ai.response.model'] AS served,
    replaceRegexpOne(replaceRegexpOne(replaceRegexpOne(replaceRegexpOne(lower(trim(BOTH ' ' FROM requested)),
                     '^.*/', ''), '^(us|eu|apac|us-gov|global)\\.', ''), version_suffix, ''), '-0$', '')
      AS requested_family,
    replaceRegexpOne(replaceRegexpOne(replaceRegexpOne(replaceRegexpOne(lower(trim(BOTH ' ' FROM served)),
                     '^.*/', ''), '^(us|eu|apac|us-gov|global)\\.', ''), version_suffix, ''), '-0$', '')
      AS served_family,
    if(s.SpanAttributes['gen_ai.provider.name'] != '', s.SpanAttributes['gen_ai.provider.name'],
       s.SpanAttributes['gen_ai.system']) AS provider,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('chat', 'text_completion', 'generate_content')
    AND NOT has(t.same_type_span_ids, s.ParentSpanId)
    AND s.SpanAttributes['gen_ai.request.model'] != ''
    AND s.SpanAttributes['gen_ai.response.model'] != ''
)
SELECT
  TraceId                          AS trace_id,
  agent_id,
  requested                        AS requested_model,
  served                           AS served_model,
  requested_family,
  served_family,
  count()                          AS calls,
  arraySort(groupUniqArrayIf(provider, provider != '')) AS providers,
  min(Timestamp)                   AS first_call_at,
  'trustabl.served_model_mismatch' AS rule_id,
  'medium'                         AS severity
FROM calls
WHERE requested_family != served_family
  AND NOT has(aliases, (requested_family, served_family))
GROUP BY TraceId, agent_id, requested, served, requested_family, served_family
ORDER BY trace_id, agent_id, requested_model, served_model;
