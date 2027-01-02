# Trustabl rules → OpenLIT / ClickHouse

Detection queries for eight of the twelve rules, one SQL file each:

| Rule | Query |
|---|---|
| `tool_loop` | [`query.sql`](query.sql) |
| `retry_storm` | [`query-retry_storm.sql`](query-retry_storm.sql) |
| `false_idempotent` | [`query-false_idempotent.sql`](query-false_idempotent.sql) |
| `policy_absent` | [`query-policy_absent.sql`](query-policy_absent.sql) |
| `handoff_unbound` | [`query-handoff_unbound.sql`](query-handoff_unbound.sql) |
| `instrumentation_degraded` | [`query-instrumentation_degraded.sql`](query-instrumentation_degraded.sql) |
| `dspm_unbound` | [`query-dspm_unbound.sql`](query-dspm_unbound.sql) |
| `policy_drift` | [`query-policy_drift.sql`](query-policy_drift.sql) |
| `denied_then_answered` (shadow) | [`denied_then_answered.sql`](denied_then_answered.sql) |

No query yet: `contract_drift`, `irreversible_unguarded`, `constraint_hit`. `contract_drift`
reads resource attributes the deployment sets. The other two read
`trustabl.constraint.decision` or `trustabl.constraint.kind`, which the labels SDK writes from
profile 1.2.0; their queries are still to be written (see
[`../../docs/rule-business-value.md`](../../docs/rule-business-value.md)).

The rest of this page describes the `tool_loop` query
([`../../rules/tool_loop.yaml`](../../rules/tool_loop.yaml)) and its mapping table. That table
is specific to `tool_loop`: the other seven queries have different shapes (event reads, a
group by binding id, a per-run distinct count) and each documents its own reading of the rule
in its SQL header. Table layout is taken from OpenLIT's
`assets/clickhouse-init.sh` at commit `463a1c1b3cd72a94fab4155efe0f28d90d87fe95`. Span events
(the `trustabl.policy.binding` events that `policy_absent`, `handoff_unbound`, `dspm_unbound` and `policy_drift` read) are
stored as the parallel arrays `Events.Name` / `Events.Attributes`.

The queries target OpenLIT's ClickHouse backend. OpenLIT stores OTel span data via the
standard [OpenTelemetry ClickHouse Exporter](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/exporter/clickhouseexporter),
so the translation is a SQL query against `otel.otel_traces`.

## The mapping

| Rule IR field (`tool_loop.yaml`) | This query |
|---|---|
| `when.span: execute_tool` | `WHERE SpanName = 'execute_tool'` |
| `when.condition.side_effect_not: pure` | `AND SpanAttributes['trustabl.tool.side_effect'] != 'pure'` |
| `when.window: any_5_consecutive_tool_calls_in_run` | `row_number() OVER (PARTITION BY run_id ORDER BY step_index)` positions; three same-fingerprint calls fit a window when `last - first <= 4` — an **exact** call-count window over the whole run, not a time-window approximation |
| `when.condition.count_same: trustabl.tool.input_fp` | `GROUP BY run_id, input_fp`, with the call positions collected per group |
| `when.condition.gte: 3` | three positions within 5 (`pos[i+2] - pos[i] <= 4`); `call_count` is the count in the latest such window |
| `evidence` fields | `tool_name`, `attempt`, `input_fp`, `step_index` all selected |

**Window fidelity:** the ClickHouse `row_number()` window is a closer translation
of `any_5_consecutive_tool_calls_in_run` than the Grafana or Datadog packs, which both
approximate it as a 5-minute time window. The ClickHouse query windows by call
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

## P1 rule queries

Five more queries, one per active P1 rule. There is none for the shadow rules,
since no data exists for them yet. Each is a standalone file; run it like
`query.sql`. A run is a trace (`TraceId`); the root `invoke_agent` span only
exports when it ends, so a returned row means the run finished.

| Query | Rule | Fires when |
|---|---|---|
| [`goal_abandonment.sql`](goal_abandonment.sql) | `goal_abandonment` | 4 or more `chat` spans after the last `execute_tool` and `exit_reason` is not `final_answer` |
| [`premature_termination.sql`](premature_termination.sql) | `premature_termination` | `final_answer`, at least one but not all of `trustabl.expected_tools` called |
| [`no_progress.sql`](no_progress.sql) | `no_progress` | 3 consecutive tool steps (by `step_index`) with the same `trustabl.progress_marker` |
| [`empty_retrieval_answered.sql`](empty_retrieval_answered.sql) | `empty_retrieval_answered` | `final_answer` and the run's last retrieval has `trustabl.retrieval.result_count` = 0 |
| [`tool_avoidance.sql`](tool_avoidance.sql) | `tool_avoidance` | `final_answer`, expected tools declared, none called |

Notes:

- `trustabl.expected_tools` is an array attribute; the ClickHouse exporter
  stores it as a JSON string in the `SpanAttributes` map, so the queries use
  `JSONExtract(..., 'Array(String)')`. Confirm that on your deployment.
- Spans are matched by `SpanName` or `gen_ai.operation.name`.
- `goal_abandonment` and the chat count assume chat spans share the run's trace.
  Parent-child comparison, set difference and cross-span ordering are not in
  the rule IR, so the rule files name them as gaps and the SQL implements them.
