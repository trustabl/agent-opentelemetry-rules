# Trustabl Agent OpenTelemetry Rules — v0.1

A small Apache-2.0 OpenTelemetry process-metadata profile (`trustabl.*` span
attributes and events) plus a deterministic runtime rule format, published as
data so any observability backend can evaluate it against live agent trace data.

## What this is not

- **Not loaded, parsed, or evaluated by `trustabl scan`.** The
  [`agent-reliability-analyzer`](https://github.com/trustabl/agent-reliability-analyzer)
  engine never imports or fetches anything from this repository. Nothing here
  is part of that engine's `ScanResult`, `RulesSkipped`, or
  `SupportedSchemaVersion` compatibility contract.
- **Not related to `agent-reliability-rules`**, the engine's own
  static-analysis rule pack repo. Those rules are pulled and evaluated
  *in-process* by the `trustabl` binary against source code it just parsed.
  The rules in this repository are evaluated by third-party observability
  backends (Grafana, Langfuse, Datadog, OpenLIT, …) against live OpenTelemetry trace
  data — the `trustabl` binary is never in that loop.

## Layout

- [`attribute-profile.yaml`](attribute-profile.yaml) — the v0.1 `trustabl.*`
  span attribute and event reference.
- [`rule-ir-schema.yaml`](rule-ir-schema.yaml) — the rule YAML shape reference.
- [`rules/`](rules/) — all twelve v0.1 rules, each as a YAML file:
  `tool_loop`, `retry_storm`, `policy_absent`, `policy_drift`,
  `contract_drift`, `irreversible_unguarded`, `constraint_hit` (shadow),
  `false_idempotent`, `handoff_unbound`, `instrumentation_degraded`,
  plus two from the DSPM addendum: `dspm_unbound`, `denied_then_answered`.
- [`translations/`](translations/) — worked translations of the rules into
  vendor-native formats. Confidence varies by backend — see each subdirectory's
  own README for specifics:
  - [`translations/grafana/`](translations/grafana/) — dashboard JSON +
    alerting-rule provisioning YAML, shaped for self-publish to Grafana's
    own catalog.
  - [`translations/langfuse/`](translations/langfuse/) — a score-config JSON.
    Apply against your own Langfuse project via their API.
  - [`translations/datadog/`](translations/datadog/) — a Monitor API JSON
    object. Apply against your own Datadog org.
  - [`translations/dunetrace/`](translations/dunetrace/) — a `detectors.yml`
    adapter mapping onto Dunetrace's existing `TOOL_LOOP` detector.
    **Speculative** — no verified access to Dunetrace's real config format.
  - [`translations/phoenix/`](translations/phoenix/) — a Python span evaluator
    function. **Speculative** — shape inferred from Phoenix's evaluator API.
  - [`translations/langsmith/`](translations/langsmith/) — a saved-filter
    query. **Most speculative of the seven** — LangSmith's filter grammar
    cannot fully express the sliding-window condition in one filter.
  - [`translations/openlit/`](translations/openlit/) — a ClickHouse SQL
    detection query against OpenLIT's `otel_traces` table. Uses an exact
    call-count window via `row_number()` — closer to the rule's intent than
    the time-window approximation in the Grafana/Datadog packs.
- [`scripts/`](scripts/) — `create-datadog-monitor.py`: translates any rule
  YAML into a Datadog composite monitor via the Monitors API.

## v0.1 rules

All twelve rules are authored as YAML files in [`rules/`](rules/), each
following the shape defined in [`rule-ir-schema.yaml`](rule-ir-schema.yaml):

| Rule | Severity | Fix class | Shadow |
|------|----------|-----------|--------|
| [`tool_loop`](rules/tool_loop.yaml) | high | `policy.cap_tool` | no |
| [`retry_storm`](rules/retry_storm.yaml) | high | `policy.cap_retries` | no |
| [`policy_absent`](rules/policy_absent.yaml) | high | `policy.require_bundle` | no |
| [`policy_drift`](rules/policy_drift.yaml) | high | `policy.pin_bundle` | no |
| [`contract_drift`](rules/contract_drift.yaml) | high | `policy.pin_contract` | no |
| [`irreversible_unguarded`](rules/irreversible_unguarded.yaml) | critical | `policy.require_constraint` | no |
| [`constraint_hit`](rules/constraint_hit.yaml) | medium | `policy.review_constraint` | **yes** |
| [`false_idempotent`](rules/false_idempotent.yaml) | high | `policy.audit_tool` | no |
| [`handoff_unbound`](rules/handoff_unbound.yaml) | high | `policy.require_bundle_on_handoff` | no |
| [`instrumentation_degraded`](rules/instrumentation_degraded.yaml) | medium | `instrumentation.add_emitter` | no |
| [`dspm_unbound`](rules/dspm_unbound.yaml) | high | `policy.require_bundle` | no |
| [`denied_then_answered`](rules/denied_then_answered.yaml) | high | `policy.require_constraint` | no |

`constraint_hit` is shadow-only: constraint fires are expected behavior, not a
defect — the rule surfaces them for trend analysis without paging anyone.

The Grafana translation in [`translations/grafana/`](translations/grafana/) is
fully worked for `tool_loop`. The other eleven rules follow the same mapping;
translating them is the next translation-pack slice.

## Stop Everywhere rules

Five rules for the Stop Everywhere feature (one action that stops an agent at every enforcement
point, PEP, and proves it). They read the `trustabl.stop.*` and `trustabl.pep` labels, which the
labels SDK writes (`agent-reliability-otel-labels`, branch `feat/stop-everywhere-labels`). The
stopped agent is `gen_ai.agent.id`. Each rule takes its thresholds as parameters with a stated
default (the `params` block in the rule file; the OpenLIT queries put them in one `WITH` line).

`trustabl.stop.command_id`, `.scope`, `.pep_status` and `.reversible` are the names in section 2.7
of the Trustabl OTEL Labels and Rules Complete Collection. `trustabl.stop.pep_reason`, `.duration_s`,
`.residual_activity` and `.resumed`, and the `trustabl.pep` values `hooks`, `agt`, `okta`, `entra`,
`ad` and `ans`, are **proposals** the collection does not have and the attribute spec has not
accepted. A rule that reads a proposed label is shadow until it is accepted.

| Rule | Severity | Fix class | Shadow | Reads |
|------|----------|-----------|--------|-------|
| [`stop_incomplete`](rules/stop_incomplete.yaml) | high | `stop.complete_or_escalate` | no | collection labels only |
| [`stop_residual_activity`](rules/stop_residual_activity.yaml) | critical | `stop.investigate_residual` | no | collection labels, within `window_s` (10 min) of confirmation; proposed `resumed` and `residual_activity` refine it |
| [`stop_hook_already_disabled`](rules/stop_hook_already_disabled.yaml) | high | `stop.restore_hooks` | **yes** | proposed `pep_reason` |
| [`stop_slow`](rules/stop_slow.yaml) | medium | `stop.investigate_latency` | **yes** | proposed `duration_s` |
| [`stop_goal_blocked_correlation`](rules/stop_goal_blocked_correlation.yaml) | low | `stop.review_goal_blocked` | **yes** | `trustabl.goal_blocked`, which nothing emits yet |

OpenLIT queries for all five are in [`translations/openlit/`](translations/openlit/) and were run
in chdb (embedded ClickHouse) with OpenLIT's `otel_traces` table definition and synthetic spans, a
fire and a silent case each (`translations/openlit/tests/run_stop_queries.py`). Not run against a
live OpenLIT or a real SDK trace. Details in
[`translations/openlit/README.md`](translations/openlit/README.md).

## Status

v0.1, first slice. No translator tooling exists yet — every vendor translation
is hand-authored to prove (or, for the three speculative packs, sketch) the
rule-IR-to-vendor-format mapping, not generated. Licensed Apache-2.0.
