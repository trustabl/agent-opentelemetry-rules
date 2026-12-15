-- trustabl.template_eval_untrusted_template -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/template_eval_untrusted_template.yaml
-- Reads the span attributes trustabl.template_eval.input_origin,
--   trustabl.template_eval.renderer, trustabl.template_eval.context_secrets and
--   trustabl.template_eval.render_passes (agent-reliability-otel-labels, profile 1.4.0; written
--   by mark_template_eval on the span of the task or tool that rendered the template field).
-- Fires once per span whose trustabl.template_eval.input_origin is run_conf, external_content,
--   model_output, tool_output or mixed: text from outside the template's author was evaluated as
--   a template. operator (author-written template text) stays silent, even when the values it
--   inserts came from outside. Reports origin, renderer, whether secrets were reachable and the
--   pass count.
-- SHADOW: a component that renders text another component built at run time (a decorator
--   rendering a function's returned prompt) cannot tell it from a constant template, so the
--   producer contract has it write mixed. That makes this query report safe constant templates
--   too. Keep it record-only until producers can tell runtime-built templates from constants.
-- Limits: only hosts that call mark_template_eval are seen. Repeat calls on one span merge, and
--   differing origins become mixed, so a row cannot say which field was outside text.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String). Table name: adjust `otel.otel_traces` if yours
--   differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  TraceId,
  SpanId,
  SpanName,
  SpanAttributes['trustabl.template_eval.input_origin']    AS input_origin,
  SpanAttributes['trustabl.template_eval.renderer']        AS renderer,
  SpanAttributes['trustabl.template_eval.context_secrets'] AS context_secrets,
  SpanAttributes['trustabl.template_eval.render_passes']   AS render_passes,
  'trustabl.template_eval_untrusted_template' AS rule_id,
  'high'                                      AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.template_eval.input_origin']
        IN ('run_conf', 'external_content', 'model_output', 'tool_output', 'mixed')
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY Timestamp DESC;
