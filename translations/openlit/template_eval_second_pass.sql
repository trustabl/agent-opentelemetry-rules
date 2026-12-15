-- trustabl.template_eval_second_pass -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/template_eval_second_pass.yaml
-- Reads the span attributes trustabl.template_eval.render_passes,
--   trustabl.template_eval.input_origin, trustabl.template_eval.renderer and
--   trustabl.template_eval.context_secrets (agent-reliability-otel-labels, profile 1.4.0; written
--   by mark_template_eval on the span of the task or tool that rendered the template field).
-- Fires once per span whose trustabl.template_eval.render_passes is 2 or more: values already
--   filled in by one template pass were evaluated again as a template. Reports where the
--   template text came from, which component ran the engine, whether secrets were reachable and
--   the pass count.
-- Limits: only hosts that call mark_template_eval are seen. render_passes must be the field's
--   total passes (a component re-rendering a rendered field writes the earlier count + 1); a
--   producer that writes 1 per component hides the second pass.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String), so render_passes is read as the evaluator reads a
--   number: surrounding whitespace trimmed, then parsed as a float (2, 2.0, 02 and 2e0 all fire).
--   A missing, empty, non-numeric, infinite or NaN value stays silent. Table name: adjust
--   `otel.otel_traces` if yours differs.
-- Parameters: lookback_s in the WITH clause is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s,
     toFloat64OrZero(trim(BOTH ' \t\n\v\f\r'
       FROM SpanAttributes['trustabl.template_eval.render_passes'])) AS passes_n
SELECT
  TraceId,
  SpanId,
  SpanName,
  SpanAttributes['trustabl.template_eval.input_origin']    AS input_origin,
  SpanAttributes['trustabl.template_eval.renderer']        AS renderer,
  SpanAttributes['trustabl.template_eval.context_secrets'] AS context_secrets,
  SpanAttributes['trustabl.template_eval.render_passes']   AS render_passes,
  'trustabl.template_eval_second_pass' AS rule_id,
  'high'                               AS severity
FROM otel.otel_traces
WHERE isFinite(passes_n) AND passes_n >= 2
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY Timestamp DESC;
