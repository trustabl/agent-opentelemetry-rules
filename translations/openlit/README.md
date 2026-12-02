# `trustabl.tool_loop` → OpenLIT / ClickHouse

A detection query for the `tool_loop` rule ([`../../rules/tool_loop.yaml`](../../rules/tool_loop.yaml))
targeting OpenLIT's ClickHouse backend. OpenLIT stores OTel span data via the
standard [OpenTelemetry ClickHouse Exporter](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/exporter/clickhouseexporter),
so the translation is a SQL query against `otel.otel_traces`.

## The mapping

| Rule IR field (`tool_loop.yaml`) | This query |
|---|---|
| `when.span: execute_tool` | `WHERE SpanName = 'execute_tool'` |
| `when.condition.side_effect_not: pure` | `AND SpanAttributes['trustabl.tool.side_effect'] != 'pure'` |
| `when.window: last_5_tool_calls_in_run` | `row_number() OVER (PARTITION BY run_id ORDER BY step_index DESC)` sliced to `rn <= 5` — an **exact** call-count window, not a time-window approximation |
| `when.condition.count_same: trustabl.tool.input_fp` | `GROUP BY run_id, input_fp` + `count(*)` |
| `when.condition.gte: 3` | `WHERE call_count >= 3` |
| `evidence` fields | `tool_name`, `attempt`, `input_fp`, `step_index` all selected |

**Window fidelity:** the ClickHouse `row_number()` window is a closer translation
of `last_5_tool_calls_in_run` than the Grafana or Datadog packs, which both
approximate it as a 5-minute time window. The ClickHouse query slices by call
count within the run — provided `trustabl.step_index` is monotonic and present
on every `execute_tool` span.

## How to use

Run [`query.sql`](query.sql) against the ClickHouse instance your OpenLIT
deployment writes to. Rows returned = rule fired; zero rows = clean.

```bash
clickhouse-client --query "$(cat query.sql)"
```

Adjust the `FROM` clause if your deployment uses a different database or table
name (common alternatives: `default.otel_traces`, `openlit.traces`). The
`INTERVAL 10 MINUTE` lookback window is a tunable — narrow it for a live
alert, widen it for a batch audit.

## Alerting

OpenLIT's built-in alert UI targets standard `gen_ai.*` cost/token metrics.
Custom span-attribute conditions like `trustabl.*` are not yet expressible
through the alert builder. The options:

1. **Schedule this query** as a ClickHouse scheduled task or a cron job that
   pages on non-empty results.
2. **Wire it into Grafana** (which can query ClickHouse directly via the
   ClickHouse data source plugin) and use the Grafana alert rule from
   [`../grafana/`](../grafana/) as the alerting layer.
3. **Use OpenLIT's API** if a future release adds custom-condition alert
   creation — the query above is the predicate to encode.

## Known gaps

- Table/database name varies by deployment — adjust the `FROM` clause.
- The `INTERVAL 10 MINUTE` lookback is a tunable, not part of the rule
  definition. Choose a value that fits your agent's expected run duration.
- `evidence` fields (`trustabl.tool.attempt`, `trustabl.step_index`) are
  selected but not joined back to the original span rows — a real integration
  would enrich the output with the full span context before surfacing it.

## Status

Hand-authored, not generated. Verified SQL syntax; not run against a live
OpenLIT instance. Confidence is **medium**: the ClickHouse OTel schema is
standardized and the query is straightforward SQL — higher confidence than
the Phoenix or LangSmith packs, lower than Grafana/Datadog because we haven't
confirmed against a real OpenLIT deployment.

## Batch D queries (Identity, Admitter, Collaboration, Intent Extractors)

Nine more queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/).

| Rule | Query | Shadow |
|---|---|---|
| `identity_child_wider_than_parent` | [`identity_child_wider_than_parent.sql`](identity_child_wider_than_parent.sql) | no |
| `identity_mismatch_or_stale_in_production` | [`identity_mismatch_or_stale_in_production.sql`](identity_mismatch_or_stale_in_production.sql) | yes |
| `composition_emergent_enablement_refused` | [`composition_emergent_enablement_refused.sql`](composition_emergent_enablement_refused.sql) | no |
| `composition_ceiling_probe` | [`composition_ceiling_probe.sql`](composition_ceiling_probe.sql) | no |
| `composition_dspm_residual_deny` | [`composition_dspm_residual_deny.sql`](composition_dspm_residual_deny.sql) | no |
| `collab_data_class_violation` | [`collab_data_class_violation.sql`](collab_data_class_violation.sql) | yes |
| `collab_subagent_exceeds_parent` | [`collab_subagent_exceeds_parent.sql`](collab_subagent_exceeds_parent.sql) | yes |
| `intent_observed_only_allow` | [`intent_observed_only_allow.sql`](intent_observed_only_allow.sql) | yes |
| `intent_missing_task_profile` | [`intent_missing_task_profile.sql`](intent_missing_task_profile.sql) | yes |

- Rows returned = rule fired; zero rows = clean. Same table (`otel.otel_traces`) and types as above.
- Thresholds and stand-ins are in the `WITH` line (`lookback_s` 86400, `reason_prefix`
  `joint_capability_`). `composition_dspm_residual_deny` ties the DSPM span to the allowing
  span by trace id (an assumption).
- Shadow queries read something the collection does not provide. `identity_mismatch_or_stale_in_production`
  reads `trustabl.company_policy.stage` (batch B, not on main). `collab_data_class_violation`
  (`denied_data_classes`, default empty), `collab_subagent_exceeds_parent` (`exceeds_parent_signal`,
  default 0) and `intent_missing_task_profile` (`general_purpose_agents`, default empty) take a
  stand-in the deployer fills in and return nothing by default. `intent_observed_only_allow` reads
  `trustabl.decision`, which nothing emits.

### Testing

```bash
pip install chdb
python3 translations/openlit/tests/run_feature_d_queries.py
```

Checks each query returns exactly the ids that must fire (fire, silent and boundary cases, an id
outside the lookback), then edits the `WITH` line of four queries and checks the result follows, and
runs the decision-dependent query with and without a decision label. Exit 0 when everything behaves.