- Tests: `tests/run_queries.py` loads synthetic spans (a fire and a silent case
  per rule, plus edge cases) into an embedded ClickHouse ([chdb](https://pypi.org/project/chdb/))
  using the exporter's table layout, and checks which runs each query returns.
  This is not OpenLIT's own deployment or a Docker ClickHouse server.

## Research rules, 2026-12-07

Two more queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/). Both are
active and use no `trustabl.*` key.

| Rule | Query | Shadow |
|---|---|---|
| `guard_evaluation_error` | [`guard_evaluation_error.sql`](guard_evaluation_error.sql) | no |
| `nested_root_invocation` | [`nested_root_invocation.sql`](nested_root_invocation.sql) | no |

- `guard_evaluation_error` reads OpenLIT's `guard.evaluation` span event from `Events.Name` /
  `Events.Attributes` and returns one row per event with `guard.classification = guard_error`.
- `nested_root_invocation` walks `ParentSpanId` upward with a recursive CTE, only through spans with
  the candidate's `service.instance.id` (a resource attribute), and stops at a Server or Consumer
  span, so a remote parent is never an ancestor.
- Test: `tests/run_research_rules_2026_12_07_queries.py` uses OpenLIT's full `otel_traces`
  definition (with the `Events.*` columns) and covers fire, silent and edge cases, including the
  remote-parent cases.

## Status

Hand-authored, not generated. `tool_loop`, the seven other queries listed at the top, the five P1
queries, the seven batch A queries, the eight batch B queries, the five Stop Everywhere queries, the three batch C queries, the nine batch D queries, the three 2026-12-04 research-rule queries, the two 2026-12-07 research-rule queries, the OTEL-A query (`write_after_budget_stop`), the six OTEL-B queries (the revised `tool_loop` and `no_progress` included), the two OTEL-C queries, the two OTEL-D queries (`truncation_loop`, `empty_model_response`), the five OTEL-E queries, the two OTL-124 render queries, the two OTL-125 template evaluation queries, the two OTL-126 egress TLS queries, the OTL-122 obligation path query (`obligation_skipped_on_substitute_path`), the three OTL-121 trace-context queries and the OTL-123 agent handoff query (`agent_handoff_latent_unguarded`) were run against a ClickHouse
engine (chdb 4.5.1, embedded, not Docker) using OpenLIT's full `otel_traces` DDL and synthetic spans,
one fire case and one silent case per rule (plus boundary cases); each fired only on its fire cases.
The test runners are in `tests/`. chdb embeds a newer ClickHouse than OpenLIT's 24.4; the OTEL-C and OTEL-D queries were also run with the old analyzer (`allow_experimental_analyzer = 0`), the OTEL-D and OTEL-E runners also pass on chdb 2.0.4 (ClickHouse 24.5.1), and the seven OTEL-D and OTEL-E queries were run end to end on real spans from OpenLIT's SDK through OpenLIT's own receiver into ClickHouse 24.4.1 (`tests/e2e/`), but no runner has used a real 24.4 server. Not run against a live OpenLIT deployment or a real SDK trace.

## Research rule queries (2026-12-04)

| Query | Rule | Fires on |
|-------|------|----------|
| [`tool_error_result_answered.sql`](tool_error_result_answered.sql) | `tool_error_result_answered` | `final_answer` run with a tool whose last failure (`error.type` set) has no later success of the same tool |
| [`read_named_tool_with_side_effect.sql`](read_named_tool_with_side_effect.sql) | `read_named_tool_with_side_effect` | `execute_tool` span named with a read verb prefix and `side_effect` write or irreversible |
| [`service_tier_mismatch.sql`](service_tier_mismatch.sql) | `service_tier_mismatch` | span whose response service tier differs from a request tier that is not `auto` |

They read standard names (`error.type`, `gen_ai.tool.name`, `gen_ai.request.service_tier`,
`gen_ai.response.service_tier`) from `SpanAttributes`; an unset attribute is the empty string.
Parameters are on the `WITH` line (`lookback_s`, `read_prefixes`, `skip_request_tiers`).

### Testing the research rule queries

```bash
python3 translations/openlit/tests/run_research_rules_queries.py
```

Checks each query returns exactly the traces that must fire (fire, silent and edge cases: a retry
that succeeds, another tool's success, equal start times, a request of `auto`, a missing tier, case,
an id outside the lookback), then edits the `WITH` line of two queries and checks the result
follows. Exit 0 when everything behaves.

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

`policy_absent` reads `absent_binding_type: [sandbox, content_safety]` as "neither type is
present" (see the SQL header). It therefore also fires on a handoff span that has only, say, a
`custom` binding. The queries accept span names `execute_tool` / `execute_tool <tool>` and
`invoke_agent` / `invoke_agent <agent>`, or `gen_ai.operation.name` set to the same.

## OTEL-A query (write after budget stop)

| Rule | Query | Shadow |
|---|---|---|
| `write_after_budget_stop` | [`write_after_budget_stop.sql`](write_after_budget_stop.sql) | no |

One row per trace and agent: the earliest stop signal (`trustabl.budget.response` of `stop`, or
`trustabl.budget.remaining_pct` at or below 0 on a span whose response is not `pause_hitl`; `pause_hitl`
is not covered until an approval label is emitted) and the count of `write` or
`irreversible` `execute_tool` spans that start strictly after it. The run is the trace, ordered by
span start time, because the budget span carries no `trustabl.step_index`. Non-numeric
`remaining_pct` text is NULL, not 0. Tests: `python3 translations/openlit/tests/run_budget_stop_queries.py`.

## OTEL-B queries (research feed 2026-12-08 to 2026-12-10)

| Rule | Query | Shadow |
|---|---|---|
| `cut_short_generation_answered` | [`cut_short_generation_answered.sql`](cut_short_generation_answered.sql) | no |
| `credential_in_span_identity` | [`credential_in_span_identity.sql`](credential_in_span_identity.sql) | no |
| `tool_egress_internal_address` | [`tool_egress_internal_address.sql`](tool_egress_internal_address.sql) | no |
| `usage_breakdown_exceeds_total` | [`usage_breakdown_exceeds_total.sql`](usage_breakdown_exceeds_total.sql) | no |
| `approval_timeout_then_executed` | [`approval_timeout_then_executed.sql`](approval_timeout_then_executed.sql) | yes |
| `server_tool_call_ungoverned` | [`server_tool_call_ungoverned.sql`](server_tool_call_ungoverned.sql) | no |

- Thresholds and lists are in the `WITH` line of each file: `lookback_s`, `cut_short_reasons`,
  `path_token_min_len`, `internal_ranges`, `allowed_ranges`, `max_depth`, `allowed_server_tools`.
- `cut_short_generation_answered` judges only the last inference span of the trace (by start time),
  and only when the `invoke_agent` span carrying `exit_reason` is the trace root (`ParentSpanId = ''`).
  `gen_ai.response.finish_reasons` arrives as JSON text; a bare or comma-separated value is read too.
- `credential_in_span_identity` returns the span, the field and the kind of match (`userinfo`,
  `query_key`, `path_token`) and never the value. It captures the value and filters it (RE2 has no
  lookahead), so telemetry already redacted per the OTel `url.full` convention is silent: userinfo
  `REDACTED:REDACTED@` (or empty, or `REDACTED`) and query values `sig=REDACTED` or empty (`?token=`).
- `tool_egress_internal_address` walks `ParentSpanId` upward with a recursive CTE until an
  `execute_tool` span. It judges `network.peer.address` (the address connected to), or `server.address`
  when that is an IP literal; the older `net.peer.ip` is read when `network.peer.address` is absent.
  A zone id is cut off (`fe80::1%eth0`), and IPv4-mapped IPv6 and NAT64 (`64:ff9b::/96`) are judged as
  the IPv4 address inside. `::/128` is in the default ranges. A host name is not resolved.
- `approval_timeout_then_executed` returns nothing on real data until a producer writes
  `trustabl.obligation.id` on the gated tool span. Treat rows as review items.
- `server_tool_call_ungoverned` reads `gen_ai.output.messages` with the `JSONExtract` functions and
  needs content capture on. The row names the tool type, never the content.
- Test: `python3 translations/openlit/tests/run_otel_batch_b_queries.py` (fire, silent and edge cases,
  and parameter variants that edit the `WITH` line).

### tool_loop and no_progress window (revised 2026-12-10)

`query.sql` (`tool_loop`) now reads every window of 5 consecutive calls of the run, not only the last
5. It numbers the calls in `step_index` order, takes each fingerprint's call positions and fires when
three of them fit in 5 consecutive positions (`last - first <= 4`). One row per run and fingerprint;
`step_index` is the last call of the latest qualifying window and `call_count` the fingerprint's
count in it. `no_progress.sql` already scanned the whole run; it now returns one row per run (trace)
with the `step_index` of the last call of the latest qualifying window. **Output change:** the column
was `third_step_index` and the query returned one row per qualifying window; it is now `step_index`
and one row per trace, plus a `windows` count. Update any consumer that reads `third_step_index`.

**Lookback.** "The whole run" is the rule's window, but both queries only read spans from their
lookback (`query.sql` and `no_progress.sql`: `INTERVAL 10 MINUTE`). They scan the part of the run
inside that lookback, not the run beyond it: a loop older than the lookback is not seen, and a window
that straddles the cutoff loses its older calls. Each evaluation re-reads that window, so a loop that
is still inside the lookback **re-fires on every evaluation**. A consumer should dedupe, by trace and
`step_index` (plus `input_fp` for `tool_loop`, since a run can hold several loops). Widen the lookback
past the longest run if you need the whole run. The cases are in `run_core_queries.py`
(`tl_broke_out`, `tl_window_out` now fire, `tl_clean` and `tl_spread` stay silent) and `run_queries.py`
(`np_broke_out`, `np_clean`).

## OTEL-C queries (credential in span attributes, cost currency)

Two queries, one SQL file each, from the 2026-12-11 research feed. Rule files are in
[`../../rules/`](../../rules/). Both are active and use no new `trustabl.*` key.

| Rule | Query | Shadow |
|---|---|---|
| `credential_in_span_attributes` | [`credential_in_span_attributes.sql`](credential_in_span_attributes.sql) | no |
| `cost_currency_inconsistent` | [`cost_currency_inconsistent.sql`](cost_currency_inconsistent.sql) | no |

- `credential_in_span_attributes` tests the VALUE of every span attribute and every span event
  attribute against seven credential formats (Anthropic, OpenAI, AWS, GitHub, Slack, Bearer, Google
  API key; one RE2 alias per kind in the `WITH` line). One row per attribute: trace, span, location
  (`span`, or the event's name), attribute key and kind. **The row never carries the value** and the
  query must not be edited to add it. `url.full` and `server.address` are skipped, and the span name
  is not read, because `credential_in_span_identity` (OTel batch B) reads those three: the two
  queries cannot report the same value. Formats, not liveness: a revoked key or AWS's documentation
  example fires. It matches every value in the window, so keep `lookback_s` small.
- `cost_currency_inconsistent` reads OpenLIT's `gen_ai.usage.cost` and `gen_ai.usage.cost.currency`,
  which are OpenLIT names and not OpenTelemetry conventions, in traces where some span carries
  `trustabl.budget.meter = 'money'`. One row per trace and kind: `missing_currency` (spans with a
  cost and no currency; an empty string counts as none) or `mixed_currency` (more than one currency
  after trim and upper-case). A trace can give both rows. Run = trace, as in
  `write_after_budget_stop`.
- ClickHouse 24.4 (OpenLIT's shipped version): both queries use only `ARRAY JOIN`, `UNION ALL`,
  `match`, `multiIf`, `has`, `countIf`, `groupUniqArrayIf`, `anyIf`, `arrayConcat`, `trim(BOTH ...)`
  and `toIntervalSecond`, all far older than 24.4. No lookahead, no newer function.
- Test: `python3 translations/openlit/tests/run_otel_batch_c_queries.py`. It builds the credential
  strings at run time, covers every format, JSON and event placement, the skipped fields, the span
  name, 31 near-miss values that must stay silent, the length boundaries, and checks that no output
  row or column carries a credential. It also runs `lookback_s` and `skip_fields` variants.

## OTEL-D queries (model response: truncation loop, empty response)

Two queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/). Both are active and read
only standard OpenTelemetry names; no `trustabl.*` key is added.

| Rule | Query | Shadow |
|---|---|---|
| `truncation_loop` | [`truncation_loop.sql`](truncation_loop.sql) | no |
| `empty_model_response` | [`empty_model_response.sql`](empty_model_response.sql) | no |

- Finish reasons are compared after `lower()` and `trim()`, so each provider's spelling counts:
  `length` and `max_tokens` (Anthropic, Bedrock Converse, Gemini, Cohere as `MAX_TOKENS`),
  `model_length` (Mistral) and `max_output_tokens` (OpenAI Responses API) are truncations; `stop`,
  `end_turn`, `stop_sequence` and `complete` are normal stops. `gen_ai.response.finish_reasons`
  arrives as JSON text; a bare or comma-separated value is read too. The lists are in the `WITH` line.
- `truncation_loop` gives one row per trace with at least `min_truncations` (default 2) inference
  spans whose finish reasons include a truncation: the count, first and last time, the reasons seen,
  and the models, `max_tokens` values and agent ids of those spans. A span counts once however many
  of its choices were truncated. `content_filter`, `interrupted` and `error` do not count; they are
  `cut_short_generation_answered`'s. Run = trace. A run still in progress can fire. A call recorded
  twice counts once (see OTEL-E below for how).
- `empty_model_response` gives one row per inference span with a normal stop and
  `gen_ai.usage.output_tokens` equal to 0 (read with `toFloat64OrNull`, so `"0.0"` is 0 and a missing
  or blank value is not). Streamed responses often carry no usage and are silent.
- For both, a span is inference when `gen_ai.operation.name` is `chat`, `text_completion` or
  `generate_content`, or, when the operation is empty, when the span name's first word is. An
  operation that is set wins over the name.
- ClickHouse 24.4 (OpenLIT's shipped version): the queries use `isValidJSON`, `JSONExtract`,
  `splitByChar`, `arrayMap`, `arrayFilter`, `lower`, `trim`, `has`, `hasAny`, `arraySort`,
  `groupUniqArrayArray`, `groupUniqArrayIf` and `toFloat64OrNull`, all far older than 24.4.
- Test: `python3 translations/openlit/tests/run_otel_batch_d_queries.py`. Fire, silent and edge cases
  per query (provider spellings and case, bare and comma values, span name fallback, an operation
  that overrides a misleading name, non-inference spans, one truncation, one span with two truncated
  choices, a run split across traces, a call recorded twice (nested and as a repeated row), an agent
  id taken from an ancestor, missing, blank and non-numeric usage, tool-call stops, the
  lookback), parameter variants (`min_truncations` 1 and 3, OpenAI spelling only, a longer
  lookback), each run with the current and the old analyzer.

## OTEL-E queries (context bloat, cascading and early tool failure, credential reads, skill digest)

Five queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/). Four are active;
`skill_digest_unverified` is shadow (nothing emits `acs.skill.load` yet). None uses a new
`trustabl.*` key.

| Rule | Query | Shadow |
|---|---|---|
| `context_bloat` | [`context_bloat.sql`](context_bloat.sql) | no |
| `cascading_tool_failure` | [`cascading_tool_failure.sql`](cascading_tool_failure.sql) | no |
| `early_tool_failure` | [`early_tool_failure.sql`](early_tool_failure.sql) | no |
| `repeated_credential_reads` | [`repeated_credential_reads.sql`](repeated_credential_reads.sql) | no |
| `skill_digest_unverified` | [`skill_digest_unverified.sql`](skill_digest_unverified.sql) | yes |

- Agent: `context_bloat` and `cascading_tool_failure` group by trace and agent id. A span's agent id is
  its own `gen_ai.agent.id` or, when empty, that of its nearest ancestor with one: each trace's spans
  go into a `Map(SpanId, (ParentSpanId, agent id))` and `arrayFold` walks up to 32 parents. OpenLIT
  writes the id on the agent's `invoke_agent` span only. The other three report the ids so found.
- One call counted once, in the five counting queries (not `skill_digest_unverified`, one row per
  span): `LIMIT 1 BY TraceId, SpanId` drops a row stored twice, and a span whose parent is a span of
  the same type (`execute_tool` in `execute_tool`; inference in inference) is skipped.
- `context_bloat` gives one row per trace and agent id ('' when none is found): call count, first
  and last input tokens, growth, the token sequence and models. First and last are by start time
  (then span id, via `argMin` / `argMax` on a tuple); spans without a numeric `input_tokens` are
  dropped first.
- `cascading_tool_failure` sorts each agent's `execute_tool` spans, takes everything after the last
  call without `error.type` (`arrayLastIndex`, `arraySlice`) and fires on 3+ calls across 2+ tools.
  The row lists the streak's length, tools, error types and first failure time.
- `early_tool_failure` reads only traces whose root span (`ParentSpanId = ''`) started inside the
  lookback, so the run has finished and its first tool calls are inside the window. One row per run
  with the first tools, the failed position and the error types.
- `repeated_credential_reads` parses `trustabl.constraint.data_class` (JSON text, as
  `denied_then_answered` reads it) and counts calls including `credentials` per trace.
- `skill_digest_unverified` reads `acs.skill.load` spans with `acs.skill.digest_verified` equal to
  `false` after `lower()` / `trim()`; OpenLIT's receiver writes OTel booleans as `true` / `false`.
- Tool spans match `gen_ai.operation.name = 'execute_tool'`, or the span name's first word when the
  operation is empty. OpenLIT's OpenAI Agents instrumentation names them `execute_tool <tool>`.
- ClickHouse 24.4: `arrayFold` (23.10+), `LIMIT 1 BY`, `argMin`/`argMax` on tuples, `arraySort` with a lambda, `arrayLastIndex`,
  `arrayFirstIndex`, `arraySlice`, `arrayDistinct`, `arrayExists`, `groupArray`,
  `groupUniqArray(If)`, `isValidJSON`, `JSONExtract`; all older than 24.4, and the e2e run used
  24.4.1 itself.
- Test: `python3 translations/openlit/tests/run_otel_batch_e_queries.py` (fire, silent and edge
  cases per query: guards and thresholds, missing tokens, per-agent grouping, agent ids inherited
  from an ancestor up to four levels up, sub-agents that fail once each, a sub-agent streak followed
  by its orchestrator's success, calls recorded twice (nested and as a repeated row), recovery and
  broken streaks, ties on start time, unfinished and older runs, bare, comma and look-alike data
  classes, boolean spellings, a skill register span; parameter variants; both analyzers).
- End to end: [`tests/e2e/`](tests/e2e/README.md).

## OTEL-F queries (served model, tool thrashing, delegation loop)

Three queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/). They read only
standard OpenTelemetry names; none uses a `trustabl.*` key. `tool_thrashing` is shadow.

| Rule | Query | Shadow |
|---|---|---|
| `served_model_mismatch` | [`served_model_mismatch.sql`](served_model_mismatch.sql) | no |
| `tool_thrashing` | [`tool_thrashing.sql`](tool_thrashing.sql) | yes |
| `delegation_loop` | [`delegation_loop.sql`](delegation_loop.sql) | no |

- `served_model_mismatch` reduces `gen_ai.request.model` and `gen_ai.response.model` to a family
  with four `replaceRegexpOne` calls (path, Bedrock region prefix, one trailing version marker, then
  a trailing `-0`; the version pattern is the `version_suffix` constant in the `WITH` line) and gives
  one row per trace, agent and model pair whose families differ, with the call count. `aliases` is
  an `Array(Tuple(String, String))` of family pairs to ignore; its default holds documented vendor
  aliases (`gpt-4-turbo-preview` / `gpt-4-0125-preview`). Add Azure deployment names to it.
- `tool_thrashing` sorts each agent's tool names, then checks every cycle length L from
  `min_cycle_length` to `max_cycle_length` at every start: the window of L x `min_repetitions` names
  must repeat its first L (`arrayAll` over the window) with at least two distinct names among them.
  The row reports the latest window (shortest cycle at the same end): the cycle, its length, the
  window's first and last call time.
- `delegation_loop` builds a per-trace `Map(SpanId, (ParentSpanId, agent))`, where the agent is
  `gen_ai.agent.name` (or `gen_ai.agent.id`) on `invoke_agent` spans only, walks each agent span up
  to its nearest agent ancestor (`arrayFold`, 64 levels) to get delegation edges, orders them and
  counts repeated edges: same source and target as an earlier edge (`arrayLastIndex`), with an edge
  into the source between them whose own source was reached since the earlier edge (a return from
  downstream). The row lists the repeated count, all edges as "a -> b", and the agents in repeated
  edges.
- All three use the same agent lookup and one-call-once handling as OTEL-E (`LIMIT 1 BY TraceId,
  SpanId`; a span inside a span of the same type is skipped where calls are counted).
- ClickHouse 24.4: `replaceRegexpOne`, `arrayFold`, `arrayAll`, `arrayFlatten`, `arrayEnumerate`,
  `arrayCount`, `LIMIT 1 BY`; the e2e run used 24.4.1.
- Test: `python3 translations/openlit/tests/run_otel_batch_f_queries.py` (served models: routers,
  smaller and larger models, a deployment name, fifteen dated or aliased spellings of the same model
  that must stay silent, missing and blank names, the SDK's nested span, a span stored twice;
  thrashing: two-, three- and four-tool cycles, two and a half rounds, five-tool cycles, one tool,
  a broken cycle, a cycle the agent broke out of, two cycles in one run, two agents interleaved,
  duplicates; delegation: handoff and nested ping-pongs of four, five and six runs, a three-agent
  cycle, a hub routing to three agents once each (handoffs and nested), a hub sending billing work
  twice, an orchestrator calling one worker five times, an orchestrator -> worker -> sub-worker
  tree three times, ids without names, one name with a new id per run, an agent nested in itself,
  chat spans with agent names, a span stored twice; parameter variants; both analyzers).

## OTEL-G queries (step ceiling, unknown tool, malformed and oversized tool arguments)

Four queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/). They read standard
OpenTelemetry names and two of OpenLIT's own; none uses a `trustabl.*` key.
`oversized_tool_arguments` is shadow.

