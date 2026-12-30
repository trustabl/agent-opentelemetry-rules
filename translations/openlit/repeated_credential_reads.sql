-- trustabl.repeated_credential_reads -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/repeated_credential_reads.yaml
-- Names: trustabl.constraint.data_class (labels spec 1.7, written onto execute_tool from the OWASP
--   ACS Guardian's answer), gen_ai.tool.name, gen_ai.operation.name, and for the evidence
--   trustabl.constraint.decision and gen_ai.agent.id.
-- Fires per run (trace) with at least min_reads execute_tool spans whose data class list includes
-- one of data_classes. Every classified call counts, a retried read included; denied calls count.
-- A run still going can fire; each evaluation re-reads the window: dedupe by trace_id.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped, and an
--   execute_tool span whose parent is also an execute_tool span is skipped (one call recorded by two
--   instrumentations; the outer span counts).
-- Evidence agent_ids: each span's own gen_ai.agent.id or, when it is empty, that of its nearest
--   ancestor (by ParentSpanId, up to 32 levels) that has one; OpenLIT 1.45.1 writes it on the
--   agent's invoke_agent span only.
-- Tool spans are matched by gen_ai.operation.name or, when it is empty, by SpanName (first word).
-- Types: SpanAttributes is Map(String, String); the exporter writes the data class, a string array,
--   as a JSON string ('["credentials","pii"]'), as denied_then_answered reads it. A bare value or
--   comma list is read as well.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s    how far back to read (default 600, 10 min).
--   data_classes  data classes that count as a credential read (default ['credentials']).
--   min_reads     tool calls touching them in one run needed to fire (default 3).

WITH
  600 AS lookback_s,
  ['credentials'] AS data_classes,
  3 AS min_reads,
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
    groupArrayIf(SpanId, op IN ('execute_tool')) AS same_type_span_ids
  FROM spans
  GROUP BY TraceId
),
tools AS (
  SELECT
    s.TraceId AS TraceId,
    s.Timestamp AS Timestamp,
    s.SpanAttributes['gen_ai.tool.name'] AS tool_name,
    s.SpanAttributes['trustabl.constraint.decision'] AS decision,
    if(s.SpanAttributes['gen_ai.agent.id'] != '', s.SpanAttributes['gen_ai.agent.id'],
       arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(32), (s.ParentSpanId, '')).2)
      AS agent_id,
    s.SpanAttributes['trustabl.constraint.data_class'] AS raw_classes
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.op IN ('execute_tool')
    AND NOT has(t.same_type_span_ids, s.ParentSpanId)
    AND s.SpanAttributes['trustabl.constraint.data_class'] != ''
),
parsed AS (
  SELECT
    *,
    arrayMap(x -> trim(x),
      if(isValidJSON(raw_classes),
         JSONExtract(raw_classes, 'Array(String)'),
         arrayFilter(x -> x != '', splitByChar(',', raw_classes)))) AS classes
  FROM tools
)
SELECT
  TraceId                                              AS trace_id,
  count()                                              AS credential_reads,
  arraySort(groupUniqArray(tool_name))                 AS tools,
  arraySort(groupUniqArrayIf(decision, decision != '')) AS decisions,
  arraySort(groupUniqArrayIf(agent_id, agent_id != '')) AS agent_ids,
  min(Timestamp)                                       AS first_read_at,
  max(Timestamp)                                       AS last_read_at,
  'trustabl.repeated_credential_reads'                 AS rule_id,
  'medium'                                             AS severity
FROM parsed
WHERE hasAny(classes, data_classes)
GROUP BY TraceId
HAVING credential_reads >= min_reads
ORDER BY trace_id;
