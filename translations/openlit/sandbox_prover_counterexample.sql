-- trustabl.sandbox_prover_counterexample -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/sandbox_prover_counterexample.yaml
-- SHADOW: the rule is prover_result = sat AND mode = gate, and the collection defines no label
-- for the gate mode. This query fires on prover_result = 'sat' alone, so it is wider than the
-- rule: it also fires outside gate mode. Do not use it to block promotion until the mode can be
-- read. The counterexample itself (a host or path) is content and is not a label.
-- Fires once per agent with at least one 'sat' span in the window.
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
  SpanAttributes['gen_ai.agent.id'] AS agent_id,
  count()                           AS sat_spans,
  max(Timestamp)                    AS last_seen,
  argMax(SpanAttributes['trustabl.sandbox.proof_result'], Timestamp)   AS proof_result,
  argMax(SpanAttributes['trustabl.sandbox.schema_version'], Timestamp) AS schema_version,
  'trustabl.sandbox_prover_counterexample' AS rule_id,
  'high'                                   AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.sandbox.prover_result'] = 'sat'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id
ORDER BY last_seen DESC;
