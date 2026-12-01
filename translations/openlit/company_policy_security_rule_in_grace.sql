-- trustabl.company_policy_security_rule_in_grace -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/company_policy_security_rule_in_grace.yaml
-- SHADOW: the rule needs a decision (allow / block) on the same span, and no listed label or
-- producer carries it. The query reads 'trustabl.decision', the name in the collection's sample
-- alert (section 4.2), which nothing emits yet; it fires on nothing in a real deployment today.
-- Fires on a span of an agent that was ALLOWED while a security rule at enforcement=block still
-- has grace days left.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  SpanAttributes['gen_ai.agent.id']                          AS agent_id,
  SpanAttributes['trustabl.company_policy.version']          AS policy_version,
  SpanAttributes['trustabl.company_policy.rule_id']          AS policy_rule_id,
  toInt64OrZero(SpanAttributes['trustabl.company_policy.grace_remaining_days']) AS grace_remaining_days,
  count()              AS spans,
  'trustabl.company_policy_security_rule_in_grace' AS rule_id,
  'critical'           AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.company_policy.security_rule'] = 'true'
  AND SpanAttributes['trustabl.company_policy.enforcement'] = 'block'
  AND SpanAttributes['trustabl.company_policy.grace_remaining_days'] != ''
  AND toInt64OrZero(SpanAttributes['trustabl.company_policy.grace_remaining_days']) > 0
  AND SpanAttributes['trustabl.decision'] = 'allow'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id, policy_version, policy_rule_id, grace_remaining_days
ORDER BY grace_remaining_days ASC;
