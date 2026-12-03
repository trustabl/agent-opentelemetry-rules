-- trustabl.fleet_blacklist_active -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/fleet_blacklist_active.yaml
-- Fires on every incident whose latest span carrying trustabl.fleet.blacklist_active says 'true'.
-- An incident whose blacklist was later reported as 'false' (lifted) does not fire.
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
  incident_id,
  top_correlation,
  first_seen,
  last_seen,
  'trustabl.fleet_blacklist_active' AS rule_id,
  'low'                             AS severity
FROM (
  SELECT
    SpanAttributes['trustabl.fleet.incident_id'] AS incident_id,
    argMax(SpanAttributes['trustabl.fleet.blacklist_active'], Timestamp) AS blacklist_active,
    argMax(SpanAttributes['trustabl.fleet.top_correlation'], Timestamp)  AS top_correlation,
    min(Timestamp) AS first_seen,
    max(Timestamp) AS last_seen
  FROM otel.otel_traces
  WHERE SpanAttributes['trustabl.fleet.blacklist_active'] != ''
    AND SpanAttributes['trustabl.fleet.incident_id'] != ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
  GROUP BY incident_id
)
WHERE blacklist_active = 'true'
ORDER BY last_seen DESC;
