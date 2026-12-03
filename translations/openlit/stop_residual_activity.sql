-- trustabl.stop_residual_activity -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/stop_residual_activity.yaml
-- A stop is CONFIRMED for an agent when the latest status of every PEP reported for the
-- (command, agent) is 'acked'; it is confirmed at the time of the last of those. Fires when that
-- agent then does something: an invoke_agent, chat, execute_tool or text_completion span for the
-- same gen_ai.agent.id that starts more than grace_s and at most window_s after confirmation
-- and (when the command was resumed) before the resume. Activity later than window_s after
-- confirmation is not reported: the rule watches the period right after a stop, and a long-
-- stopped agent that runs again (a resume nobody recorded, a redeploy) is a different question. Spans that carry trustabl.stop.command_id are the stop's own
-- machinery and are not activity, except a span the emitter flagged with
-- trustabl.stop.residual_activity=true, which counts. A command with a PEP still pending or
-- failed is not confirmed here; stop_incomplete covers it.
-- Resume is read per command: any span with trustabl.stop.resumed=true and that command id ends
-- the window for every agent of the command. If the Console does not emit it, activity within
-- window_s of confirmation still reads as residual after a legitimate resume; window_s bounds
-- that false alarm to the first window_s seconds.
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
--   lookback_s  how far back to read (default 86400, 24 h).
--   window_s    how long after confirmation activity counts (default 600, 10 min).
--   grace_s     activity starting within this many seconds of confirmation is tolerated:
--               clock skew between the PEP and the agent, and calls already in flight (default 5).

WITH
  86400 AS lookback_s,
  600   AS window_s,
  5     AS grace_s
SELECT
  c.command_id AS command_id,
  c.agent_id   AS agent_id,
  c.confirmed_at AS confirmed_at,
  count()          AS residual_spans,
  min(a.Timestamp) AS first_residual_at,
  max(a.Timestamp) AS last_residual_at,
  'trustabl.stop_residual_activity' AS rule_id,
  'critical'                        AS severity
FROM (
  SELECT command_id, agent_id, max(last_ts) AS confirmed_at
  FROM (
    SELECT
      SpanAttributes['trustabl.stop.command_id'] AS command_id,
      SpanAttributes['gen_ai.agent.id']          AS agent_id,
      SpanAttributes['trustabl.pep']             AS pep,
      argMax(SpanAttributes['trustabl.stop.pep_status'], Timestamp) AS status,
      max(Timestamp) AS last_ts
    FROM otel.otel_traces
    WHERE SpanAttributes['trustabl.stop.pep_status'] != ''
      AND SpanAttributes['trustabl.stop.command_id'] != ''
      AND Timestamp >= now() - toIntervalSecond(lookback_s)
    GROUP BY command_id, agent_id, pep
  )
  WHERE agent_id != ''
  GROUP BY command_id, agent_id
  HAVING countIf(status != 'acked') = 0
) AS c
LEFT JOIN (
  SELECT SpanAttributes['trustabl.stop.command_id'] AS command_id, min(Timestamp) AS resumed_at
  FROM otel.otel_traces
  WHERE SpanAttributes['trustabl.stop.resumed'] = 'true'
    AND SpanAttributes['trustabl.stop.command_id'] != ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
  GROUP BY command_id
) AS r ON r.command_id = c.command_id
INNER JOIN (
  SELECT SpanAttributes['gen_ai.agent.id'] AS agent_id, Timestamp
  FROM otel.otel_traces
  WHERE SpanAttributes['gen_ai.agent.id'] != ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
    AND (
      (SpanAttributes['trustabl.stop.command_id'] = ''
        AND (SpanAttributes['gen_ai.operation.name'] IN ('invoke_agent', 'chat', 'execute_tool', 'text_completion')
          OR SpanName IN ('invoke_agent', 'chat', 'execute_tool', 'text_completion')
          OR startsWith(SpanName, 'invoke_agent ') OR startsWith(SpanName, 'chat ')
          OR startsWith(SpanName, 'execute_tool ') OR startsWith(SpanName, 'text_completion ')))
      OR SpanAttributes['trustabl.stop.residual_activity'] = 'true'
    )
) AS a ON a.agent_id = c.agent_id
WHERE a.Timestamp > c.confirmed_at + toIntervalSecond(grace_s)
  AND a.Timestamp <= c.confirmed_at + toIntervalSecond(window_s)
  AND (r.command_id = '' OR a.Timestamp < r.resumed_at)
GROUP BY c.command_id, c.agent_id, c.confirmed_at
ORDER BY first_residual_at;