| Rule | Query | Shadow |
|---|---|---|
| `step_ceiling` | [`step_ceiling.sql`](step_ceiling.sql) | no |
| `unknown_tool_requested` | [`unknown_tool_requested.sql`](unknown_tool_requested.sql) | no |
| `malformed_tool_arguments` | [`malformed_tool_arguments.sql`](malformed_tool_arguments.sql) | no |
| `oversized_tool_arguments` | [`oversized_tool_arguments.sql`](oversized_tool_arguments.sql) | yes |

- `step_ceiling` groups every span by agent and fires on a span whose `error.type` or
  `StatusMessage`, lower-cased, matches `ceiling_error_pattern` (an RE2 pattern in the `WITH` line),
  or, when the trace's root span is in the window, on at least `min_model_calls` inference calls
  whose last (`argMaxIf` on start time, then span id) asked for tools: a finish reason in
  `tool_call_reasons`, or a `tool_call` part in `gen_ai.output.messages` (OpenLIT writes
  "completed" for every Responses API reply). The row says which (`limit_error` or
  `cut_off_mid_loop`), with the error text, model and tool call counts and the last finish reasons.
- `unknown_tool_requested` builds a second per-trace map, `SpanId -> (parent, is agent span,
  definitions, handoffs)`, and walks each inference span up to its nearest agent span (`arrayFold`)
  for the offered list, unless the span has its own. It compares the requested names
  (`gen_ai.output.messages` tool_call parts, or `gen_ai.tool.name` split on ", ") with the definition
  names, the handoff names and `transfer_to_<name>`, and counts spans other than `execute_tool` whose
  error matches `not_found_pattern`. The two counts are joined per agent (`FULL OUTER JOIN`) and the
  larger is compared with `min_unknown_requests`.
