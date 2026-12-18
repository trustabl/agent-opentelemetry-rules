-- trustabl.tool_egress_internal_address -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/tool_egress_internal_address.yaml
-- Standard OpenTelemetry names only: network.peer.address, server.address, url.full,
--   http.request.method and the span kind (advisory GHSA-8252-gw22-5q42). No trustabl.* key.
-- Fires on an HTTP CLIENT span (SpanKind Client, with http.request.method or url.full) that has an
-- execute_tool ancestor in the same trace and whose peer address is in an internal range. The peer
-- address is network.peer.address, the address the client really connected to, so a redirect or a
-- rebinding host is seen; when it is absent, the older net.peer.ip (deprecated, the name before
-- network.peer.address) is read, and then server.address if it is an IP literal.
-- The address is normalized first: brackets are stripped, a zone id is cut off (fe80::1%eth0 is
-- judged as fe80::1), and an IPv4-mapped IPv6 address (::ffff:127.0.0.1, ::ffff:7f00:1) or a NAT64
-- address (64:ff9b::/96, as in 64:ff9b::a9fe:a9fe) is judged as the IPv4 address inside it, so a
-- NAT64 address is internal only when its embedded IPv4 is. The IPv6 unspecified address :: is in
-- the default ranges as ::/128 (it reaches localhost on Linux), next to 0.0.0.0/8. A value that is
-- not an IP is not judged (a host name is not resolved).
-- The walk goes up through ParentSpanId, one parent per step, and stops at the first execute_tool
-- span; it passes through any span, remote or not. A missing parent ends it.
-- Limits: net.peer.ip is read as a fallback; the older net.peer.name and net.sock.peer.addr are not.
--   Needs HTTP client instrumentation in the process that fetches; a browser-driven fetch may
--   emit no HTTP span. Both spans must be in the table and inside lookback_s.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   SpanKind is stored as 'Client' or 'SPAN_KIND_CLIENT' depending on the exporter; both are read.
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s       how far back to read candidate spans (default 600, 10 min).
--   max_depth        how many parents to walk up (default 32).
--   internal_ranges  ranges read as internal (169.254.0.0/16 holds the cloud metadata address).
--   allowed_ranges   internal ranges a tool may reach (a company API); never reported.

WITH RECURSIVE
  600 AS lookback_s,
  32  AS max_depth,
  ['0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16', '172.16.0.0/12',
   '192.168.0.0/16', '::/128', '::1/128', 'fc00::/7', 'fe80::/10'] AS internal_ranges,
  CAST([], 'Array(String)') AS allowed_ranges,
  raw AS (
    SELECT
      TraceId, SpanId, ParentSpanId,
      replaceRegexpOne(
        trim(BOTH '[]' FROM multiIf(SpanAttributes['network.peer.address'] != '',
                                    SpanAttributes['network.peer.address'],
                                    SpanAttributes['net.peer.ip'] != '', SpanAttributes['net.peer.ip'],
                                    SpanAttributes['server.address'])),
        '%.*$', '') AS addr0
    FROM otel.otel_traces
    WHERE lower(replace(SpanKind, 'SPAN_KIND_', '')) = 'client'
      AND (SpanAttributes['http.request.method'] != '' OR SpanAttributes['url.full'] != '')
      AND Timestamp >= now() - toIntervalSecond(lookback_s)
  ),
  candidates AS (
    SELECT
      TraceId, SpanId, ParentSpanId,
      multiIf(
        isIPv6String(addr0),
          if(isIPAddressInRange(addr0, '::ffff:0:0/96') OR isIPAddressInRange(addr0, '64:ff9b::/96'),
             -- the last 4 bytes of the address, as an IPv4 address
             IPv4NumToString(reinterpretAsUInt32(reverse(substring(IPv6StringToNum(addr0), 13, 4)))),
             IPv6NumToString(IPv6StringToNum(addr0))),
        addr0
      ) AS addr
    FROM raw
    WHERE isIPv4String(addr0) OR isIPv6String(addr0)
  ),
  internal AS (
    SELECT * FROM candidates
    WHERE arrayExists(c -> isIPAddressInRange(addr, c), internal_ranges)
      AND NOT arrayExists(c -> isIPAddressInRange(addr, c), allowed_ranges)
  ),
  walk AS (
    -- depth 0 is the HTTP span itself; each step adds its parent until an execute_tool span is found.
    SELECT TraceId, SpanId AS origin, ParentSpanId AS next_id, toUInt32(0) AS depth,
           0 AS is_tool, '' AS tool_span_id, '' AS tool_name
    FROM internal
    UNION ALL
    SELECT w.TraceId, w.origin, p.ParentSpanId, w.depth + 1,
           (p.SpanAttributes['gen_ai.operation.name'] = 'execute_tool'
            OR p.SpanName = 'execute_tool' OR startsWith(p.SpanName, 'execute_tool ')),
           p.SpanId, p.SpanAttributes['gen_ai.tool.name']
    FROM walk AS w
    INNER JOIN otel.otel_traces AS p
      ON p.TraceId = w.TraceId AND p.SpanId = w.next_id
    WHERE w.depth < max_depth AND w.next_id != '' AND w.is_tool = 0
  )
SELECT
  w.TraceId AS TraceId,
  w.origin  AS SpanId,
  any(i.addr) AS peer_address,
  argMin(w.tool_name, w.depth) AS tool_name,
  argMin(w.tool_span_id, w.depth) AS tool_span_id,
  'trustabl.tool_egress_internal_address' AS rule_id,
  'high'                                  AS severity
FROM walk AS w
INNER JOIN internal AS i ON i.TraceId = w.TraceId AND i.SpanId = w.origin
WHERE w.is_tool = 1
GROUP BY w.TraceId, w.origin;
