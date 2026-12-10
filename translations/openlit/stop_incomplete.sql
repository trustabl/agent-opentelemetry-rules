-- trustabl.stop_incomplete -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/stop_incomplete.yaml
-- Fires on every (command, PEP, agent) whose latest status is 'failed', or is still 'pending'
-- longer than pending_max_age_s since that PEP was first reported for the command.
-- Already-disabled hooks (reason already_disabled) are failed or pending too, so they also fire
-- here; stop_hook_already_disabled reports them again as their own condition.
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
--   lookback_s         how far back to read stop spans (default 86400, 24 h). A pending PEP older
--                      than this is not seen, so keep it above pending_max_age_s.
--   pending_max_age_s  how long a PEP may stay pending (default 300, 5 min).

WITH
  86400 AS lookback_s,
  300   AS pending_max_age_s
SELECT
  command_id,
  pep,
  agent_id,
  status,
  reason,
  first_seen,
  dateDiff('second', first_seen, now()) AS age_s,
  'trustabl.stop_incomplete' AS rule_id,
  'high'                     AS severity
FROM (
  SELECT
    SpanAttributes['trustabl.stop.command_id'] AS command_id,
    SpanAttributes['trustabl.pep']             AS pep,
    SpanAttributes['gen_ai.agent.id']          AS agent_id,
    argMax(SpanAttributes['trustabl.stop.pep_status'], Timestamp) AS status,
    argMax(SpanAttributes['trustabl.stop.pep_reason'], Timestamp) AS reason,
    min(Timestamp) AS first_seen
  FROM otel.otel_traces
  WHERE SpanAttributes['trustabl.stop.pep_status'] != ''
    AND SpanAttributes['trustabl.stop.command_id'] != ''
    AND Timestamp >= now() - toIntervalSecond(lookback_s)
  GROUP BY command_id, pep, agent_id
)
WHERE status = 'failed'
   OR (status = 'pending' AND dateDiff('second', first_seen, now()) > pending_max_age_s)
ORDER BY first_seen;
