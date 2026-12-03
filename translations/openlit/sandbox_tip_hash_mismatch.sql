-- trustabl.sandbox_tip_hash_mismatch -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/sandbox_tip_hash_mismatch.yaml
-- Fires on every agent whose latest trustabl.sandbox.tip_hash differs from its latest
-- trustabl.sandbox.loaded_hash, when the mismatch has held for more than settle_s seconds (since
-- the later of the two last updates). A freshly compiled tip that the enforcement point has not
-- loaded yet is a rollout, not drift. An agent with only one of the two hashes does not fire.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toInt64OrZero). A missing key reads as ''. Table name: adjust `otel.otel_traces`
--   if yours differs.
-- Parameters: the WITH line is the only thing to edit. Each default is the rule default.
--   lookback_s  how far back to read (default 86400, 24 h).
--   settle_s    seconds a mismatch must have held (default 60).

WITH
  86400 AS lookback_s,
  60    AS settle_s
SELECT
  agent_id,
  tip_hash,
  loaded_hash,
  tip_seen_at,
  loaded_seen_at,
  dateDiff('second', greatest(tip_seen_at, loaded_seen_at), now()) AS mismatch_age_s,
  'trustabl.sandbox_tip_hash_mismatch' AS rule_id,
  'high'                               AS severity
FROM (
  SELECT
    SpanAttributes['gen_ai.agent.id'] AS agent_id,
    argMaxIf(SpanAttributes['trustabl.sandbox.tip_hash'], Timestamp,
             SpanAttributes['trustabl.sandbox.tip_hash'] != '')         AS tip_hash,
    maxIf(Timestamp, SpanAttributes['trustabl.sandbox.tip_hash'] != '')  AS tip_seen_at,
    argMaxIf(SpanAttributes['trustabl.sandbox.loaded_hash'], Timestamp,
             SpanAttributes['trustabl.sandbox.loaded_hash'] != '')      AS loaded_hash,
    maxIf(Timestamp, SpanAttributes['trustabl.sandbox.loaded_hash'] != '') AS loaded_seen_at
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
    AND SpanAttributes['gen_ai.agent.id'] != ''
    AND (SpanAttributes['trustabl.sandbox.tip_hash'] != ''
         OR SpanAttributes['trustabl.sandbox.loaded_hash'] != '')
  GROUP BY agent_id
)
WHERE tip_hash != ''
  AND loaded_hash != ''
  AND tip_hash != loaded_hash
  AND dateDiff('second', greatest(tip_seen_at, loaded_seen_at), now()) > settle_s
ORDER BY mismatch_age_s DESC;
