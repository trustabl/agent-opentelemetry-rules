-- trustabl.data_ip_to_public_model -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/data_ip_to_public_model.yaml
-- Fires per agent and entity for a span whose detected entity starts with 'custom:' and whose
-- routing target is 'public' and whose action is none of mask, redact, block, route_local.
-- SHADOW: the collection's trigger ends in "allow", and no label carries a decision. "No protective
-- action recorded" stands in for it, which is wider than the rule (a PEP that forgot to label its
-- action is reported). Replace the last condition once a decision label exists.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH
  86400 AS lookback_s
SELECT
  SpanAttributes['gen_ai.agent.id']              AS agent_id,
  SpanAttributes['trustabl.data.detected_entity'] AS detected_entity,
  count()        AS spans,
  min(Timestamp) AS first_seen,
  max(Timestamp) AS last_seen,
  'trustabl.data_ip_to_public_model' AS rule_id,
  'high'                             AS severity
FROM otel.otel_traces
WHERE startsWith(SpanAttributes['trustabl.data.detected_entity'], 'custom:')
  AND SpanAttributes['trustabl.data.routing_target'] = 'public'
  AND SpanAttributes['trustabl.data.action'] NOT IN ('mask', 'redact', 'block', 'route_local')
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id, detected_entity
ORDER BY last_seen DESC;
