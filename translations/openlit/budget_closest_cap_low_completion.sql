-- trustabl.budget_closest_cap_low_completion -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/budget_closest_cap_low_completion.yaml
-- SHADOW: the rule also needs an early-stop (low completion likelihood) signal, and no listed
-- label or producer carries one. The query implements the closest-cap half, using the LATEST
-- trustabl.budget.remaining_pct per pack, meter and agent. early_stop_signal below is a stand-in
-- constant (1 = true) so the query runs; replace it with your own predicate before relying on it.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s         how far back to read (default 86400, 24 h).
--   remaining_pct_max  report when strictly less than this percent is left (default 20).
--   early_stop_signal  STAND-IN for the missing signal (default 1).

WITH
  86400 AS lookback_s,
  20    AS remaining_pct_max,
  1     AS early_stop_signal
SELECT
  SpanAttributes['trustabl.budget.pack_id'] AS pack_id,
  SpanAttributes['trustabl.budget.meter']   AS meter,
  SpanAttributes['gen_ai.agent.id']         AS agent_id,
  argMax(toFloat64OrZero(SpanAttributes['trustabl.budget.remaining_pct']), Timestamp) AS remaining_pct,
  argMaxIf(SpanAttributes['trustabl.budget.response'], Timestamp,
           SpanAttributes['trustabl.budget.response'] != '') AS response,
  'trustabl.budget_closest_cap_low_completion' AS rule_id,
  'medium'                                     AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.budget.remaining_pct'] != ''
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY pack_id, meter, agent_id
HAVING remaining_pct < remaining_pct_max AND early_stop_signal = 1
ORDER BY remaining_pct ASC;
