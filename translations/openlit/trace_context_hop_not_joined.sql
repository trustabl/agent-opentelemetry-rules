-- trustabl.trace_context_hop_not_joined -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/trace_context_hop_not_joined.yaml
-- Reads the span attributes trustabl.trace_context.carrier and trustabl.trace_context.hop
--   (agent-reliability-otel-labels, profile 1.4.0; written by mark_trace_context on the caller's
--   client span for a call to an MCP server, integration platform or gateway), the standard
--   mcp.method.name and server.address, the resource attribute service.name, ParentSpanId and the
--   Links columns.
-- Fires on a client span whose trustabl.trace_context.carrier is mcp_meta, http_header or
--   vendor_header (trace context was sent) when nothing in another service continued or linked the
--   trace. Workato, for example, ignores a standard traceparent and joins only on its own header.
--   Joined means either:
--   - a span below this one in the same trace (a child, its child, and so on) has a non-empty
--     service.name that differs from this span's; a pass-through gateway with no span of its own
--     still counts when the upstream reports; or
--   - a span of another service links to this span. A link names a trace and a span, so both are
--     matched; a link from the caller's own service does not count.
--   tool_arguments and none are left to trace_context_in_tool_arguments and
--   trace_context_not_sent, so the three never fire together.
-- The walk goes down ParentSpanId, one level per step, up to max_depth. Each step is filtered by
--   the candidates' TraceId and the lookback, because ParentSpanId has no index and only TraceId
--   has a bloom filter. A span is judged only once it ended (Timestamp + Duration) at least
--   settle_s ago, so late hop spans can arrive. A linking span lives in another trace, so the
--   link scan cannot use the TraceId index; it keeps only spans whose Links.TraceId names a
--   candidate's trace.
-- SHADOW: a missing descendant can also mean the hop exports to another backend, was sampled out,
--   or arrived after settle_s. Promotion needs the evaluator predicate and a signal that the hop
--   reports to this store (for example the same server.address joining at least once).
-- Limits: a hop that runs in-process, or under the caller's own service.name (a stdio server that
--   inherits OTEL_SERVICE_NAME), is reported as not joined; switch service.name to
--   service.instance.id everywhere (candidates, walk and the link subquery) if your
--   deployment sets it per process. A caller with no service.name reads as joined by any
--   descendant that has one.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, including the Links.* columns). service.name is in ResourceAttributes.
-- Types: SpanAttributes is Map(String, String); a missing mcp.method.name or server.address comes
--   back empty. Duration is in nanoseconds. Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read candidate, descendant and linking spans (default 86400, 24 h).
--   max_depth   how many levels to walk down (default 32).
--   settle_s    seconds after a candidate ends before it is judged (default 300).

WITH RECURSIVE
  86400 AS lookback_s,
  32    AS max_depth,
  300   AS settle_s,
  candidates AS (
    SELECT TraceId, SpanId, SpanName,
           ResourceAttributes['service.name']                AS svc,
           SpanAttributes['trustabl.trace_context.hop']     AS hop,
           SpanAttributes['trustabl.trace_context.carrier'] AS carrier,
           SpanAttributes['mcp.method.name']                AS mcp_method,
           SpanAttributes['server.address']                 AS server_address
    FROM otel.otel_traces
    WHERE SpanAttributes['trustabl.trace_context.carrier'] IN ('mcp_meta', 'http_header', 'vendor_header')
      AND Timestamp >= now() - toIntervalSecond(lookback_s)
      AND addNanoseconds(Timestamp, Duration) <= now() - toIntervalSecond(settle_s)
  ),
  walk AS (
    -- depth 0 is the candidate; each step adds its children in the same trace.
    SELECT TraceId, SpanId AS origin, svc, SpanId AS cur, toUInt32(0) AS depth, '' AS below_svc
    FROM candidates
    UNION ALL
    SELECT w.TraceId, w.origin, w.svc, c.SpanId, w.depth + 1, c.ResourceAttributes['service.name']
    FROM walk AS w
    INNER JOIN otel.otel_traces AS c
      ON c.TraceId = w.TraceId AND c.ParentSpanId = w.cur
    WHERE w.depth < max_depth
      AND c.TraceId IN (SELECT TraceId FROM candidates)
      AND c.Timestamp >= now() - toIntervalSecond(lookback_s)
  ),
  joined_below AS (
    SELECT DISTINCT TraceId, origin AS SpanId FROM walk
    WHERE depth >= 1 AND below_svc != '' AND below_svc != svc
  ),
  linked AS (
    SELECT DISTINCT c.TraceId AS TraceId, c.SpanId AS SpanId
    FROM candidates AS c
    INNER JOIN (
      SELECT link_trace, link_span, ResourceAttributes['service.name'] AS link_svc
      FROM otel.otel_traces
      ARRAY JOIN `Links.TraceId` AS link_trace, `Links.SpanId` AS link_span
      WHERE hasAny(`Links.TraceId`, (SELECT groupArray(TraceId) FROM candidates))
        AND Timestamp >= now() - toIntervalSecond(lookback_s)
    ) AS l ON l.link_trace = c.TraceId AND l.link_span = c.SpanId
    WHERE l.link_svc != '' AND l.link_svc != c.svc
  )
SELECT
  c.TraceId        AS TraceId,
  c.SpanId         AS SpanId,
  c.SpanName       AS SpanName,
  c.hop            AS hop,
  c.carrier        AS carrier,
  c.mcp_method     AS mcp_method,
  c.server_address AS server_address,
  'trustabl.trace_context_hop_not_joined' AS rule_id,
  'low'                                    AS severity
FROM candidates AS c
WHERE (c.TraceId, c.SpanId) NOT IN (SELECT TraceId, SpanId FROM joined_below)
  AND (c.TraceId, c.SpanId) NOT IN (SELECT TraceId, SpanId FROM linked)
ORDER BY c.TraceId;
