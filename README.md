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

## Identity, Admitter, Collaboration and Intent rules (batch D)

Nine rules for four control-plane features (Bound Estate adds labels but no rule, see below). They
read labels the labels SDK writes (`agent-reliability-otel-labels`, branch `feat/feature-labels-d`);
names and values are those of sections 2.2, 2.8, 2.10, 2.18 and 2.19 of the Trustabl OTEL Labels and
Rules Complete Collection (29 Nov 2026), with four renames: `trustabl.collab.contract_id` (the
collection's `contract_id`, which the spec keeps for the deployment's contract),
`trustabl.collab.parent_contract_id` (`parent_contract_id`), `trustabl.intent.rule_id` (`rule.id`)
and `trustabl.intent.rule_source` (`rule.source`). The agent is `gen_ai.agent.id`. Thresholds
are parameters with a stated default (the `WITH` line of the OpenLIT query).

| Rule | Severity | Fix class | Shadow | Why shadow |
|------|----------|-----------|--------|------------|
| [`identity_child_wider_than_parent`](rules/identity_child_wider_than_parent.yaml) | high | `identity.recompile_child` | no | |
| [`identity_mismatch_or_stale_in_production`](rules/identity_mismatch_or_stale_in_production.yaml) | critical | `identity.block_promotion` | **yes** | the stage label is `trustabl.company_policy.stage` from batch B, not on main |
| [`composition_emergent_enablement_refused`](rules/composition_emergent_enablement_refused.yaml) | high | `composition.ticket_pair` | no | |
| [`composition_ceiling_probe`](rules/composition_ceiling_probe.yaml) | high | `composition.raise_band` | no | |
| [`composition_dspm_residual_deny`](rules/composition_dspm_residual_deny.yaml) | low | `composition.raise_edge_evidence` | no | "allowed path" is read as same trace |
| [`collab_data_class_violation`](rules/collab_data_class_violation.yaml) | high | `collab.reject_packet` | **yes** | no label for the classes a contract denies |
| [`collab_subagent_exceeds_parent`](rules/collab_subagent_exceeds_parent.yaml) | high | `collab.deny_subagent` | **yes** | no label for the parent's limits |
| [`intent_observed_only_allow`](rules/intent_observed_only_allow.yaml) | medium | `intent.convert_to_ask` | **yes** | needs a decision; no label carries it |
| [`intent_missing_task_profile`](rules/intent_missing_task_profile.yaml) | medium | `intent.apply_restrictive_profile` | **yes** | no label says an agent is general-purpose |

Bound Estate (2.10): the collection's section 3 defines no rule for it (its index names "Uncertified
session" and "Refuse cluster" without a trigger), so none is built. `trustabl.decision`, read by
`intent_observed_only_allow`, and `trustabl.company_policy.stage` are allowlisted in
`scripts/otel-names-allowlist.txt`; neither is a label of this batch.

OpenLIT queries for all nine are in [`translations/openlit/`](translations/openlit/) and were run in
chdb (embedded ClickHouse) with OpenLIT's `otel_traces` table definition and synthetic spans, fire and
silent cases for each (`translations/openlit/tests/run_feature_d_queries.py`). Not run against a
live OpenLIT or a real SDK trace.

## Status

v0.1, first slice. No translator tooling exists yet — every vendor translation
is hand-authored to prove (or, for the three speculative packs, sketch) the
rule-IR-to-vendor-format mapping, not generated. Licensed Apache-2.0.
