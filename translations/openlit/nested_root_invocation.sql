-- trustabl.nested_root_invocation -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/nested_root_invocation.yaml
-- Standard OpenTelemetry names only: gen_ai.agent.invocation.root (semantic-conventions-genai
--   PR #689, commit 366c18d5), gen_ai.operation.name, resource attribute service.instance.id.
-- Fires on an invoke_agent span with gen_ai.agent.invocation.root = 'true' that has an
--   invoke_agent ancestor in the same trace with the same service.instance.id.
-- The walk goes up through ParentSpanId, one parent per step, and continues only while the parent
--   exists in the same trace and has the candidate's non-empty service.instance.id. It stops at a
--   span entered from a remote caller (SpanKind Server or Consumer), so a cross-process parent is
--   never an ancestor. Absent root, or root = 'false', is never reported (the spec says
--   instrumentations never set false).
-- Limits: only invoke_agent ancestors are checked (not invoke_workflow or framework entrypoints);
--   both spans need service.instance.id; a missing intermediate span ends the walk.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`). service.instance.id is in ResourceAttributes. SpanAttributes is
--   Map(String, String), so the boolean arrives as 'true'.
-- Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read candidate spans (default 86400, 24 h).
--   max_depth   how many parents to walk up (default 32).

WITH RECURSIVE
  86400 AS lookback_s,
  32    AS max_depth,
  candidates AS (
    SELECT TraceId, SpanId, ParentSpanId, SpanKind,
           ResourceAttributes['service.instance.id'] AS inst
    FROM otel.otel_traces
    WHERE (SpanAttributes['gen_ai.operation.name'] = 'invoke_agent'
           OR SpanName = 'invoke_agent' OR startsWith(SpanName, 'invoke_agent '))
      AND SpanAttributes['gen_ai.agent.invocation.root'] = 'true'
      AND ResourceAttributes['service.instance.id'] != ''
      AND Timestamp >= now() - toIntervalSecond(lookback_s)
  ),
  walk AS (
    -- depth 0 is the candidate itself; each step adds its parent when that parent is in the same
    -- process and the current span was not entered from a remote caller.
    SELECT TraceId, SpanId AS origin, inst, ParentSpanId AS next_id, SpanKind AS cur_kind,
           toUInt32(0) AS depth, 0 AS is_invoke_agent, '' AS ancestor_span_id
    FROM candidates
    UNION ALL
    SELECT w.TraceId, w.origin, w.inst, p.ParentSpanId, p.SpanKind,
           w.depth + 1,
           (p.SpanAttributes['gen_ai.operation.name'] = 'invoke_agent'
            OR p.SpanName = 'invoke_agent' OR startsWith(p.SpanName, 'invoke_agent ')),
           p.SpanId
    FROM walk AS w
    INNER JOIN otel.otel_traces AS p
      ON p.TraceId = w.TraceId AND p.SpanId = w.next_id
    WHERE w.depth < max_depth
      AND w.next_id != ''
      AND lower(replace(w.cur_kind, 'SPAN_KIND_', '')) NOT IN ('server', 'consumer')
      AND p.ResourceAttributes['service.instance.id'] = w.inst
  )
SELECT
  w.TraceId AS TraceId,
  w.origin  AS SpanId,
  any(c.inst) AS service_instance_id,
  argMin(w.ancestor_span_id, w.depth) AS ancestor_span_id,
  'trustabl.nested_root_invocation' AS rule_id,
  'low'                             AS severity
FROM walk AS w
INNER JOIN candidates AS c ON c.TraceId = w.TraceId AND c.SpanId = w.origin
WHERE w.depth >= 1 AND w.is_invoke_agent
GROUP BY w.TraceId, w.origin;
