-- trustabl.write_after_budget_stop -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/write_after_budget_stop.yaml (source: arXiv:2612.09477)
-- A stop signal is a span with trustabl.budget.response = 'stop', or with
-- trustabl.budget.remaining_pct <= remaining_pct_stop and a response other than pause_hitl. It is read per trace and agent, at its
-- EARLIEST span. Fires for each execute_tool span with trustabl.tool.side_effect write or
-- irreversible that starts strictly after it. A write that started before or at the stop is
-- silent (a call in flight counts as before). The run is the trace: trustabl.run_id is on the root
-- span only unless the caller passes it, and step_index is on tool spans only, so order is by
-- span start time. If both spans carry gen_ai.agent.id they must match; if either has none the
-- trace decides. pause_hitl is NOT covered: no label records a human approval, so a write after a pause could be
-- the approved flow. A budget top-up is not seen.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): numbers arrive as text (toFloat64OrNull, so an empty or
--   non-numeric value is NULL and never reads as 0). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s         how far back to read (default 86400, 24 h).
--   remaining_pct_stop remaining percent at or below which the budget counts as exhausted (0).

WITH
  86400 AS lookback_s,
  0     AS remaining_pct_stop
SELECT
  w.TraceId  AS trace_id,
  s.agent_id AS agent_id,
  any(w.run_id) AS run_id,
  s.stop_at  AS stop_at,
  count()          AS writes_after_stop,
  min(w.Timestamp) AS first_write_at,
  groupUniqArray(w.tool_name) AS tools,
  'trustabl.write_after_budget_stop' AS rule_id,
  'high'                             AS severity
FROM (
  SELECT
    TraceId,
    SpanAttributes['gen_ai.agent.id'] AS agent_id,
    min(Timestamp) AS stop_at
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
    AND (SpanAttributes['trustabl.budget.response'] = 'stop'
         OR (SpanAttributes['trustabl.budget.response'] != 'pause_hitl'
             AND toFloat64OrNull(SpanAttributes['trustabl.budget.remaining_pct']) <= remaining_pct_stop))
  GROUP BY TraceId, agent_id
) AS s
INNER JOIN (
  SELECT
    TraceId,
    Timestamp,
    SpanAttributes['gen_ai.agent.id']  AS agent_id,
    SpanAttributes['trustabl.run_id']  AS run_id,
    SpanAttributes['gen_ai.tool.name'] AS tool_name
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
    -- Instrumentors name the span either 'execute_tool' or 'execute_tool <tool>'.
    AND (SpanAttributes['gen_ai.operation.name'] = 'execute_tool'
         OR SpanName = 'execute_tool' OR startsWith(SpanName, 'execute_tool '))
    AND SpanAttributes['trustabl.tool.side_effect'] IN ('write', 'irreversible')
) AS w ON w.TraceId = s.TraceId
WHERE w.Timestamp > s.stop_at
  AND (s.agent_id = '' OR w.agent_id = '' OR s.agent_id = w.agent_id)
GROUP BY trace_id, agent_id, stop_at
ORDER BY first_write_at ASC;
