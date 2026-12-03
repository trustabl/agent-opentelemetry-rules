-- trustabl.company_policy_waiver_expiring -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/company_policy_waiver_expiring.yaml
-- SHADOW: no label carries a waiver's own expiry. The query uses the LATEST
-- trustabl.company_policy.grace_remaining_days per waiver and agent as a stand-in, which is only
-- right if the control plane sets it to the waiver's remaining days on spans with a waiver_id.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).
--   warn_days   report a waiver at or below this many remaining days (default 3).

WITH
  86400 AS lookback_s,
  3     AS warn_days
SELECT
  SpanAttributes['trustabl.company_policy.waiver_id'] AS waiver_id,
  SpanAttributes['gen_ai.agent.id']                   AS agent_id,
  argMax(toInt64OrZero(SpanAttributes['trustabl.company_policy.grace_remaining_days']), Timestamp)
                                                      AS remaining_days,
  argMax(SpanAttributes['trustabl.company_policy.rule_id'], Timestamp) AS policy_rule_id,
  'trustabl.company_policy_waiver_expiring' AS rule_id,
  'medium'                                  AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.company_policy.waiver_id'] != ''
  AND SpanAttributes['trustabl.company_policy.grace_remaining_days'] != ''
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY waiver_id, agent_id
HAVING remaining_days <= warn_days
ORDER BY remaining_days ASC;
