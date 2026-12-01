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

## Stop Everywhere queries

Five more queries, one SQL file each, for the Stop Everywhere rules. Rule files are in
[`../../rules/`](../../rules/) (`stop_*.yaml`).

| Rule | Query | Shadow |
|---|---|---|
| `stop_incomplete` | [`stop_incomplete.sql`](stop_incomplete.sql) | no |
| `stop_residual_activity` | [`stop_residual_activity.sql`](stop_residual_activity.sql) | no |
| `stop_hook_already_disabled` | [`stop_hook_already_disabled.sql`](stop_hook_already_disabled.sql) | yes |
| `stop_slow` | [`stop_slow.sql`](stop_slow.sql) | yes |
| `stop_goal_blocked_correlation` | [`stop_goal_blocked_correlation.sql`](stop_goal_blocked_correlation.sql) | yes |

Reading rules shared by all five:

- Rows returned = rule fired; zero rows = clean. Same table (`otel.otel_traces`) and types as
  above: booleans are the string `'true'`, numbers are text (`toFloat64OrZero`).
- The data is one span per stop command and one per PEP result. The stopped agent is
  `SpanAttributes['gen_ai.agent.id']`. A pending PEP that later acks is a **new** span, so the
  queries take the **latest** status per (command, PEP, agent) with `argMax(..., Timestamp)`.
- Thresholds are in the `WITH` line at the top of each file, with the rule's default
  (`pending_max_age_s` 300, `window_s` 600, `grace_s` 5, `pep_max_s` 10, `overall_max_s` 30, `correlate_window_s`
  3600, `lookback_s` 86400). Edit that line; nothing else needs to change.
- `lookback_s` bounds how far back a query reads. A PEP that stayed pending longer than that is
  not seen, so keep it well above `pending_max_age_s`.

`stop_residual_activity` does not need a flag from the stopped agent: a stop is confirmed for an
agent when every PEP's latest status is `acked`, and any later `invoke_agent`, `chat`,
`execute_tool` or `text_completion` span of that `gen_ai.agent.id` (more than `grace_s` after) is
residual, but only if it starts within `window_s` (default 10 min) of confirmation. Spans that
carry a stop command id are the stop's own machinery and are ignored. The rule stays silent after
`trustabl.stop.resumed`; if the Console does not emit it, activity after a legitimate resume still
fires, but only inside that window.

`stop_incomplete` also fires on an already-disabled hook (failed or pending), so it still pages
while `stop_hook_already_disabled` (which needs the proposed `pep_reason`) is shadow.

`stop_goal_blocked_correlation` reads `trustabl.goal_blocked`, which nothing emits yet; it fires on
nothing in a real deployment today.

### Testing

```bash
pip install chdb
python3 translations/openlit/tests/run_stop_queries.py
```

Creates `otel.otel_traces` with OpenLIT's definition, inserts synthetic spans for every rule, and
checks that each query returns exactly the commands that must fire: fire cases, silent cases and
boundary cases (a duration exactly at the threshold, activity inside the grace period, a PEP that
acked after pending, activity after a resume). Exit 0 when all five behave.