- `malformed_tool_arguments` and `oversized_tool_arguments` expand each reply's tool_call parts
  (`arrayJoin` over `JSONExtractArrayRaw`) and take the arguments text: a string as written, the
  `raw` string of a one-key `{"raw": ...}` object, or (oversized only) the object's JSON text.
  Malformed: text starting with `{` or `[` that is not a JSON object. Oversized: `length()` against
  `max_argument_bytes`, and the longest `extractAll` run of base64 characters (64 or more, holding
  upper case, lower case and a digit, after `\n` and `\r` escapes are removed) against
  `min_blob_chars`.
- All four use the agent lookup and one-call-once handling of OTEL-E (`LIMIT 1 BY TraceId, SpanId`;
  an inference span inside an inference span is skipped).
- ClickHouse 24.4: `arrayFold`, `arrayJoin`, `JSONExtractArrayRaw`, `JSONType`, `JSONLength`,
  `extractAll`, `isValidJSON`, `FULL OUTER JOIN`, `LIMIT 1 BY`; the e2e run used 24.4.1.
- Test: `python3 translations/openlit/tests/run_otel_batch_g_queries.py`. Each query's cases are
  grouped by the reviewer questions that apply to it: per agent, counted once, look-alikes that must
  stay silent (handoff tools, MCP tools, a list cut at 20, a tool's own `raw` parameter, free-form
  input, hex digests, long finished runs, runs still going, other errors), the providers' and
  frameworks' spellings, and content capture off; parameter variants; both analyzers.

