-- trustabl.obligation_timed_out -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/obligation_timed_out.yaml
-- Fires per obligation id whose LATEST status is 'timed_out'. A later span with status
-- 'fulfilled' clears it.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  SpanAttributes['trustabl.obligation.id'] AS obligation_id,
  argMaxIf(SpanAttributes['trustabl.obligation.status'], Timestamp,
           SpanAttributes['trustabl.obligation.status'] != '')   AS status,
  argMaxIf(SpanAttributes['trustabl.obligation.trigger'], Timestamp,
           SpanAttributes['trustabl.obligation.trigger'] != '')  AS trigger,
  argMaxIf(SpanAttributes['trustabl.obligation.blocking'], Timestamp,
           SpanAttributes['trustabl.obligation.blocking'] != '') AS blocking,
  any(SpanAttributes['gen_ai.agent.id']) AS agent_id,
  max(Timestamp)                         AS last_seen,
  'trustabl.obligation_timed_out' AS rule_id,
  'high'                          AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.obligation.id'] != ''
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY obligation_id
HAVING status = 'timed_out'
ORDER BY last_seen DESC;
