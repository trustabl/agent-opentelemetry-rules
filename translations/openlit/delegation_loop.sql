-- trustabl.delegation_loop -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/delegation_loop.yaml
-- Standard OpenTelemetry names: gen_ai.operation.name, gen_ai.agent.name, gen_ai.agent.id. No
--   trustabl.* label.
-- A delegation is an invoke_agent span with an agent name nested under another invoke_agent span
-- with a different agent name: the outer agent delegated to the inner one. The name is
-- gen_ai.agent.name, or gen_ai.agent.id when no name is written; the outer agent is the nearest
-- ancestor (by ParentSpanId, up to 64 levels) that has one. This covers both ways the OpenAI Agents
-- SDK delegates, as OpenLIT 1.45.1 records them: a handoff is an "invoke_agent <target>" span
-- inside the source agent's turn, and an agent run as a tool (Agent.as_tool) is the target's
-- invoke_agent span under the tool's execute_tool span inside the caller.
-- A delegation is REPEATED when the same agent hands control to the same agent again (same source
-- and target) after control came back to the source in between from downstream: a delegation into
-- it from an agent reached since the earlier one (its target, or a target after it). triage ->
-- billing, billing -> triage, triage -> billing again. Fires per run (trace) with at least
-- min_repeated_delegations repeated delegations, ordered by start time (then span id). The default 2
-- is a second round trip between two agents (triage, billing, triage, billing, triage: five agent
-- runs, Dunetrace's boundary); four runs stay silent. A hub that routes to different agents once
-- each (triage -> billing -> triage -> refund -> triage -> shipping -> triage) repeats nothing and
-- is silent; so is an orchestrator that calls the same worker many times, even a worker that calls
-- a sub-worker each time (no delegation comes back up). A cycle through three agents repeats too
-- (a -> b -> c -> a -> b).
-- One delegation counted once: a row repeating a (TraceId, SpanId) already read is dropped (it keeps
--   the delegations count right; two copies of one delegation have nothing between them, so they
--   could not make a repeat).
-- A run still going can fire; each evaluation re-reads the window: dedupe by trace_id.
-- Spans are matched by gen_ai.operation.name or, when it is empty, by SpanName (the name's first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s            how far back to read (default 600, 10 min).
--   min_repeated_delegations  repeated delegations in one run needed to fire (default 2).

WITH
  600 AS lookback_s,
  2 AS min_repeated_delegations,
spans AS (
  SELECT
    TraceId,
    SpanId,
    ParentSpanId,
    Timestamp,
    if(SpanAttributes['gen_ai.operation.name'] != '', SpanAttributes['gen_ai.operation.name'],
       splitByChar(' ', SpanName)[1]) AS op,
    if(op = 'invoke_agent',
       if(SpanAttributes['gen_ai.agent.name'] != '', SpanAttributes['gen_ai.agent.name'],
          SpanAttributes['gen_ai.agent.id']),
       '') AS agent
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
  LIMIT 1 BY TraceId, SpanId
),
trees AS (
  SELECT
    TraceId,
    CAST((groupArray(SpanId), groupArray((ParentSpanId, agent))),
         'Map(String, Tuple(String, String))') AS up
  FROM spans
  GROUP BY TraceId
),
delegations AS (
  SELECT
    s.TraceId AS TraceId,
    s.Timestamp AS Timestamp,
    s.SpanId AS SpanId,
    arrayFold((acc, i) -> if(acc.2 != '', acc, t.up[acc.1]), range(64), (s.ParentSpanId, '')).2 AS source,
    s.agent AS target
  FROM spans AS s
  INNER JOIN trees AS t ON t.TraceId = s.TraceId
  WHERE s.agent != ''
),
per_run AS (
  SELECT
    TraceId,
    arraySort(x -> (x.1, x.2), groupArray((Timestamp, SpanId, source, target))) AS edges,
    -- for each delegation, the position of the last earlier one with the same source and target
    arrayMap((e, i) -> arrayLastIndex(x -> x.3 = e.3 AND x.4 = e.4, arraySlice(edges, 1, i - 1)),
             edges, arrayEnumerate(edges)) AS prev,
    -- repeated: there was one, and between them control came back to this source from downstream:
    -- a delegation into it from an agent reached since the earlier one (its target, or a target
    -- after it). A fresh call from above (an orchestrator calling its worker again) is not a return.
    arrayMap((e, i, j) -> j > 0 AND arrayExists(k -> edges[k].4 = e.3
                                                     AND has(arrayMap(x -> x.4, arraySlice(edges, j, k - j)), edges[k].3),
                                                range(j + 1, i)),
             edges, arrayEnumerate(edges), prev) AS is_repeat
  FROM delegations
  WHERE source != '' AND source != target
  GROUP BY TraceId
)
SELECT
  TraceId                                                       AS trace_id,
  arrayCount(b -> b, is_repeat)                                 AS repeated_delegations,
  length(edges)                                                 AS delegations,
  arraySort(arrayDistinct(arrayFlatten(arrayMap((e, b) -> if(b, [e.3, e.4], []), edges, is_repeat))))
                                                                AS loop_agents,
  arrayMap(e -> concat(e.3, ' -> ', e.4), edges)                AS delegation_sequence,
  edges[1].1                                                    AS first_delegation_at,
  'trustabl.delegation_loop'                                    AS rule_id,
  'high'                                                        AS severity
FROM per_run
WHERE arrayCount(b -> b, is_repeat) >= min_repeated_delegations
ORDER BY trace_id;
