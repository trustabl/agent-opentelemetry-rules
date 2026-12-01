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

## Batch A queries (Graduated Containment, Sandbox Assurance, Contract-Drift, Fleet Watch)

Seven more queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/).

| Rule | Query | Shadow |
|---|---|---|
| `containment_hook_disabled` | [`containment_hook_disabled.sql`](containment_hook_disabled.sql) | no |
| `containment_goal_blocked` | [`containment_goal_blocked.sql`](containment_goal_blocked.sql) | no |
| `sandbox_tip_hash_mismatch` | [`sandbox_tip_hash_mismatch.sql`](sandbox_tip_hash_mismatch.sql) | no |
| `sandbox_prover_counterexample` | [`sandbox_prover_counterexample.sql`](sandbox_prover_counterexample.sql) | yes |
| `drift_detected` | [`drift_detected.sql`](drift_detected.sql) | no |
| `fleet_also_exposed` | [`fleet_also_exposed.sql`](fleet_also_exposed.sql) | yes |
| `fleet_blacklist_active` | [`fleet_blacklist_active.sql`](fleet_blacklist_active.sql) | no |

Reading rules shared by all seven:

- Rows returned = rule fired; zero rows = clean. Same table (`otel.otel_traces`) and types as
  above: booleans are the string `'true'`, numbers are text (`toInt64OrZero`).
- The agent is `SpanAttributes['gen_ai.agent.id']`; a span with no agent id is not attributed and
  never fires an agent rule.
- Thresholds are in the `WITH` line at the top of each file, with the rule's default
  (`lookback_s` 86400; `settle_s` 60 for the tip-hash rule). Edit that line.
- Where two labels have different emitters, the query reads the **latest** value of each per agent
  (`argMaxIf(..., Timestamp, value != '')`), so `containment_hook_disabled` and
  `sandbox_tip_hash_mismatch` work whether the labels are on one span or on two. A hook that was
  disabled and later re-enabled, or a level that moved back to `discover`, does not fire.
- `fleet_blacklist_active` and `fleet_also_exposed` read the latest value per incident.
- The two shadow queries are wider than their rules (no gate-mode label, no severity label); see
  the comment at the top of each file.

### Testing

```bash
pip install chdb
python3 translations/openlit/tests/run_feature_a_queries.py
```

Creates `otel.otel_traces` with OpenLIT's definition, inserts synthetic spans for every rule, and
checks that each query returns exactly the agents or incidents that must fire, plus the exact
rows: latest-value cases (re-enabled hook, level moved back, blacklist lifted and re-listed),
rollout in progress under `settle_s`, and spans outside the lookback. Exit 0 when all seven behave.
