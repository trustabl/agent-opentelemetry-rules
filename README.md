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

## Feature-label rules, batch A

Seven rules for Graduated Containment, Sandbox Policy Assurance, Contract-Drift Alerts and Fleet
Watch, from section 3 of the Trustabl OTEL Labels and Rules Complete Collection. They read the
labels the SDK writes (`agent-reliability-otel-labels`, branch `feat/feature-labels-a`), which are
sections 2.1, 2.4, 2.5 and 2.6 of the collection. The agent is `gen_ai.agent.id`. None of these
labels is in the attribute spec yet, so they need to be accepted there before the rules ship. Each
rule takes its thresholds as parameters with a stated default (the `params` block in the rule file;
the OpenLIT queries put them in one `WITH` line).

| Rule | Severity | Fix class | Shadow | Reads |
|------|----------|-----------|--------|-------|
| [`containment_hook_disabled`](rules/containment_hook_disabled.yaml) | high | `containment.restore_hooks` | no | latest `hook.status` and `containment_level` per agent |
| [`containment_goal_blocked`](rules/containment_goal_blocked.yaml) | low | `containment.review_ceiling` | no | `goal_blocked` |
| [`sandbox_tip_hash_mismatch`](rules/sandbox_tip_hash_mismatch.yaml) | high | `sandbox.reattest_policy` | no | latest `sandbox.tip_hash` and `sandbox.loaded_hash` per agent; `settle_s` (60) |
| [`sandbox_prover_counterexample`](rules/sandbox_prover_counterexample.yaml) | high | `sandbox.block_promotion` | **yes** | `sandbox.prover_result`; the gate mode has no label |
| [`drift_detected`](rules/drift_detected.yaml) | high | `drift.investigate` | no | `drift.detected`, `drift.pep` |
| [`fleet_also_exposed`](rules/fleet_also_exposed.yaml) | high | `fleet.stop_also_exposed` | **yes** | `fleet.also_exposed`; incident severity has no label |
| [`fleet_blacklist_active`](rules/fleet_blacklist_active.yaml) | low | `fleet.confirm_spawn_deny` | no | latest `fleet.blacklist_active` per incident |

A rule that needs a signal the collection has no label for is shadow, and its query is wider than
the rule says. `sandbox_prover_counterexample` needs the gate mode; `fleet_also_exposed` needs the
incident severity. `rules/contract_drift.yaml` (a contract SHA changing mid-run) is a different
rule from `drift_detected` (the explicit drift flag).

The Stop Everywhere rule `stop_goal_blocked_correlation` (shadow, branch
`feat/stop-everywhere-labels`) reads `trustabl.goal_blocked`; these labels are what emits it.

OpenLIT queries for all seven are in [`translations/openlit/`](translations/openlit/) and were run
in chdb (embedded ClickHouse) with OpenLIT's `otel_traces` table definition and synthetic spans, a
fire and a silent case each (`translations/openlit/tests/run_feature_a_queries.py`). Not run
against a live OpenLIT or a real SDK trace.

## Status

v0.1, first slice. No translator tooling exists yet — every vendor translation
is hand-authored to prove (or, for the three speculative packs, sketch) the
rule-IR-to-vendor-format mapping, not generated. Licensed Apache-2.0.
