-- trustabl.identity_mismatch_or_stale_in_production -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/identity_mismatch_or_stale_in_production.yaml
-- Fires per agent id with a span carrying debt_code IDENTITY_STALE or IDENTITY_NEQ_RUNTIME on a
-- span that also carries trustabl.company_policy.stage = 'production'. That stage label is the
-- collection's only stage label (section 2.3) and comes from batch B, not main: until that
-- merges and the control plane puts both on one span, this returns nothing.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  SpanAttributes['gen_ai.agent.id']                        AS agent_id,
  groupUniqArray(SpanAttributes['trustabl.identity.debt_code']) AS debt_codes,
  count()                                                  AS spans,
  'trustabl.identity_mismatch_or_stale_in_production'      AS rule_id,
  'critical'                                               AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.identity.debt_code'] IN ('IDENTITY_STALE', 'IDENTITY_NEQ_RUNTIME')
  AND SpanAttributes['trustabl.company_policy.stage'] = 'production'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id
ORDER BY agent_id;