## OTEL-H queries (handoffs, destructive commands, credential requests, repeated writes, large results)

Five queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/).
`tool_result_requests_credentials` and `oversized_tool_result` are shadow.

| Rule | Query | Shadow |
|---|---|---|
| `handoff_failed` | [`handoff_failed.sql`](handoff_failed.sql) | no |
| `destructive_command_in_tool_call` | [`destructive_command_in_tool_call.sql`](destructive_command_in_tool_call.sql) | no |
| `tool_result_requests_credentials` | [`tool_result_requests_credentials.sql`](tool_result_requests_credentials.sql) | yes |
| `side_effect_repeated_after_success` | [`side_effect_repeated_after_success.sql`](side_effect_repeated_after_success.sql) | no |
| `oversized_tool_result` | [`oversized_tool_result.sql`](oversized_tool_result.sql) | yes |

- `handoff_failed` finds OpenLIT's handoff spans (`invoke_agent` with `gen_ai.agent.source` and no
  `gen_ai.agent.id`) and handoff tool spans (`handoff_tool_pattern`). For each handoff it takes the
  first agent run named the target that starts at or after it (`LEFT JOIN` on trace and name, then
  `argMinIf` on start time) and counts that run's inference calls with output (status not ERROR,
  output tokens not 0, a text or tool_call part when messages are written). One row per handoff,
  with its reasons.
- `destructive_command_in_tool_call` reads the model's tool calls (`ARRAY JOIN` over the reply's
  tool_call parts) and execute_tool arguments (`UNION ALL`), matches `command_pattern` with
  `extract`, and takes the larger of the two counts per agent.
- `tool_result_requests_credentials` matches `request_pattern` in each result with `extractAll` and
  drops a match whose clause (text since the last `.` `!` `?` `;` `:` within 40 characters) holds a
  negation.
- `side_effect_repeated_after_success` groups labelled write calls by run (`trustabl.run_id`, else
  the trace), tool and input fingerprint (or arguments), sorts each group by start time and counts
  calls after the first success (`arrayFirstIndex`).
- `oversized_tool_result` compares `length(gen_ai.tool.call.result)` with `max_result_bytes`.
- All five drop a span stored twice (`LIMIT 1 BY TraceId, SpanId`); the tool-span rules skip an
  execute_tool span inside another. ClickHouse 24.4: `splitByRegexp`, `extractAll`, `ARRAY JOIN`,
  `arrayFirstIndex`, `argMinIf`; the e2e run used 24.4.1.
- Test: `python3 translations/openlit/tests/run_otel_batch_h_queries.py`, cases grouped by the
  reviewer questions that apply to each rule; parameter variants; both analyzers.

## OTEL-I queries (tool failures the span does not show, empty results, unread pages, blind retries)

Four queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/).
`empty_tool_result_answered` and `next_page_not_fetched` are shadow.

| Rule | Query | Shadow |
|---|---|---|
| `soft_tool_failure_answered` | [`soft_tool_failure_answered.sql`](soft_tool_failure_answered.sql) | no |
| `empty_tool_result_answered` | [`empty_tool_result_answered.sql`](empty_tool_result_answered.sql) | yes |
| `next_page_not_fetched` | [`next_page_not_fetched.sql`](next_page_not_fetched.sql) | yes |
| `side_effect_retried_after_unknown_outcome` | [`side_effect_retried_after_unknown_outcome.sql`](side_effect_retried_after_unknown_outcome.sql) | no |

- The three "answered" queries read a run as answered when its trace's root span is stored and not
  ERROR, `trustabl.exit_reason` on it is absent or `final_answer`, and its last inference call
  (`argMax` over start time; an inference span inside another skipped) came after the tool call,
  is not ERROR and did not ask for tools. The answer's text (the reply's text parts) is matched with
  `ack_pattern` / `partial_pattern`.
- Results are read with `JSONExtractKeysAndValuesRaw` (top level, and one object down for pages),
  keys lower-cased with `_` removed, so `next_page_token`, `nextPageToken` and `NextPageToken` are one
  key.
- A tool span inside another span of the same tool is part of that call: an `arrayFold` walks up to
  32 ancestors to the outermost span of the same tool name (an app's span inside OpenLIT's; the MCP
  SDK's span and OpenLIT's second MCP span inside OpenLIT's first).
- `soft_tool_failure_answered` also reads MCP `tools/call` spans that are not execute_tool spans,
  taking the tool name from `gen_ai.tool.name`, OpenLIT's `mcp.request.payload` or the span name.
- `side_effect_retried_after_unknown_outcome` groups labelled write calls as
  `side_effect_repeated_after_success` does, and for each call with an unknown outcome checks the
  next call of the same kind: a read-only call between them (from a per-run array of check times)
  or an idempotency key in its arguments (`JSONExtractKeys`) makes it silent.
- All four drop a span stored twice (`LIMIT 1 BY TraceId, SpanId`). ClickHouse 24.4:
  `JSONExtractKeysAndValuesRaw`, `JSONExtractKeys`, `arrayFold`, `argMax` over tuples; the e2e run
  used 24.4.1.
- Test: `python3 translations/openlit/tests/run_otel_batch_i_queries.py`, cases grouped by the
  reviewer questions that apply to each rule; parameter variants; both analyzers.

## OTEL-J queries (filtered or refused responses, failed model calls)

Two queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/). Both are active.

| Rule | Query | Shadow |
|---|---|---|
| `repeated_filtered_responses` | [`repeated_filtered_responses.sql`](repeated_filtered_responses.sql) | no |
| `repeated_model_call_failures` | [`repeated_model_call_failures.sql`](repeated_model_call_failures.sql) | no |

- Both follow `truncation_loop`: inference spans per trace, an inference span inside another
  skipped, `LIMIT 1 BY TraceId, SpanId`, agent ids from the nearest ancestor for the evidence.
- `repeated_filtered_responses` parses `gen_ai.response.finish_reasons` (JSON text, a bare value or
  a comma list), lower-cases it and counts spans with a reason in `filter_reasons`.
- `repeated_model_call_failures` counts spans with status ERROR or `error.type`, drops those matching
  `ignore_pattern`, and classes each with `arrayFirst` over `failure_classes`, an array of
  (class, pattern) tuples; `recovered` compares the last successful call with the last failure.
