-- trustabl.agent_handoff_latent_unguarded -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/agent_handoff_latent_unguarded.yaml
-- Reads the span attributes trustabl.agent_handoff.medium, trustabl.agent_handoff.mapper and
--   trustabl.agent_handoff.target_guard (agent-reliability-otel-labels, profile 1.4.0; written by
--   mark_agent_handoff on the receiving agent's span), trustabl.handoff_id, and the standard
--   gen_ai.agent.name and gen_ai.request.model.
-- Fires once per span whose trustabl.agent_handoff.medium is kv_cache, hidden_state or other (the
--   context arrived as model state, not text) and whose trustabl.agent_handoff.target_guard is
--   none (nothing checked the received state before the receiver generated from it). applied,
--   text and a span without these labels stay silent. Reports the medium, the mapper, the handoff
--   id, the agent and the model, the rule's evidence.
-- SHADOW: the threat rests on one paper, arXiv 2611.34278, and its receiver-side guard is not
--   released code, so today the only fix is to hand off as text. Promotion bar in
--   ../../rules/agent_handoff_latent_unguarded.yaml.
-- Limits: only hosts that call mark_agent_handoff are seen. Repeat calls on one span keep the
--   riskiest, so a row cannot say how many handoffs into the span were unguarded.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String); a missing mapper, trustabl.handoff_id,
--   gen_ai.agent.name or gen_ai.request.model comes back empty. Table name: adjust
--   `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  TraceId,
  SpanId,
  SpanName,
  SpanAttributes['trustabl.agent_handoff.medium'] AS medium,
  SpanAttributes['trustabl.agent_handoff.mapper'] AS mapper,
  SpanAttributes['trustabl.handoff_id']           AS handoff_id,
  SpanAttributes['gen_ai.agent.name']             AS agent_name,
  SpanAttributes['gen_ai.request.model']          AS request_model,
  'trustabl.agent_handoff_latent_unguarded' AS rule_id,
  'high'                                    AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.agent_handoff.medium'] IN ('kv_cache', 'hidden_state', 'other')
  AND SpanAttributes['trustabl.agent_handoff.target_guard'] = 'none'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY Timestamp DESC;
