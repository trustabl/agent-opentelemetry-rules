-- trustabl.trace_context_not_sent -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/trace_context_not_sent.yaml
-- Reads the span attributes trustabl.trace_context.carrier and trustabl.trace_context.hop
--   (agent-reliability-otel-labels, profile 1.4.0; written by mark_trace_context on the caller's
--   client span for a call to an MCP server, integration platform or gateway), and the standard
--   mcp.method.name, gen_ai.tool.name and server.address.
-- Fires once per span whose trustabl.trace_context.carrier is none: the caller's request to the
--   hop carried no trace context (traceloop/openllmetry #4809), so the hop cannot join the trace.
--   Reports the hop, the MCP method, the tool and the host, the rule's evidence.
-- SHADOW: MCP SEP-414's security note says trace context in _meta may include correlation IDs and
--   implementations should follow the data-handling guidance of their environment. Our reading:
--   a caller may withhold context from an untrusted hop on purpose, so none has a benign reading.
--   Promote once shadow data shows a deliberate none is rare. Non-W3C propagation headers (b3,
--   uber-trace-id, x-datadog-*, X-Amzn-Trace-Id) are http_header, so they never fire this.
-- Limits: only callers that call mark_trace_context are seen. A request that carries only baggage
--   or tracestate is none.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String); a missing hop, mcp.method.name, gen_ai.tool.name
--   or server.address comes back empty. Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  TraceId,
  SpanId,
  SpanName,
  SpanAttributes['trustabl.trace_context.hop'] AS hop,
  SpanAttributes['mcp.method.name']           AS mcp_method,
  SpanAttributes['gen_ai.tool.name']          AS tool_name,
  SpanAttributes['server.address']            AS server_address,
  'trustabl.trace_context_not_sent' AS rule_id,
  'low'                             AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.trace_context.carrier'] = 'none'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY Timestamp DESC;
