-- trustabl.collab_data_class_violation -> OpenLIT / ClickHouse   (SHADOW)
--
-- Rule source: ../../rules/collab_data_class_violation.yaml
-- The collection's trigger needs "data_class denied by contract". No label carries the contract's
-- denied classes, so the denied list is a STAND-IN parameter (denied_data_classes). It ships
-- empty, so the query returns nothing until it is filled in. Fires per (collab contract, class)
-- for WorkPacket messages whose trustabl.data_class is in the list.
-- Schema: OpenLIT ClickHouse init script, assets/clickhouse-init.sh at
--   github.com/openlit/openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95
--   (table `otel_traces`, the OpenTelemetry ClickHouse exporter layout).
-- Types: SpanAttributes is Map(String, String): booleans arrive as 'true', numbers as text
--   (cast with toFloat64OrZero / toInt64OrZero). Table name: adjust `otel.otel_traces` if yours differs.
-- Parameters: the WITH line is the only thing to edit.
--   lookback_s           how far back to read (default 86400, 24 h).
--   denied_data_classes  classes the contract denies (default: none; stand-in).

WITH
  86400                    AS lookback_s,
  CAST([], 'Array(String)') AS denied_data_classes
SELECT
  SpanAttributes['trustabl.collab.contract_id'] AS contract_id,
  SpanAttributes['trustabl.data_class']         AS data_class,
  count()                                       AS packets,
  'trustabl.collab_data_class_violation'        AS rule_id,
  'high'                                        AS severity
FROM otel.otel_traces
WHERE SpanAttributes['trustabl.message_type'] = 'WorkPacket'
  AND has(denied_data_classes, SpanAttributes['trustabl.data_class'])
  AND Timestamp >= now() - toIntervalSecond(lookback_s)
GROUP BY contract_id, data_class
ORDER BY contract_id, data_class;
