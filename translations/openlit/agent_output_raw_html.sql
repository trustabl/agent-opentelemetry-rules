-- trustabl.agent_output_raw_html -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/agent_output_raw_html.yaml
-- Reads the trustabl.render span event and its attributes trustabl.render.mode,
--   trustabl.render.surface, trustabl.render.origin and trustabl.render.renderer_privilege
--   (agent-reliability-otel-labels, profile 1.4.0; written by mark_render, one event per display).
-- Fires once per trustabl.render event whose trustabl.render.mode = 'raw_html': model, agent or
--   tool output was inserted into a page as raw HTML. Every origin is untrusted, so origin is not
--   filtered. Reports surface, origin and renderer privilege (empty when not written).
-- Limits: only hosts that call mark_render are seen; a display with no recording span leaves no
--   event. The evaluator reports one finding per span (first matching event); this query reports
--   one row per event.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`). Span events are the parallel arrays Events.Name / Events.Attributes.
-- Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 86400, 24 h).

WITH 86400 AS lookback_s
SELECT
  TraceId,
  SpanId,
  SpanName,
  `Events.Attributes`[i]['trustabl.render.surface']            AS surface,
  `Events.Attributes`[i]['trustabl.render.origin']             AS origin,
  `Events.Attributes`[i]['trustabl.render.renderer_privilege'] AS renderer_privilege,
  'trustabl.agent_output_raw_html' AS rule_id,
  'high'                           AS severity
FROM otel.otel_traces
ARRAY JOIN arrayEnumerate(`Events.Name`) AS i
WHERE `Events.Name`[i] = 'trustabl.render'
  AND `Events.Attributes`[i]['trustabl.render.mode'] = 'raw_html'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY Timestamp DESC;
