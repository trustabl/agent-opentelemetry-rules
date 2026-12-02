-- trustabl.composition_ceiling_probe -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/composition_ceiling_probe.yaml
-- Fires per (agent id, pattern) for a span with probe.pattern ceiling_probe or distributed_probe.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  SpanAttributes['gen_ai.agent.id']         AS agent_id,
  SpanAttributes['trustabl.probe.pattern']  AS pattern,
  count()                                   AS spans,
  anyLast(SpanAttributes['trustabl.session.band']) AS band,
  'trustabl.composition_ceiling_probe'      AS rule_id,
  'high'                                    AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.probe.pattern'] IN ('ceiling_probe', 'distributed_probe')
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id, pattern
ORDER BY agent_id, pattern;
