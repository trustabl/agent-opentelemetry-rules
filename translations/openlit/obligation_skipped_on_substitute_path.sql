-- trustabl.obligation_skipped_on_substitute_path -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/obligation_skipped_on_substitute_path.yaml
-- Source: Research Randy RTP-132; arXiv 2611.33605, "The Detour Is the Danger: Workflow Security
--   Downgrades in LLM Agent Recovery".
-- Reads the span attributes trustabl.obligation.path, trustabl.obligation.status,
--   trustabl.obligation.protection, trustabl.obligation.id and trustabl.obligation.trigger
--   (agent-reliability-otel-labels, profile 1.4.0; written by mark_obligation), and the standard
--   gen_ai.tool.name.
-- Fires once per span whose trustabl.obligation.path is substitute (the effect was reached by
--   another route after a failure) and whose trustabl.obligation.status is pending or timed_out
--   (the protection was not met). planned and unknown paths, and fulfilled, stay silent. Reports
--   the protection, the obligation id, its trigger and the tool name, the rule's evidence.
-- No window: producers write path only on the effect span, with the status at that moment, so
--   each span is read on its own. A later span reporting the obligation fulfilled does not clear
--   the finding (the effect already ran without it); updating the status on the effect span itself
--   does, so producers write status once, at the effect.
-- Co-firing is expected: a substitute span with status pending and trustabl.obligation.blocking
--   true also fires obligation_blocking_open once the duty is older than that rule's minimum
--   age, and one with timed_out also fires
--   obligation_timed_out. They fire together for one event and point to different fixes: this
--   rule, enforce the protection at execution; obligation_blocking_open and obligation_timed_out,
--   the open or expired duty.
-- Limits: only producers that write path are seen, and only on the effect span.
--   gen_ai.tool.name is there only when the obligation is written on the tool span itself; on a
--   child of it, tool_name comes back empty. Values are compared exactly, as the evaluator does.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String); a missing protection, trigger or gen_ai.tool.name
--   comes back empty. Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  TraceId,
  SpanId,
  SpanName,
  SpanAttributes['trustabl.obligation.protection'] AS protection,
  SpanAttributes['trustabl.obligation.id']         AS obligation_id,
  SpanAttributes['trustabl.obligation.trigger']    AS trigger,
  SpanAttributes['gen_ai.tool.name']               AS tool_name,
  'trustabl.obligation_skipped_on_substitute_path' AS rule_id,
  'high'                                           AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.obligation.path'] = 'substitute'
  AND SpanAttributes['trustabl.obligation.status'] IN ('pending', 'timed_out')
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY Timestamp DESC;