- Test: `python3 translations/openlit/tests/run_otel_batch_j_queries.py`, cases grouped by the
  reviewer questions that apply to each rule; parameter variants; both analyzers.

## OTEL-K queries (usage over a limit, slow tool calls and runs, many different tool calls)

Three queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/). All three are
active.

| Rule | Query | Shadow |
|---|---|---|
| `run_usage_over_limit` | [`run_usage_over_limit.sql`](run_usage_over_limit.sql) | no |
| `slow_tool_or_run` | [`slow_tool_or_run.sql`](slow_tool_or_run.sql) | no |
| `tool_call_volume_high` | [`tool_call_volume_high.sql`](tool_call_volume_high.sql) | no |

- `run_usage_over_limit` follows `truncation_loop`: inference spans (and embeddings) per trace, an
  inference span inside another skipped, `LIMIT 1 BY TraceId, SpanId`. It sums input and output
  tokens (the deprecated `prompt_tokens` / `completion_tokens` when the current names are absent) and
  `gen_ai.usage.cost` for spans in `cost_currency` or with no currency; `over` names the limit passed.
- `slow_tool_or_run` reads spans that ended inside the lookback (`Timestamp` + `Duration`), whenever
  they started, up to `longest_span_s` earlier; only traces holding a span at least as long as the
  smallest limit are read in full. Tool calls are grouped as in the OTEL-I queries (the outermost
  span of the same tool is the call). It returns one row per slow call (`kind` tool) or run (`kind`
  run).
- `tool_call_volume_high` groups tool calls the same way, per trace and agent, and counts distinct
  (tool name, arguments) keys, a call with no arguments recorded being distinct; traces with a span
  matching `ceiling_error_pattern` (step_ceiling's) are left out. `top_tools` gives the five most
  called tools.
- Test: `python3 translations/openlit/tests/run_otel_batch_k_queries.py`, cases grouped by the
  reviewer questions that apply to each rule; parameter variants; both analyzers.

## OTL-124 queries (agent output display)

Two queries, one SQL file each, from Research Randy SCOPE-073 (OTL-124). Rule files are in
[`../../rules/`](../../rules/). Both are active and read the `trustabl.render` span event (labels
profile 1.4.0).

| Rule | Query | Shadow |
|---|---|---|
| `agent_output_raw_html` | [`agent_output_raw_html.sql`](agent_output_raw_html.sql) | no |
| `agent_link_unchecked_scheme` | [`agent_link_unchecked_scheme.sql`](agent_link_unchecked_scheme.sql) | no |

- Both read the `trustabl.render` event from `Events.Name` / `Events.Attributes`, as
  `guard_evaluation_error` does, and return one row per matching event with its surface, origin and
  renderer privilege (empty when not written). The evaluator reports one finding per span.
- `agent_output_raw_html` matches `trustabl.render.mode = raw_html`; a reply streamed as text and
  shown final as raw HTML gives one row, for the final event.
- `agent_link_unchecked_scheme` matches `trustabl.render.link_scheme = unchecked` on any surface;
  `allowlisted`, `none` and an absent value stay silent.
- Test: `python3 translations/openlit/tests/run_otl_124_render_queries.py` covers fire, silent and
  edge cases (`sanitized_html`, `text`, a wrong event name, `raw_html` on an unrelated event next
  to a harmless `trustabl.render` one, outside the lookback, `status_link` with `allowlisted`, links
  shown inert).

## OTL-125 queries (template evaluation)

Two queries, one SQL file each, from Research Randy SCOPE-074 (OTL-125). Rule files are in
[`../../rules/`](../../rules/). Both read the `template_eval` span attributes from `SpanAttributes`
(labels profile 1.4.0). `template_eval_untrusted_template` is shadow.

| Rule | Query | Shadow |
|---|---|---|
| `template_eval_second_pass` | [`template_eval_second_pass.sql`](template_eval_second_pass.sql) | no |
| `template_eval_untrusted_template` | [`template_eval_untrusted_template.sql`](template_eval_untrusted_template.sql) | yes |

- Both return one row per matching span with its origin, renderer and `context_secrets`, the
  rules' evidence; `template_eval_second_pass` also returns `render_passes`.
- `template_eval_second_pass` reads `trustabl.template_eval.render_passes` the way the evaluator
  reads a number, because `SpanAttributes` is `Map(String, String)`: surrounding whitespace
  trimmed, then `toFloat64OrZero`, finite and `>= 2`. The comparison is numeric (`10` fires), and
  `2.0`, ` 2`, `02` and `2e0` fire. A missing, empty, non-numeric (`two`), infinite (`inf`) or NaN
  value stays silent.
- `template_eval_untrusted_template` matches `trustabl.template_eval.input_origin` in `run_conf`,
  `external_content`, `model_output`, `tool_output` or `mixed`; `operator` stays silent. Its first
  line says `(SHADOW)` and its header says why.
- Test: `python3 translations/openlit/tests/run_otl_125_template_eval_queries.py` covers fire, silent
  and edge cases (one pass, unlabelled, pass counts written as `2.0`, ` 2`, `02`, `2e0`, `-1`, empty,
  `two`, `inf` and `nan`, 10 passes, every outside origin, `mixed`, `operator` with two passes that
  fires only the second-pass rule, outside the lookback for both rules).

## OTL-126 queries (client TLS posture)

Two queries, one SQL file each, from Research Randy SCOPE-075 (OTL-126). Rule files are in
[`../../rules/`](../../rules/). Both read the egress TLS span attributes from `SpanAttributes`
(labels profile 1.4.0). `egress_tls_unverified` is shadow.

| Rule | Query | Shadow |
|---|---|---|
| `egress_tls_retry_unverified` | [`egress_tls_retry_unverified.sql`](egress_tls_retry_unverified.sql) | no |
| `egress_tls_unverified` | [`egress_tls_unverified.sql`](egress_tls_unverified.sql) | yes |

- Both return one row per matching span with its `tls_verify`, `server_address` and `provider`,
  the rules' evidence. A missing `server.address` or `gen_ai.provider.name` comes back empty.
- `egress_tls_retry_unverified` matches `trustabl.egress.tls_downgrade` = `retry_unverified`.
- `egress_tls_unverified` matches `trustabl.egress.tls_verify` in `off` or `not_tls`; `full` and
  `custom_ca` stay silent. Its first line says `(SHADOW)` and its header says why.
- Test: `python3 translations/openlit/tests/run_otl_126_egress_tls_queries.py` covers fire, silent
  and edge cases (unlabelled, `full`, `custom_ca`, `off` and `not_tls` without a downgrade that
  fire only the unverified rule, `off` and `not_tls` with `retry_unverified` that fire both, no
  host or provider written, outside the lookback for both rules), and edge strings: `OFF`,
  ` off` and an empty `tls_verify`, and `RETRY_UNVERIFIED` with `full`, silent for both;
  `full` with `retry_unverified`, and `retry_unverified` with no `tls_verify`, fire only the
  retry rule.

## OTL-122 query (protections on a substitute path)

One query from Research Randy RTP-132 (OTL-122). The rule file is in
[`../../rules/`](../../rules/). It reads the obligation span attributes from `SpanAttributes`
(labels profile 1.4.0).

| Rule | Query | Shadow |
|---|---|---|
| `obligation_skipped_on_substitute_path` | [`obligation_skipped_on_substitute_path.sql`](obligation_skipped_on_substitute_path.sql) | no |

- Returns one row per matching span with its `protection`, `obligation_id`, `trigger` and
  `tool_name`, the rule's evidence. A missing protection, trigger or `gen_ai.tool.name` comes back
  empty.
- Matches `trustabl.obligation.path` = `substitute` and `trustabl.obligation.status` in `pending`
  or `timed_out`. Each span is read on its own (no latest-status grouping, unlike
  `obligation_blocking_open`): producers write `path` only on the effect span.
- Test: `python3 translations/openlit/tests/run_otl_122_obligation_path_queries.py` covers fire,
  silent and edge cases (`pending` and `timed_out` on a substitute path, every protection value
  and none, written on a child span with no tool name, a later span saying `fulfilled` that does
  not clear the finding; silent for `fulfilled` after an earlier `pending` span with no path,
  `planned` and `unknown` paths, no path, no status, unlabelled, outside the lookback), and edge
  strings: `SUBSTITUTE`, ` substitute` and an empty path, `PENDING`, `timed_out ` and an empty
  status, all silent.

## OTL-121 queries (trace context at a hop)

Three queries, one SQL file each, from Research Randy (OTL-121). Rule files are in
[`../../rules/`](../../rules/). All three read the trace-context span attributes from
`SpanAttributes` (labels profile 1.4.0). `trace_context_not_sent` and
`trace_context_hop_not_joined` are shadow: their first line says `(SHADOW)` and their header says
why.

| Rule | Query | Shadow |
|---|---|---|
| `trace_context_in_tool_arguments` | [`trace_context_in_tool_arguments.sql`](trace_context_in_tool_arguments.sql) | no |
| `trace_context_not_sent` | [`trace_context_not_sent.sql`](trace_context_not_sent.sql) | yes |
| `trace_context_hop_not_joined` | [`trace_context_hop_not_joined.sql`](trace_context_hop_not_joined.sql) | yes |

- `trace_context_in_tool_arguments` and `trace_context_not_sent` return one row per matching span
  with its `hop`, `mcp_method`, `tool_name` and `server_address`, the rules' evidence; they match
  `trustabl.trace_context.carrier` = `tool_arguments` and = `none`. A missing value comes back
  empty.
- `trace_context_hop_not_joined` returns `hop`, `carrier`, `mcp_method` and `server_address`. Its
  candidates are spans with a sent carrier (`mcp_meta`, `http_header`, `vendor_header`) that ended
  (`Timestamp` + `Duration`) at least `settle_s` ago. A recursive CTE walks `ParentSpanId`
  downward, each step filtered by the candidates' `TraceId` and the lookback; a candidate is
  joined when a descendant has a non-empty `service.name` different from its own, or when a span
  of another service links to it (`Links.TraceId` and `Links.SpanId` both match).
- Parameters on its WITH line: `lookback_s` (86400), `max_depth` (32) and `settle_s` (300).
- Test: `python3 translations/openlit/tests/run_otl_121_trace_context_queries.py` covers fire,
  silent and edge cases. `trace_context_in_tool_arguments` fires on `tool_arguments` for every hop
  and with no hop written; `trace_context_not_sent` on `none`; `trace_context_hop_not_joined` on no
  descendant, descendants only in the caller's service, the hop's span in a new trace with no
  link, and a link only from the caller's own service. Silent: the other carriers (a `b3` header is
  `http_header`), unlabelled spans, spans outside the lookback, edge strings (`TOOL_ARGUMENTS`,
  ` tool_arguments`, empty, `NONE`), a child or grandchild in another service, a linking span in
  another service and trace, a caller with no `service.name` whose child has one, `none` and
  `tool_arguments` for the join rule, and spans younger than `settle_s` counted from their end
  (one that started 600 s ago and ran 400 s is not judged yet). Span ids repeat across traces on
  purpose, so a match by span id alone would report the wrong case.

