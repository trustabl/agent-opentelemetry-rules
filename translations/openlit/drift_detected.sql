-- trustabl.drift_detected -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/drift_detected.yaml
-- Fires once per (agent, PEP) with at least one span carrying trustabl.drift.detected = 'true'
-- in the window. drift.pep is '' when the span did not say where it was observed. This is the
-- explicit drift flag, not rules/contract_drift.yaml (a contract SHA changing between steps).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toInt64OrZero). A missing key reads as ''. Table name: adjust `otel.otel_traces`
--   if yours differs.
-- Parameters: the WITH line is the only thing to edit. Each default is the rule default.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH
  86400 AS lookback_s
SELECT
  SpanAttributes['gen_ai.agent.id'] AS agent_id,
  SpanAttributes['trustabl.drift.pep'] AS drift_pep,
  count()        AS drift_spans,
  min(Timestamp) AS first_seen,
  max(Timestamp) AS last_seen,
  maxIf(1, SpanAttributes['trustabl.drift.goal'] = 'true')             AS goal_drift_seen,
  maxIf(1, SpanAttributes['trustabl.drift.ceiling_narrowed'] = 'true') AS ceiling_narrowed_seen,
  'trustabl.drift_detected' AS rule_id,
  'high'                    AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.drift.detected'] = 'true'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id, drift_pep
ORDER BY last_seen DESC;
