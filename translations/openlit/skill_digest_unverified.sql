-- trustabl.skill_digest_unverified -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/skill_digest_unverified.yaml
-- SHADOW: nothing emits acs.skill.load yet (no ACS reference implementation, Trustabl component or
--   OpenLIT instrumentation writes acs.* names); the query is ready for a host or bridge that does.
-- Names: ACS-Trace (OWASP Agent Control Standard) acs.skill.* names on the acs.skill.load span:
--   acs.skill.digest_verified, and for the evidence acs.skill.id, acs.skill.digest.algorithm,
--   acs.skill.digest.value, acs.skill.load_trigger, acs.skill.load_path, acs.skill.registration_ref,
--   acs.session.id. No trustabl.* label.
-- Fires per acs.skill.load span whose acs.skill.digest_verified is false, compared after lower()
-- and trim(). A span without the attribute is silent (it is optional in ACS-Trace).
-- Each evaluation re-reads the window: dedupe by trace_id and span_id.
-- Types: SpanAttributes is Map(String, String); the exporter writes a boolean as 'false' or 'true'.
--   acs.skill.load_path is a string array and arrives as JSON text.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s  how far back to read (default 600, 10 min).

WITH
  600 AS lookback_s
SELECT
  TraceId                                       AS trace_id,
  SpanId                                        AS span_id,
  Timestamp                                     AS loaded_at,
  SpanAttributes['acs.skill.id']                AS skill_id,
  SpanAttributes['acs.skill.digest.algorithm']  AS digest_algorithm,
  SpanAttributes['acs.skill.digest.value']      AS digest_value,
  SpanAttributes['acs.skill.load_trigger']      AS load_trigger,
  SpanAttributes['acs.skill.load_path']         AS load_path,
  SpanAttributes['acs.skill.registration_ref']  AS registration_ref,
  SpanAttributes['acs.session.id']              AS session_id,
  'trustabl.skill_digest_unverified'            AS rule_id,
  'high'                                        AS severity
FROM otel.otel_traces
WHERE SpanName = 'acs.skill.load'
  AND lower(trim(SpanAttributes['acs.skill.digest_verified'])) = 'false'
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
ORDER BY trace_id, loaded_at;
