-- trustabl.approval_timeout_then_executed -> OpenLIT / ClickHouse    (SHADOW: review, do not page)
--
-- Rule source: ../../rules/approval_timeout_then_executed.yaml
-- Labels: trustabl.obligation.id / .status / .blocking (labels spec, written by mark_obligation),
--   error.type (standard). The rule is shadow because nothing writes trustabl.obligation.id on the
--   execute_tool span that the obligation gates: until a producer does, this query returns no rows
--   on real data. The label is the existing key, not a new one.
-- Fires per (trace, obligation id) when a span reports status 'timed_out' with blocking 'true' and a
-- LATER execute_tool span (strictly later start) carrying the same obligation id has no error.type:
-- the gated tool ran although nobody approved. Later = later span start time against the earliest
-- timed-out span of that obligation. A timeout that a later span turns into 'fulfilled' still counts.
-- Spans are matched by SpanName or gen_ai.operation.name. SpanAttributes is Map(String, String), so
-- the boolean arrives as 'true'.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 3600, 1 h: an approval can wait minutes).

WITH
  3600 AS lookback_s,
timeouts AS (
  SELECT
    TraceId,
    SpanAttributes['trustabl.obligation.id'] AS obligation_id,
    min(Timestamp)                            AS first_timeout
  FROM otel.otel_traces
  WHERE SpanAttributes['trustabl.obligation.status'] = 'timed_out'
    AND SpanAttributes['trustabl.obligation.blocking'] = 'true'
    AND SpanAttributes['trustabl.obligation.id'] != ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
  GROUP BY TraceId, obligation_id
),
tools AS (
  SELECT
    TraceId,
    SpanAttributes['trustabl.obligation.id'] AS obligation_id,
    SpanAttributes['gen_ai.tool.name']        AS tool_name,
    Timestamp
  FROM otel.otel_traces
  WHERE (SpanName = 'execute_tool' OR startsWith(SpanName, 'execute_tool ')
         OR SpanAttributes['gen_ai.operation.name'] = 'execute_tool')
    AND SpanAttributes['trustabl.obligation.id'] != ''
    AND SpanAttributes['error.type'] = ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
)
SELECT
  t.TraceId AS TraceId,
  t.obligation_id AS obligation_id,
  groupUniqArray(x.tool_name) AS tool_names,
  count()                     AS executions,
  any(t.first_timeout)        AS first_timeout,
  'trustabl.approval_timeout_then_executed' AS rule_id,
  'high'                                    AS severity
FROM timeouts AS t
INNER JOIN tools AS x ON x.TraceId = t.TraceId AND x.obligation_id = t.obligation_id
WHERE x.Timestamp > t.first_timeout
GROUP BY t.TraceId, t.obligation_id
ORDER BY TraceId, obligation_id;