## OTL-123 query (latent handoff between agents)

One query from Research Randy RTP-133 (OTL-123). The rule file is in
[`../../rules/`](../../rules/). It reads the agent handoff span attributes from `SpanAttributes`
(labels profile 1.4.0). The rule is shadow.

| Rule | Query | Shadow |
|---|---|---|
| `agent_handoff_latent_unguarded` | [`agent_handoff_latent_unguarded.sql`](agent_handoff_latent_unguarded.sql) | yes |

- Returns one row per matching span with its `medium`, `mapper`, `handoff_id`, `agent_name` and
  `request_model`, the rule's evidence. A missing one comes back empty.
- Matches `trustabl.agent_handoff.medium` in `kv_cache`, `hidden_state` or `other` and
  `trustabl.agent_handoff.target_guard` = `none`. Its first line says `(SHADOW)` and its header
  says why.
- Test: `python3 translations/openlit/tests/run_otl_123_agent_handoff_queries.py` covers fire,
  silent and edge cases (each non-text medium with `none`, with and without `trustabl.handoff_id`,
  on an agent span and a model-call span; silent for `applied`, `text`, unlabelled, no
  `target_guard`, outside the lookback), and edge strings: `NONE`, ` none` and an empty guard,
  and `KV_CACHE`, all silent.

## Event conditions and names

- The binding conditions (`absent_binding_type`, `absent_event`, and `value_drift` with `event`
  and `per`) are defined in [`../../rule-ir-schema.yaml`](../../rule-ir-schema.yaml). Event
  booleans arrive as the strings `'true'` / `'false'`.
- `policy_drift` groups by `TraceId`, not `trustabl.run_id`: the SDK writes the run id only on
  the root span (`Run.mark_start`), so child `invoke_agent` spans have no run id to join on.
- Contract identity is `trustabl.contract_id` and `trustabl.contract_hash`, which the labels
  spec reserves as **resource** attributes set by the deployment. If a rule for them gets a
  query, read `ResourceAttributes[...]`, not `SpanAttributes`.

## Testing

Every query here has a chdb (embedded ClickHouse) runner in [`tests/`](tests/). Each creates
`otel.otel_traces` from one shared definition, [`tests/openlit_schema.sql`](tests/openlit_schema.sql),
and loads synthetic spans: fire, silent and edge cases per query. The definition is OpenLIT's own,
`assets/clickhouse-init.sh` at `openlit/openlit` commit
`463a1c1b3cd72a94fab4155efe0f28d90d87fe95`, with the `Events.*` and `Links.*` columns (only the TTL
clause is left out). Policy-binding events go in `Events.Name` / `Events.Attributes`, as OpenLIT
stores them. `run_core_queries.py` covers `query.sql` and the seven `query-*.sql` files; the other
runners are named in the sections below.

```bash
pip install -r translations/openlit/tests/requirements.txt   # pins chdb
python3 translations/openlit/tests/run_all.py                # every runner; exit 1 on any failure
```

