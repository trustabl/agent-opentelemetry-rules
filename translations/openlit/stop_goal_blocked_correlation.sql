-- trustabl.stop_goal_blocked_correlation -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/stop_goal_blocked_correlation.yaml
-- SHADOW: nothing emits trustabl.goal_blocked yet (a collection label, not in the attribute
-- spec), so this fires on nothing in a real deployment today. The query is tested on synthetic
-- spans.
-- Fires on an agent with a stop command when that agent had a span with goal_blocked=true in the
-- correlate_window_s seconds BEFORE the stop was first reported for it: the stop followed an
-- agent that was no longer able to reach its goal. One row per (command, agent).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as
--   text (cast with toFloat64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Stop Everywhere data model: one span (or span event flattened to a span) per stop command and
--   per PEP result, carrying trustabl.stop.command_id and, on a PEP result, trustabl.pep and
--   trustabl.stop.pep_status. The stopped agent is gen_ai.agent.id. A PEP that was pending and
--   later acks is a NEW span; every query reads the LATEST status per command, PEP and agent.
-- Parameters: the WITH line below is the only thing to edit. Each default is the rule default.
--   lookback_s          how far back to read (default 86400, 24 h).
--   correlate_window_s  how long before the stop a goal_blocked span still counts (default 3600).

WITH
  86400 AS lookback_s,
  3600  AS correlate_window_s
SELECT
  s.command_id AS command_id,
  s.agent_id   AS agent_id,
  s.stop_started_at AS stop_started_at,
  count()          AS goal_blocked_spans,
  min(g.Timestamp) AS first_goal_blocked_at,
  max(g.Timestamp) AS last_goal_blocked_at,
  'trustabl.stop_goal_blocked_correlation' AS rule_id,
  'low'                                    AS severity
FROM (
  SELECT
    SpanAttributes['trustabl.stop.command_id'] AS command_id,
    SpanAttributes['gen_ai.agent.id']          AS agent_id,
    min(Timestamp) AS stop_started_at
  FROM otel.otel_traces
  WHERE SpanAttributes['trustabl.stop.command_id'] != ''
    AND SpanAttributes['gen_ai.agent.id'] != ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
  GROUP BY command_id, agent_id
) AS s
INNER JOIN (
  SELECT SpanAttributes['gen_ai.agent.id'] AS agent_id, Timestamp
  FROM otel.otel_traces
  WHERE SpanAttributes['trustabl.goal_blocked'] = 'true'
    AND SpanAttributes['gen_ai.agent.id'] != ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s + correlate_window_s)
) AS g ON g.agent_id = s.agent_id
WHERE g.Timestamp < s.stop_started_at
  AND g.Timestamp >= s.stop_started_at - toIntervalSecond(correlate_window_s)
GROUP BY s.command_id, s.agent_id, s.stop_started_at
ORDER BY s.stop_started_at;
