-- trustabl.no_progress -> OpenLIT / ClickHouse
--
-- Fires when any 3 consecutive tool steps in a run carry the same progress marker. The whole run is
-- scanned (revised 2026-12-10, Dunetrace v0.6.1): a stall the agent later got out of still fires.
-- One row per run (trace). step_index is the step_index of the last call of the latest qualifying
-- window (the third step of the latest 3-in-a-row), progress_marker the marker of that window,
-- windows how many windows qualified. Output change (2026-12-10): the column was third_step_index and
-- the query returned one row per qualifying window; it is now step_index and one row per trace.
-- Lookback: only spans from the last 10 minutes are read (INTERVAL below), so "the whole run" is the
-- part of the run inside that lookback, and a stall still inside it fires again on every evaluation:
-- dedupe by trace and step_index.
-- Consecutive means adjacent in trustabl.step_index order, so a step with a
-- different marker between them resets it. Needs step_index and progress_marker
-- on every execute_tool span; spans without a marker are ignored.
-- Same conventions as query.sql (tool_loop): table otel.otel_traces written by
-- the OpenTelemetry ClickHouse Exporter; adjust the database/table if yours
-- differs; the 10 minute lookback is a tunable, not part of the rule.
-- A run is a trace (TraceId). The root invoke_agent span only exports when it
-- ends, so a row here means the run has finished.
-- Spans are matched by SpanName or gen_ai.operation.name, whichever the
-- instrumentation sets.
--
-- Rule source: ../../rules/no_progress.yaml
-- Schema reference: ../../attribute-profile.yaml

WITH steps AS (
  SELECT
    TraceId,
    SpanAttributes['trustabl.run_id']          AS run_id,
    SpanAttributes['trustabl.progress_marker'] AS marker,
    SpanAttributes['gen_ai.tool.name']         AS tool_name,
    toUInt64OrZero(SpanAttributes['trustabl.step_index']) AS step_index,
    Timestamp
  FROM otel.otel_traces
  WHERE
    (SpanName = 'execute_tool' OR SpanAttributes['gen_ai.operation.name'] = 'execute_tool')
    AND SpanAttributes['trustabl.progress_marker'] != ''
    AND Timestamp >= now() - INTERVAL 10 MINUTE
),

flagged AS (
  SELECT
    TraceId,
    run_id,
    marker,
    tool_name,
    step_index,
    lagInFrame(marker, 1) OVER w AS m1,
    lagInFrame(marker, 2) OVER w AS m2
  FROM steps
  WINDOW w AS (
    PARTITION BY TraceId ORDER BY step_index, Timestamp
    ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
  )
)

SELECT
  argMax(f.run_id, f.step_index)    AS run_id,
  argMax(f.marker, f.step_index)    AS progress_marker,
  max(f.step_index)                 AS step_index,
  argMax(f.tool_name, f.step_index) AS tool_name,
  count()                           AS windows,
  'trustabl.no_progress' AS rule_id,
  'high'                 AS severity
FROM flagged AS f
WHERE f.marker = f.m1 AND f.marker = f.m2
GROUP BY f.TraceId
ORDER BY run_id;
