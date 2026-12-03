-- trustabl.containment_hook_disabled -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/containment_hook_disabled.yaml
-- Fires on every agent whose latest trustabl.hook.status is 'disabled' while its latest
-- trustabl.containment_level is constrain, isolate or graduate. The two labels come from
-- different emitters (endpoint and control plane), so each is read as the latest value across the
-- agent's spans; when both are on one span that is the same thing. An agent with no hook.status
-- span, or no containment_level span, in the window does not fire.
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
  agent_id,
  hook_status,
  containment_level,
  hook_seen_at,
  level_seen_at,
  'trustabl.containment_hook_disabled' AS rule_id,
  'high'                               AS severity
FROM (
  SELECT
    SpanAttributes['gen_ai.agent.id'] AS agent_id,
    argMaxIf(SpanAttributes['trustabl.hook.status'], Timestamp,
             SpanAttributes['trustabl.hook.status'] != '')        AS hook_status,
    maxIf(Timestamp, SpanAttributes['trustabl.hook.status'] != '') AS hook_seen_at,
    argMaxIf(SpanAttributes['trustabl.containment_level'], Timestamp,
             SpanAttributes['trustabl.containment_level'] != '')  AS containment_level,
    maxIf(Timestamp, SpanAttributes['trustabl.containment_level'] != '') AS level_seen_at
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
    AND SpanAttributes['gen_ai.agent.id'] != ''
    AND (SpanAttributes['trustabl.hook.status'] != ''
         OR SpanAttributes['trustabl.containment_level'] != '')
  GROUP BY agent_id
)
WHERE hook_status = 'disabled'
  AND containment_level IN ('constrain', 'isolate', 'graduate')
ORDER BY hook_seen_at;
