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
-- A delegation is BACK when its target agent delegated earlier in the same trace: control returns to
-- an agent that had passed it on (triage -> billing -> triage). Fires per run (trace) with at least
-- min_back_delegations back delegations, ordered by start time (then span id). The default 3 is a
-- ping-pong across five agent runs (triage, billing, triage, billing, triage); four runs stay
-- silent. An orchestrator that calls the same worker many times delegates forward only and is
-- silent.
-- One call counted once: a row repeating a (TraceId, SpanId) already read is dropped.
-- A run still going can fire; each evaluation re-reads the window: dedupe by trace_id.
-- Spans are matched by gen_ai.operation.name or, when it is empty, by SpanName (the name's first word).
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s            how far back to read (default 600, 10 min).
--   min_back_delegations  back delegations in one run needed to fire (default 3).

WITH
  600 AS lookback_s,
  3 AS min_back_delegations,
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
    arrayMap((e, i) -> has(arrayMap(x -> x.3, arraySlice(edges, 1, i - 1)), e.4),
             edges, arrayEnumerate(edges)) AS is_back
  FROM delegations
  WHERE source != '' AND source != target
  GROUP BY TraceId
)
SELECT
  TraceId                                                       AS trace_id,
  arrayCount(b -> b, is_back)                                   AS back_delegations,
  length(edges)                                                 AS delegations,
  arraySort(arrayDistinct(arrayFlatten(arrayMap((e, b) -> if(b, [e.3, e.4], []), edges, is_back))))
                                                                AS loop_agents,
  arrayMap(e -> concat(e.3, ' -> ', e.4), edges)                AS delegation_sequence,
  edges[1].1                                                    AS first_delegation_at,
  'trustabl.delegation_loop'                                    AS rule_id,
  'high'                                                        AS severity
FROM per_run
WHERE arrayCount(b -> b, is_back) >= min_back_delegations
ORDER BY trace_id;
