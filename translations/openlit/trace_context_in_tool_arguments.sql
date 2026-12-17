-- trustabl.trace_context_in_tool_arguments -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/trace_context_in_tool_arguments.yaml
-- Reads the span attributes trustabl.trace_context.carrier and trustabl.trace_context.hop
--   (agent-reliability-otel-labels, profile 1.4.0; written by mark_trace_context on the caller's
--   client span for a call to an MCP server, integration platform or gateway), and the standard
--   mcp.method.name, gen_ai.tool.name and server.address.
-- Fires once per span whose trustabl.trace_context.carrier is tool_arguments: the caller put the
--   trace context inside the tool call's arguments (strands-agents/harness-sdk #6598), so the tool
--   received an argument it never declared. A strict-schema server rejects the call; a lenient one
--   passes the context to the tool. The fix is to carry it in params._meta (MCP) or in a header.
--   Reports the hop, the MCP method, the tool and the host, the rule's evidence.
-- Limits: only callers that call mark_trace_context are seen. A tool that deliberately declares a
--   traceparent argument would be reported too; that is rare.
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
  'trustabl.trace_context_in_tool_arguments' AS rule_id,
  'medium'                                   AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.trace_context.carrier'] = 'tool_arguments'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY Timestamp DESC;