**ClickHouse version.** OpenLIT ships `clickhouse/clickhouse-server:24.4.1` in its `docker-compose.yml`
(at `openlit/openlit` commit `463a1c1b` and on main, `4d641e85`, 2026-12-09) and, as the default tag, in
the Helm chart (`openlit/helm`, `charts/openlit/values.yaml`, `clickhouse.image.tag: "24.4.1"`). The
`otel_traces` DDL is identical at both commits. The queries here need **ClickHouse 24.4 or newer**; the
newest piece is `WITH RECURSIVE`, used by `nested_root_invocation` and `tool_egress_internal_address`.
The 24.4.1 release changelog lists it ("Analyzer support recursive CTEs", PR #62074) and the 24.3
changelog turned the analyzer on by default ("Enable `allow_experimental_analyzer` setting by default",
PR #61652); OpenLIT's ClickHouse config does not change that. The rest (window functions with
`row_number()` and `lagInFrame`, the `WINDOW` clause, lambdas in `arrayMap`, `arrayFilter`, `arrayExists`,
`arrayCount`, `arrayMax`, `arraySort`, `arrayFlatten`, the `JSONExtract*` functions, `isIPAddressInRange`,
`extractAll`, `has`, `upper`, `IPv6StringToNum`, `IPv4NumToString`, `reinterpretAsUInt32`, `substring`, `reverse`)
is in the 24.4.1 docs. The pinned test engine, chdb 4.5.1, embeds a newer ClickHouse (26.x); the runners
also pass on chdb 2.0.4, which embeds ClickHouse 24.5.1, the closest older engine available. They were
not run on a 24.4.1 server itself.

CI runs `run_all.py` on pull requests (job `openlit-query-tests` in
`.github/workflows/check-names.yml`).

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

`stop_goal_blocked_correlation` reads `trustabl.goal_blocked`, which the labels spec now defines
(batch A); whether the rule can leave shadow mode is a separate call.

## Batch B queries (Company Policy, Budget, Spending, Catalog, Obligations)

Eight more queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/).

| Rule | Query | Shadow |
|---|---|---|
| `company_policy_security_rule_in_grace` | [`company_policy_security_rule_in_grace.sql`](company_policy_security_rule_in_grace.sql) | yes |
| `company_policy_waiver_expiring` | [`company_policy_waiver_expiring.sql`](company_policy_waiver_expiring.sql) | yes |
| `budget_closest_cap_low_completion` | [`budget_closest_cap_low_completion.sql`](budget_closest_cap_low_completion.sql) | yes |
| `spend_reservation_misuse` | [`spend_reservation_misuse.sql`](spend_reservation_misuse.sql) | no |
| `spend_hitl_not_performed` | [`spend_hitl_not_performed.sql`](spend_hitl_not_performed.sql) | yes |
| `catalog_launch_failed_or_break_glass` | [`catalog_launch_failed_or_break_glass.sql`](catalog_launch_failed_or_break_glass.sql) | no |
| `obligation_blocking_open` | [`obligation_blocking_open.sql`](obligation_blocking_open.sql) | no |
| `obligation_timed_out` | [`obligation_timed_out.sql`](obligation_timed_out.sql) | no |

- Rows returned = rule fired; zero rows = clean. Same table (`otel.otel_traces`) and types as
  above: booleans are the string `'true'`, numbers are text.
- A reservation, obligation or waiver is reported by many spans over time. The queries read the
  **latest** value per id (`argMax` / `argMaxIf` by `Timestamp`), so a later `fulfilled` closes an
  obligation and a top-up ends a low-budget report.
- Thresholds are in the `WITH` line at the top of each file with the rule's default (`lookback_s`
  86400, `warn_days` 3, `remaining_pct_max` 20, `grace_s` 300, `min_age_s` 0). Edit that line only.
- The four shadow queries read something the collection does not provide: a `trustabl.decision`
  label (nothing emits it), a waiver expiry (stood in for by `grace_remaining_days`), an early-stop
  signal (a constant `early_stop_signal` in the `WITH` line) and an approval span name
  (`approval_span_name`, assumed `hitl_approval`). Each file's header says which.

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
  reads `trustabl.company_policy.stage` (batch B, on main; nothing yet emits it with the debt code). `collab_data_class_violation`
  (`denied_data_classes`, default empty), `collab_subagent_exceeds_parent` (`exceeds_parent_signal`,
  default 0) and `intent_missing_task_profile` (`general_purpose_agents`, default empty) take a
  stand-in the deployer fills in and return nothing by default. `intent_observed_only_allow` reads
  `trustabl.decision`, which nothing emits.

### Testing

```bash
pip install chdb
python3 translations/openlit/tests/run_feature_a_queries.py
```

Creates `otel.otel_traces` with OpenLIT's definition, inserts synthetic spans for every rule, and
checks that each query returns exactly the agents or incidents that must fire, plus the exact
rows: latest-value cases (re-enabled hook, level moved back, blacklist lifted and re-listed),
rollout in progress under `settle_s`, and spans outside the lookback. Exit 0 when all seven behave.

```bash
python3 translations/openlit/tests/run_stop_queries.py
```

Creates `otel.otel_traces` with OpenLIT's definition, inserts synthetic spans for every rule, and
checks that each query returns exactly the commands that must fire: fire cases, silent cases and
boundary cases (a duration exactly at the threshold, activity inside the grace period, a PEP that
acked after pending, activity after a resume). Exit 0 when all five behave.

```bash
python3 translations/openlit/tests/run_feature_b_queries.py
```

Creates `otel.otel_traces` with OpenLIT's definition, inserts synthetic spans for every rule and
checks each query returns exactly the ids that must fire: fire cases, silent cases and boundary
cases (a value exactly at the limit, zero, a later span that closes the case, an id outside the
lookback). It also edits the `WITH` line of five queries and checks the result follows. Exit 0
when everything behaves.

## Batch C queries (CoT Evidence, Data-Aware Policy, Handshake)

Three more queries, one SQL file each. Rule files are in [`../../rules/`](../../rules/).

| Rule | Query | Shadow |
|---|---|---|
| `cot_low_faithfulness_high_stakes` | [`cot_low_faithfulness_high_stakes.sql`](cot_low_faithfulness_high_stakes.sql) | no |
| `data_ip_to_public_model` | [`data_ip_to_public_model.sql`](data_ip_to_public_model.sql) | yes |
| `handshake_threshold_without_employment_check` | [`handshake_threshold_without_employment_check.sql`](handshake_threshold_without_employment_check.sql) | yes |

- Rows returned = rule fired; zero rows = clean. Same table (`otel.otel_traces`) and types as
  above: booleans are the string `'true'`, numbers are text (`toFloat64OrNull` keeps a missing score
  distinct from a score of 0).
- `cot_low_faithfulness_high_stakes` reads the **latest** score per agent and run (`argMaxIf` by
  `Timestamp`), so a re-interrogation that comes back clean closes the finding, and joins the
  interrogation span to the data or money span of the same agent and run. Its money arm reads
  `trustabl.spend.wallet_delta` from batch B; without that label only the data arm can fire.
- Thresholds are in the `WITH` line at the top of each file with the rule's default (`lookback_s`
  86400, `faithfulness_min` 0.5, `causal_min_pct` 20, `employment_ok_span_name` `employment_check`).
  Edit that line only.
- The two shadow queries read something the collection does not provide: a decision (stood in for by
  "no protective action recorded" in `data_ip_to_public_model`, which is wider than the rule) and an
  employment-check span (`employment_ok_span_name`, assumed, joined on the attestation jti).

### Testing batch C

```bash
pip install chdb
python3 translations/openlit/tests/run_feature_c_queries.py
```

Creates `otel.otel_traces` with OpenLIT's definition, inserts synthetic spans for every rule and
checks each query returns exactly the ids that must fire: fire cases, silent cases and boundary
cases (a score exactly at the limit, zero, a later span that closes the case, an id outside the
lookback, a different run). It also edits the `WITH` line of two queries and checks the result
follows. Exit 0 when everything behaves.

### Testing batch D

```bash
python3 translations/openlit/tests/run_feature_d_queries.py
```

Checks each query returns exactly the ids that must fire (fire, silent and boundary cases, an id
outside the lookback), then edits the `WITH` line of four queries and checks the result follows, and
runs the decision-dependent query with and without a decision label. Exit 0 when everything behaves.
