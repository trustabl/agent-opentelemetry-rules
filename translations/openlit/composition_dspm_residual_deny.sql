-- trustabl.composition_dspm_residual_deny -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/composition_dspm_residual_deny.yaml
-- Fires per trace that has a span with dspm.residual_verdict = 'deny' AND a span with
-- admit.verdict 'allow' or 'allow_obligations' (the "allowed path"). Tying the two spans by
-- trace id is an assumption; the collection does not say how they are tied.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  TraceId                                                    AS trace_id,
  anyIf(SpanAttributes['gen_ai.agent.id'],
        SpanAttributes['trustabl.dspm.residual_verdict'] = 'deny'
        AND SpanAttributes['gen_ai.agent.id'] != '')         AS agent_id,
  countIf(SpanAttributes['trustabl.dspm.residual_verdict'] = 'deny') AS denies,
  'trustabl.composition_dspm_residual_deny'                  AS rule_id,
  'low'                                                      AS severity
FROM otel.otel_traces
WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
  AND TraceId != ''
GROUP BY TraceId
HAVING countIf(SpanAttributes['trustabl.dspm.residual_verdict'] = 'deny') > 0
   AND countIf(SpanAttributes['trustabl.admit.verdict'] IN ('allow', 'allow_obligations')) > 0
ORDER BY trace_id;
