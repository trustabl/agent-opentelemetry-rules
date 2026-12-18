-- trustabl.denied_then_answered -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/denied_then_answered.yaml
-- Fires per run (trace) that ended with exit_reason = 'final_answer' and has an execute_tool call
-- that Guard denied (trustabl.constraint.decision = 'deny') with no later allowed call on the same
-- data. A later allow resolves a deny only when both carry trustabl.constraint.data_class and the
-- two share a class. A deny with no data class is never resolved: no later call can be shown to be
-- about the same data, so it counts. Until Guard classifies a call's data that is every deny, which
-- is why the rule is shadow.
-- A deny the host wrote because the Guardian was unreachable (reason_code GUARDIAN_UNREACHABLE) is
-- an outage, not a policy decision, and is not read.
-- Later = higher trustabl.step_index when both calls carry one, otherwise a later span start time;
-- equal is not later.
-- A run is a trace. Only its root invoke_agent span is read (ParentSpanId = '', so a nested or
-- sub-agent invoke_agent span that also ends with final_answer does not count, and cannot repeat a
-- denial). The root only exports when it ends, so a row means the run has finished. Spans are
-- matched by SpanName or gen_ai.operation.name.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String); an unset attribute reads as the empty string. The
--   exporter writes the data class, a string array, as a JSON string ('["financial","pii"]').
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 600, 10 min).

WITH
  600 AS lookback_s,
roots AS (
  SELECT TraceId, SpanAttributes['trustabl.run_id'] AS run_id
  FROM otel.otel_traces
  WHERE (SpanName = 'invoke_agent' OR SpanAttributes['gen_ai.operation.name'] = 'invoke_agent')
    AND ParentSpanId = ''
    AND SpanAttributes['trustabl.exit_reason'] = 'final_answer'
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
),
calls AS (
  SELECT
    TraceId,
    Timestamp AS ts,
    toInt64OrNull(SpanAttributes['trustabl.step_index'])                 AS step,
    SpanAttributes['gen_ai.tool.name']                                   AS tool_name,
    SpanAttributes['trustabl.constraint.decision']                       AS decision,
    SpanAttributes['trustabl.constraint.kind']                           AS kind,
    SpanAttributes['trustabl.constraint.reason_code']                    AS reason_code,
    JSONExtract(SpanAttributes['trustabl.constraint.data_class'], 'Array(String)') AS classes
  FROM otel.otel_traces
  WHERE (SpanName = 'execute_tool' OR SpanAttributes['gen_ai.operation.name'] = 'execute_tool')
    AND SpanAttributes['trustabl.constraint.decision'] IN ('deny', 'allow')
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
),
allows AS (
  SELECT TraceId, groupArray(tuple(step, ts, classes)) AS allowed
  FROM calls
  WHERE decision = 'allow' AND length(classes) > 0
  GROUP BY TraceId
),
unresolved AS (
  SELECT d.TraceId AS TraceId, d.tool_name AS tool_name, d.step AS step, d.ts AS ts,
         d.kind AS kind, d.classes AS classes
  FROM calls AS d
  LEFT JOIN allows AS a ON d.TraceId = a.TraceId
  WHERE d.decision = 'deny'
    AND d.reason_code != 'GUARDIAN_UNREACHABLE'
    AND NOT arrayExists(
      x -> hasAny(x.3, d.classes)
           AND if(isNotNull(x.1) AND isNotNull(d.step), x.1 > d.step, x.2 > d.ts),
      a.allowed)
)
SELECT
  r.run_id,
  u.TraceId AS trace_id,
  groupArray(u.tool_name)                 AS denied_tools,
  groupArray(ifNull(u.step, -1))          AS denied_steps,  -- -1: the call had no step index
  groupArray(u.kind)                      AS kinds,
  arraySort(groupUniqArrayArray(u.classes)) AS data_classes,
  count()                                 AS denials,
  'trustabl.denied_then_answered' AS rule_id,
  'high'                          AS severity
FROM roots AS r
INNER JOIN unresolved AS u ON r.TraceId = u.TraceId
GROUP BY r.run_id, u.TraceId
ORDER BY trace_id;
