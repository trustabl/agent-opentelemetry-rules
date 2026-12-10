-- trustabl.obligation_blocking_open -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/obligation_blocking_open.yaml
-- Fires per obligation id whose LATEST status is 'pending' and whose latest known blocking value
-- is true. A later span with status fulfilled or timed_out ends it. A span that carries a status
-- but no blocking label does not erase an earlier blocking=true.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).
--   min_age_s   seconds an obligation must have been seen before it is reported (default 0).

WITH
  86400 AS lookback_s,
  0     AS min_age_s
SELECT
  SpanAttributes['trustabl.obligation.id'] AS obligation_id,
  argMaxIf(SpanAttributes['trustabl.obligation.status'], Timestamp,
           SpanAttributes['trustabl.obligation.status'] != '')     AS status,
  argMaxIf(SpanAttributes['trustabl.obligation.blocking'], Timestamp,
           SpanAttributes['trustabl.obligation.blocking'] != '')   AS blocking,
  argMaxIf(SpanAttributes['trustabl.obligation.trigger'], Timestamp,
           SpanAttributes['trustabl.obligation.trigger'] != '')    AS trigger,
  any(SpanAttributes['gen_ai.agent.id']) AS agent_id,
  min(Timestamp)                          AS first_seen,
  'trustabl.obligation_blocking_open' AS rule_id,
  'high'                              AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.obligation.id'] != ''
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY obligation_id
HAVING status = 'pending' AND blocking = 'true'
   AND first_seen <= now() - toIntervalSecond(min_age_s)
ORDER BY first_seen ASC;
