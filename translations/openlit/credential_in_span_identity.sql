-- trustabl.credential_in_span_identity -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/credential_in_span_identity.yaml
-- Standard OpenTelemetry names only: the span name, url.full and server.address (advisory
--   GHSA-xv4x-g8mx-ch56). No trustabl.* key.
-- One row per span and field that carries a credential, with the kind of test that matched:
--   userinfo     URL userinfo (user:pass@ or token@) before the host
--   query_key    a query parameter whose name says it is a credential (token=, api_key=, sig=, ...)
--   path_token   the final path segment looks like a token: path_token_min_len or more characters of
--                [A-Za-z0-9_-], at least one letter and one digit, not a UUID (a heuristic)
-- server.address is tested for userinfo only (user:pass@host, no scheme). The row names the field and the kind and never copies
-- the value: a hit must not put the credential into the alert.
-- Spans are matched as they come, with no run or trace logic.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s           how far back to read (default 600, 10 min).
--   path_token_min_len   shortest final path segment read as a token (default 32).
-- RE2 has no lookahead, so the letter-and-digit test is two matches.

WITH
  600 AS lookback_s,
  32  AS path_token_min_len,
  '[A-Za-z][A-Za-z0-9+.-]*://[^/?#@[:space:]]+@' AS userinfo_re,
  '[?&](?i:api[_-]?key|access[_-]?token|auth[_-]?token|token|secret|password|passwd|sig|signature|key)=' AS query_key_re,
checked AS (
  SELECT
    TraceId, SpanId, SpanAttributes,
    arrayJoin([
      ('url.full',       SpanAttributes['url.full'],       1),
      ('server.address', SpanAttributes['server.address'], 0),
      ('span.name',      SpanName,                         1)
    ]) AS f
  FROM otel.otel_traces
  WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
),
kinds AS (
  SELECT
    TraceId, SpanId,
    f.1 AS field,
    f.2 AS v,
    f.3 AS full_tests,
    extract(f.2, '/([A-Za-z0-9_-]+)(?:[?#][^/]*)?$') AS seg,
    multiIf(
      if(f.3 = 1, match(f.2, userinfo_re), match(f.2, '^[^/?#@[:space:]]+@')), 'userinfo',
      f.3 = 1 AND match(f.2, query_key_re), 'query_key',
      f.3 = 1 AND length(seg) >= path_token_min_len AND match(seg, '[A-Za-z]') AND match(seg, '[0-9]')
        AND NOT match(lower(seg), '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
        'path_token',
      ''
    ) AS kind
  FROM checked
  WHERE f.2 != ''
)
SELECT
  TraceId,
  SpanId,
  field,
  kind,
  'trustabl.credential_in_span_identity' AS rule_id,
  'medium'                               AS severity
FROM kinds
WHERE kind != ''
ORDER BY TraceId, SpanId, field;
