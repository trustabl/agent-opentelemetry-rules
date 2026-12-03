-- trustabl.cot_low_faithfulness_high_stakes -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/cot_low_faithfulness_high_stakes.yaml
-- Fires per agent and run when the LATEST faithfulness score is below faithfulness_min OR the latest
-- causal load-bearing percentage is below causal_min_pct, AND the same agent and run touched
-- regulated data (any trustabl.data.detected_entity) or money (a non-zero trustabl.spend.wallet_delta).
-- A span with no run id joins on the agent alone. A group with no agent id is not reported.
-- The money arm reads a label of batch B (Budget and Spending Controls); without it only the data
-- arm can fire.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrNull). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s        how far back to read (default 86400, 24 h).
--   faithfulness_min  a score below this is low (default 0.5).
--   causal_min_pct    a load-bearing percentage below this is low (default 20).

WITH
  86400 AS lookback_s,
  0.5   AS faithfulness_min,
  20    AS causal_min_pct
SELECT
  SpanAttributes['gen_ai.agent.id'] AS agent_id,
  SpanAttributes['trustabl.run_id'] AS run_id,
  argMaxIf(toFloat64OrNull(SpanAttributes['trustabl.cot.faithfulness_score']), Timestamp,
           SpanAttributes['trustabl.cot.faithfulness_score'] != '')       AS faithfulness_score,
  argMaxIf(toFloat64OrNull(SpanAttributes['trustabl.cot.causal_load_bearing_pct']), Timestamp,
           SpanAttributes['trustabl.cot.causal_load_bearing_pct'] != '')  AS causal_pct,
  argMaxIf(SpanAttributes['trustabl.cot.verifier_result'], Timestamp,
           SpanAttributes['trustabl.cot.verifier_result'] != '')          AS verifier_result,
  argMaxIf(SpanAttributes['trustabl.ebte.finding_id'], Timestamp,
           SpanAttributes['trustabl.ebte.finding_id'] != '')              AS finding_id,
  groupUniqArrayIf(SpanAttributes['trustabl.data.detected_entity'],
                   SpanAttributes['trustabl.data.detected_entity'] != '') AS entities,
  maxIf(abs(toFloat64OrZero(SpanAttributes['trustabl.spend.wallet_delta'])),
        SpanAttributes['trustabl.spend.wallet_delta'] != '')              AS money_moved,
  max(Timestamp) AS last_seen,
  'trustabl.cot_low_faithfulness_high_stakes' AS rule_id,
  'high'                                      AS severity
FROM otel.otel_traces
WHERE SpanAttributes['gen_ai.agent.id'] != ''
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY agent_id, run_id
HAVING (faithfulness_score < faithfulness_min OR causal_pct < causal_min_pct)
   AND (length(entities) > 0 OR money_moved > 0)
ORDER BY last_seen DESC;
