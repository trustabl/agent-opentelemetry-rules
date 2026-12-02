-- trustabl.intent_observed_only_allow -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/intent_observed_only_allow.yaml
-- Fires per (trace, intent rule) with a span where trustabl.intent.rule_source = 'observed' and decision =
-- 'allow', and no span of the same trace and rule id with source config, owner, baseline or
-- analyzer. trustabl.decision is named only in the collection's sample alert and nothing emits
-- it, so this returns nothing until a producer exists. "Same trace and rule id" is an assumption.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  TraceId                                            AS trace_id,
  SpanAttributes['trustabl.intent.rule_id']          AS intent_rule_id,
  anyLast(SpanAttributes['gen_ai.agent.id'])         AS agent_id,
  'trustabl.intent_observed_only_allow'              AS rule_id,
  'medium'                                           AS severity
FROM otel.otel_traces
WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
  AND SpanAttributes['trustabl.intent.rule_id'] != ''
GROUP BY TraceId, intent_rule_id
HAVING countIf(SpanAttributes['trustabl.intent.rule_source'] = 'observed'
               AND SpanAttributes['trustabl.decision'] = 'allow') > 0
   AND countIf(SpanAttributes['trustabl.intent.rule_source']
               IN ('config', 'owner', 'baseline', 'analyzer')) = 0
ORDER BY trace_id, intent_rule_id;
