-- trustabl.tool_loop -> OpenLIT / ClickHouse
--
-- Detection query for the tool_loop rule against OpenLIT's ClickHouse backend.
-- OpenLIT stores OTel span data via the standard OpenTelemetry ClickHouse
-- Exporter. Adjust the database/table prefix if your deployment differs from
-- the default `otel.otel_traces`.
--
-- Window (revised 2026-12-10): every window of 5 consecutive calls in the run, not only the last 5.
-- A call counts when its side effect is not pure and it has an input fingerprint (as before). Calls
-- are numbered in trustabl.step_index order (ties by start time). A fingerprint fires when 3 of its
-- calls fall inside 5 consecutive calls, so a loop the agent later broke out of is reported. A run
-- of fewer than 5 calls is one window.
-- One row per (run, fingerprint). step_index is the step_index of the LAST call of the latest
-- window in which that fingerprint has 3 or more calls (Dunetrace v0.6.1: "The signal's step_index
-- is the last call of the latest qualifying window"); call_count is its count in that window.
-- The window is rebuilt from call positions: three same-fingerprint calls at positions p, q, r
-- (p < q < r) fit one window when r - p <= 4, and the latest window that holds them ends at
-- min(run length, p + 4).
--
-- Lookback: only spans from the last 10 minutes are read (the INTERVAL below), so "the whole run" is
-- the part of the run inside that lookback. A loop older than it is not seen, and a loop still inside
-- it fires again on every evaluation: dedupe by trace and step_index (and input_fp, a run can hold
-- several loops).
--
-- Rule source: ../../rules/tool_loop.yaml
-- Schema reference: ../../attribute-profile.yaml

WITH calls AS (
  SELECT
    SpanAttributes['trustabl.run_id']           AS run_id,
    SpanAttributes['trustabl.tool.input_fp']    AS input_fp,
    SpanAttributes['gen_ai.tool.name']          AS tool_name,
    SpanAttributes['trustabl.tool.attempt']     AS attempt,
    toUInt64OrZero(SpanAttributes['trustabl.step_index']) AS step_index,
    -- Position of the call in its run, in step order.
    row_number() OVER (
      PARTITION BY SpanAttributes['trustabl.run_id']
      ORDER BY toUInt64OrZero(SpanAttributes['trustabl.step_index']), Timestamp
    ) AS rn
  FROM otel.otel_traces
  WHERE
    -- Instrumentors name the span either 'execute_tool' or 'execute_tool <tool>'.
    (SpanAttributes['gen_ai.operation.name'] = 'execute_tool'
      OR SpanName = 'execute_tool' OR startsWith(SpanName, 'execute_tool '))
    AND SpanAttributes['trustabl.tool.side_effect'] != 'pure'
    AND SpanAttributes['trustabl.tool.input_fp']    != ''
    AND Timestamp >= now() - INTERVAL 10 MINUTE
),

-- The step_index of each position in a run, so a window end can be turned back into a step_index.
run_steps AS (
  SELECT run_id, arrayMap(x -> x.2, arraySort(x -> x.1, groupArray((rn, step_index)))) AS steps
  FROM calls
  GROUP BY run_id
),

-- The positions of each fingerprint's calls in a run.
per_fp AS (
  SELECT
    run_id,
    input_fp,
    arraySort(groupArray(rn)) AS pos,
    any(tool_name)            AS tool_name,
    argMax(attempt, rn)       AS attempt
  FROM calls
  GROUP BY run_id, input_fp
  HAVING length(pos) >= 3
),

-- i is the first of three calls (pos[i], pos[i+1], pos[i+2]) that fit in 5 consecutive calls.
fits AS (
  SELECT
    f.run_id AS run_id,
    f.input_fp AS input_fp,
    f.tool_name AS tool_name,
    f.attempt AS attempt,
    f.pos AS pos,
    length(s.steps) AS run_len,
    s.steps AS steps,
    arrayFilter(i -> f.pos[i + 2] - f.pos[i] <= 4, range(1, length(f.pos) - 1)) AS firsts
  FROM per_fp AS f
  INNER JOIN run_steps AS s ON s.run_id = f.run_id
),

latest AS (
  SELECT
    run_id, input_fp, tool_name, attempt, pos, steps,
    -- end position of the latest qualifying window
    arrayMax(arrayMap(i -> least(run_len, pos[i] + 4), firsts)) AS end_pos
  FROM fits
  WHERE notEmpty(firsts)
)

SELECT
  run_id,
  input_fp,
  arrayCount(p -> p BETWEEN end_pos - 4 AND end_pos, pos) AS call_count,
  tool_name,
  attempt,
  steps[end_pos] AS step_index,
  'trustabl.tool_loop' AS rule_id,
  'high'               AS severity
FROM latest
ORDER BY call_count DESC, run_id, input_fp;
