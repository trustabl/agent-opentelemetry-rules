-- trustabl.repeated_credential_reads -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/repeated_credential_reads.yaml
-- Names: trustabl.constraint.data_class (labels spec 1.7, written onto execute_tool from the OWASP
--   ACS Guardian's answer), gen_ai.tool.name, gen_ai.operation.name, and for the evidence
--   trustabl.constraint.decision and gen_ai.agent.id.
-- Fires per run (trace) with at least min_reads execute_tool spans whose data class list includes
-- one of data_classes. Every classified call counts, a repeated read included; denied calls count.
-- A run still going can fire; each evaluation re-reads the window: dedupe by trace_id.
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
tools AS (
  SELECT
    TraceId,
    Timestamp,
    SpanAttributes['gen_ai.tool.name'] AS tool_name,
    SpanAttributes['trustabl.constraint.decision'] AS decision,
    SpanAttributes['gen_ai.agent.id'] AS agent_id,
    SpanAttributes['trustabl.constraint.data_class'] AS raw_classes
  FROM otel.otel_traces
  WHERE (SpanAttributes['gen_ai.operation.name'] = 'execute_tool'
         OR (SpanAttributes['gen_ai.operation.name'] = ''
             AND splitByChar(' ', SpanName)[1] = 'execute_tool'))
    AND SpanAttributes['trustabl.constraint.data_class'] != ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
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
