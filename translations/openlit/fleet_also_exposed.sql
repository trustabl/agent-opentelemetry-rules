-- trustabl.fleet_also_exposed -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/fleet_also_exposed.yaml
-- SHADOW: the rule is also_exposed > 0 AND incident severity >= High, and the collection defines
-- no label for incident severity. This query fires on also_exposed > 0 alone, so it is wider than
-- the rule: it lists incidents of every severity. Do not use it to recommend Stop Everywhere until
-- severity can be read.
-- Reads the LATEST trustabl.fleet.also_exposed per incident (the count can change as the incident
-- is correlated further).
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
  also_exposed,
  top_correlation,
  correlation_rank,
  last_seen,
  'trustabl.fleet_also_exposed' AS rule_id,
  'high'                        AS severity
FROM (
  SELECT
    SpanAttributes['trustabl.fleet.incident_id'] AS incident_id,
    toInt64OrZero(argMaxIf(SpanAttributes['trustabl.fleet.also_exposed'], Timestamp,
                           SpanAttributes['trustabl.fleet.also_exposed'] != '')) AS also_exposed,
    argMax(SpanAttributes['trustabl.fleet.top_correlation'], Timestamp)         AS top_correlation,
    argMax(SpanAttributes['trustabl.fleet.correlation_rank'], Timestamp)        AS correlation_rank,
    max(Timestamp) AS last_seen
  FROM otel.otel_traces
  WHERE SpanAttributes['trustabl.fleet.also_exposed'] != ''
    AND SpanAttributes['trustabl.fleet.incident_id'] != ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
  GROUP BY incident_id
)
WHERE also_exposed > 0
ORDER BY also_exposed DESC;
