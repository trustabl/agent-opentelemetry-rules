-- trustabl.cost_currency_inconsistent -> OpenLIT / ClickHouse
--
-- Rule source: ../../rules/cost_currency_inconsistent.yaml
-- Source: openlit/openlit PR #1671 (merge commit 4d641e85128f1bd66ea661303a15da8a83a77926), which
--   adds gen_ai.usage.cost.currency next to gen_ai.usage.cost.
-- Names. gen_ai.usage.cost and gen_ai.usage.cost.currency are OpenLIT attributes, NOT OpenTelemetry
--   semantic conventions. trustabl.budget.meter is a labels-spec key (written by the labels SDK).
-- A run is a trace. Only traces that bind a money budget are read: some span carries
--   trustabl.budget.meter = 'money'. One row per trace and kind:
--   missing_currency  spans_without_currency counts the spans with gen_ai.usage.cost and no currency
--   mixed_currency    currencies lists the distinct currencies (trimmed, upper-cased)
--   Both can hold for one trace, which gives two rows. An empty string counts as absent.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95 (table `otel_traces`).
--   Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s   how far back to read spans (default 3600, 1 h). A trace split by the window can
--                look consistent.
-- ClickHouse 24.4 features used (all old): WITH alias, a subquery, countIf, groupUniqArrayIf,
--   anyIf, arrayConcat, if() over array literals, ARRAY JOIN, trim(BOTH ...), upper, toIntervalSecond.

WITH
  3600 AS lookback_s
SELECT
  TraceId,
  kind,
  spans_without_currency,
  currencies,
  run_id,
  agent_ids,
  'trustabl.cost_currency_inconsistent' AS rule_id,
  'low'                                 AS severity
FROM (
  SELECT
    TraceId,
    countIf(SpanAttributes['trustabl.budget.meter'] = 'money') AS money_spans,
    countIf(SpanAttributes['gen_ai.usage.cost'] != '' AND currency = '') AS spans_without_currency,
    arraySort(groupUniqArrayIf(currency, currency != '')) AS currencies,
    anyIf(SpanAttributes['trustabl.run_id'], SpanAttributes['trustabl.run_id'] != '') AS run_id,
    arraySort(groupUniqArrayIf(SpanAttributes['gen_ai.agent.id'], SpanAttributes['gen_ai.agent.id'] != '')) AS agent_ids,
    arrayConcat(
      if(spans_without_currency > 0, ['missing_currency'], CAST([], 'Array(String)')),
      if(length(currencies) > 1,     ['mixed_currency'],   CAST([], 'Array(String)'))
    ) AS kinds
  FROM (
    SELECT
      TraceId, SpanAttributes,
      upper(trim(BOTH ' ' FROM SpanAttributes['gen_ai.usage.cost.currency'])) AS currency
    FROM otel.otel_traces
    WHERE Timestamp >= now() - toIntervalSecond(lookback_s)
  )
  GROUP BY TraceId
  HAVING money_spans > 0 AND length(kinds) > 0
)
ARRAY JOIN kinds AS kind
ORDER BY TraceId, kind;
