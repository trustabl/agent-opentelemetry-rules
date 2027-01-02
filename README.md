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
- [`rules/`](rules/) — twenty-four rules, each as a YAML file: the twelve v0.1 rules:
  `tool_loop`, `retry_storm`, `policy_absent`, `policy_drift`,
  `contract_drift`, `irreversible_unguarded`, `constraint_hit` (shadow),
  `false_idempotent`, `handoff_unbound`, `instrumentation_degraded`,
  plus two from the DSPM addendum: `dspm_unbound`, `denied_then_answered`;
  and twelve P1 rules (five active, seven shadow), listed in the P1 table below.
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
  - [`translations/openlit/`](translations/openlit/) — ClickHouse SQL
    detection queries against OpenLIT's `otel_traces` table, for `tool_loop`,
    `retry_storm`, `false_idempotent`, `policy_absent`, `handoff_unbound`,
    `instrumentation_degraded`, `dspm_unbound` and `policy_drift`, plus the five active
    P1 rules (`goal_abandonment`, `premature_termination`, `no_progress`,
    `empty_retrieval_answered`, `tool_avoidance`).
    `tool_loop` uses an exact call-count window (every 5 consecutive calls of the run, from `row_number()`
    positions) — closer to the rule's intent than the time-window approximation in the Grafana/Datadog
    packs.
- [`scripts/`](scripts/) — `create-datadog-monitor.py` posts the `tool_loop` monitor JSON
  ([`translations/datadog/monitor.json`](translations/datadog/monitor.json)) to the Datadog
  Monitors API; it does not read rule YAML and handles no other rule.
  `check-otel-names.py` checks every `trustabl.*` name against the labels spec.

## v0.1 rules

The first twelve rules are authored as YAML files in [`rules/`](rules/), each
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
`denied_then_answered` needs `trustabl.constraint.data_class` to tell a deny that a later
allowed call resolved from one that was never resolved. Guard writes it when the host names
a call's data assets and the contract has a DSPM data scope; without it every deny counts
(see its Limits).

The Grafana, Datadog, Langfuse, Dunetrace, Phoenix and LangSmith packs translate
`tool_loop` only. The Grafana mapping table describes `tool_loop`; the other rules do not
follow it. The OpenLIT pack covers nine rules (see above), each with its own reading
documented in its SQL header.

## Names

Attribute and event names follow the labels spec (`spec/keys.json` in
`agent-reliability-otel-labels`); `scripts/check-otel-names.py` enforces it. Contract identity
is `trustabl.contract_id` and `trustabl.contract_hash`: the spec reserves both as **resource**
attributes that the deployment sets through `OTEL_RESOURCE_ATTRIBUTES`; the SDK does not write
them. `trustabl.constraint.decision`, `.kind`, `.reason_code` (profile 1.2.0) and
`.data_class` (profile 1.3.0) are in the spec: the SDK writes them on `execute_tool` with
`MarkConstraint`, copied from the OWASP ACS Guardian's answer. The data class uses Trustabl
Guard DSPM's classes (`pii`, `phi`, `payment_card`, `credentials`, `confidential`,
`financial`). `trustabl.contract.version` and the other `trustabl.constraint.*` names
(`binding_id`, `sha256`) are not in the spec and are allowlisted in
`scripts/otel-names-allowlist.txt` until the tech leads decide them. Event
conditions (`absent_binding_type`, `absent_event`, `value_drift` per key) are defined in
`rule-ir-schema.yaml`.

## Rule status

"Works" means the data the rule reads is written by the labels SDK and the names match the
spec. Checked by reading the SDK; OpenLIT queries were run on synthetic spans only.

| Rule | Status | OpenLIT query |
|------|--------|---------------|
| `tool_loop` | works | yes |
| `retry_storm` | works | yes |
| `false_idempotent` | works | yes |
| `policy_absent` | works | yes |
| `handoff_unbound` | works | yes |
| `instrumentation_degraded` | works | yes |
| `dspm_unbound` | works | yes |
| `policy_drift` | works | yes |
| `contract_drift` | needs deployment to set the resource attributes | no |
| `irreversible_unguarded` | data written when the host stamps the Guardian's answer (`MarkConstraint`); on a host that does not, every irreversible call has no `kind` and is flagged. A denied call never ran and is not read | no |
| `constraint_hit` | decision written by the SDK; reads `deny`, skipping the host's `GUARDIAN_UNREACHABLE` outages | no |
| `denied_then_answered` | decision and data class written by the SDK, `exit_reason` by `mark_run_end`; the data class comes from Guard when the host names the call's data assets, and a deny with none counts | yes |
| `agent_output_raw_html` | works once the host calls `mark_render` (labels profile 1.4.0) | yes |
| `agent_link_unchecked_scheme` | works once the host calls `mark_render` with `link_scheme` (labels profile 1.4.0) | yes |
| `template_eval_second_pass` | works once the host calls `mark_template_eval` and writes the field's total passes (labels profile 1.4.0) | yes |
| `template_eval_untrusted_template` | shadow; works once the host calls `mark_template_eval` (labels profile 1.4.0) | yes |
| `egress_tls_retry_unverified` | works once the host calls `mark_egress_tls` (labels profile 1.4.0) | yes |
| `egress_tls_unverified` | shadow; works once the host calls `mark_egress_tls` (labels profile 1.4.0) | yes |
| `obligation_skipped_on_substitute_path` | works once a producer calls `mark_obligation` with `path` on the effect span (labels profile 1.4.0); no producer does yet | yes |
| `trace_context_in_tool_arguments` | works once a caller calls `mark_trace_context` (labels profile 1.4.0); no producer does yet | yes |
| `trace_context_not_sent` | shadow; works once a caller calls `mark_trace_context` (labels profile 1.4.0) | yes |
| `trace_context_hop_not_joined` | shadow; OpenLIT query only (the evaluator cannot walk descendants or read links yet) | yes |
| `agent_handoff_latent_unguarded` | shadow; works once the receiving host calls `mark_agent_handoff` (labels profile 1.4.0); no producer does yet | yes |

What each rule catches and whether it works today:
[`docs/rule-business-value.md`](docs/rule-business-value.md).

## P1 rules

Twelve more rules, from the OpenLIT integration plan. The five active ones use
only names the labels spec defines (three were added to it: `trustabl.expected_tools`,
`trustabl.retrieval.result_count`, `trustabl.progress_marker`) and have an
[OpenLIT query](translations/openlit/). The seven **shadow** rules need labels or
policy data that nothing emits yet; their names are proposed, not defined, and
are listed in [`scripts/otel-names-allowlist.txt`](scripts/otel-names-allowlist.txt).

| Rule | Severity | Fix class | Shadow |
|------|----------|-----------|--------|
| [`goal_abandonment`](rules/goal_abandonment.yaml) | medium | `agent.cap_steps` | no |
| [`premature_termination`](rules/premature_termination.yaml) | medium | `agent.complete_expected_steps` | no |
| [`no_progress`](rules/no_progress.yaml) | high | `agent.cap_steps` | no |
| [`empty_retrieval_answered`](rules/empty_retrieval_answered.yaml) | high | `agent.require_grounding` | no |
| [`tool_avoidance`](rules/tool_avoidance.yaml) | medium | `agent.require_tool_use` | no |
| [`ungrounded_destination`](rules/ungrounded_destination.yaml) | high | `policy.require_grounded_destination` | **yes** |
| [`sensitive_read_external_send`](rules/sensitive_read_external_send.yaml) | critical | `policy.restrict_egress` | **yes** |
| [`untrusted_input_privileged_call`](rules/untrusted_input_privileged_call.yaml) | high | `policy.gate_privileged_call` | **yes** |
| [`repeated_policy_denials`](rules/repeated_policy_denials.yaml) | high | `policy.stop_on_repeated_denial` | **yes** |
| [`denied_then_allowed_sink`](rules/denied_then_allowed_sink.yaml) | critical | `policy.close_sink_bypass` | **yes** |
| [`agent_edits_own_config`](rules/agent_edits_own_config.yaml) | critical | `policy.protect_agent_config` | **yes** |
| [`delegation_trust_escalation`](rules/delegation_trust_escalation.yaml) | high | `policy.narrow_delegation` | **yes** |

That makes 24 rules, 8 of them shadow (the 7 above and `constraint_hit`).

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

## Company Policy, Budget, Spending, Catalog and Obligations rules (batch B)

Eight rules for four control-plane features. They read labels the labels SDK writes
(`agent-reliability-otel-labels`, branch `feat/feature-labels-b`); every label name and value is the
one in sections 2.3, 2.9, 2.11 and 2.16 of the Trustabl OTEL Labels and Rules Complete Collection
(29 Nov 2026). The agent is `gen_ai.agent.id`. Thresholds are parameters with a stated default (the
`params` block in the rule file; the OpenLIT queries put them in one `WITH` line). A rule is shadow
when the collection's trigger needs a signal that no listed label or producer carries.

| Rule | Severity | Fix class | Shadow | Why shadow |
|------|----------|-----------|--------|------------|
| [`company_policy_security_rule_in_grace`](rules/company_policy_security_rule_in_grace.yaml) | critical | `company_policy.remediate_in_grace` | **yes** | needs a decision (`allow`); no label carries it |
| [`company_policy_waiver_expiring`](rules/company_policy_waiver_expiring.yaml) | medium | `company_policy.renew_or_fix_waiver` | **yes** | no waiver-expiry label; stand-in is `grace_remaining_days` |
| [`budget_closest_cap_low_completion`](rules/budget_closest_cap_low_completion.yaml) | medium | `budget.recommend_early_stop` | **yes** | no early-stop signal; stand-in constant in the query |
| [`spend_reservation_misuse`](rules/spend_reservation_misuse.yaml) | critical | `spend.freeze_funding` | no | |
| [`spend_hitl_not_performed`](rules/spend_hitl_not_performed.yaml) | high | `spend.require_hitl` | **yes** | no approval span listed; span name is assumed |
| [`catalog_launch_failed_or_break_glass`](rules/catalog_launch_failed_or_break_glass.yaml) | medium | `catalog.review_launch` | no | |
| [`obligation_blocking_open`](rules/obligation_blocking_open.yaml) | high | `obligation.discharge` | no | |
| [`obligation_timed_out`](rules/obligation_timed_out.yaml) | high | `obligation.escalate` | no | |

`trustabl.decision`, read by the first rule, is named only in the collection's sample alert and is
allowlisted in `scripts/otel-names-allowlist.txt`; it is not a label of this batch.
`spend_reservation_misuse` does not see a second use of one reservation by the same agent with no
residual sweep, because no label marks a settlement.

OpenLIT queries for all eight are in [`translations/openlit/`](translations/openlit/) and were run
in chdb (embedded ClickHouse) with OpenLIT's `otel_traces` table definition and synthetic spans, fire
and silent cases for each (`translations/openlit/tests/run_feature_b_queries.py`). Not run against a
live OpenLIT or a real SDK trace.

## CoT Evidence, Data-Aware Policy and Handshake rules (batch C)

Three rules for three of the five batch C features. They read labels the labels SDK writes
(`agent-reliability-otel-labels`, branch `feat/feature-labels-c`); every label name and value is the
one in sections 2.12 to 2.15 and 2.17 of the Trustabl OTEL Labels and Rules Complete Collection
(29 Nov 2026). The agent is `gen_ai.agent.id`. Thresholds are parameters with a stated default (the
`params` block in the rule file; the OpenLIT queries put them in one `WITH` line). A rule is shadow
when the collection's trigger needs a signal that no listed label or producer carries.

| Rule | Severity | Fix class | Shadow | Why shadow |
|------|----------|-----------|--------|------------|
| [`cot_low_faithfulness_high_stakes`](rules/cot_low_faithfulness_high_stakes.yaml) | high | `cot.require_hitl` | no | |
| [`data_ip_to_public_model`](rules/data_ip_to_public_model.yaml) | high | `data.force_local_route` | **yes** | the trigger ends in "allow"; no label carries a decision |
| [`handshake_threshold_without_employment_check`](rules/handshake_threshold_without_employment_check.yaml) | high | `handshake.require_employment_check` | **yes** | no employment-check span or label is listed; span name and the join on the jti are assumed |

Digital Twin / RSI and Parameterized Templates have labels (in the labels SDK) but no rule: section
3 of the collection lists none for them, and only the feature index mentions "(expansion / utility)"
and "(exception applied)" as things to watch, with no trigger. No rule was invented for them.

`cot_low_faithfulness_high_stakes` joins the interrogation span to the action it judges by agent and
run, because they are different spans, and reads "regulated data" as any
`trustabl.data.detected_entity` and "money" as a non-zero `trustabl.spend.wallet_delta`. That label
belongs to the Budget and Spending Controls batch (batch B) and is allowlisted in
`scripts/otel-names-allowlist.txt` until it merges; the money arm is silent until then, the data arm
works now. The collection's trigger has an `OR` and an `AND` with no brackets; the rule reads it as
(score low OR load-bearing low) AND (data OR money).

OpenLIT queries for all three are in [`translations/openlit/`](translations/openlit/) and were run
in chdb (embedded ClickHouse) with OpenLIT's `otel_traces` table definition and synthetic spans, fire
and silent cases for each (`translations/openlit/tests/run_feature_c_queries.py`). Not run against a
live OpenLIT or a real SDK trace.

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
| [`identity_mismatch_or_stale_in_production`](rules/identity_mismatch_or_stale_in_production.yaml) | critical | `identity.block_promotion` | **yes** | the stage label is `trustabl.company_policy.stage` from batch B (now on main), but nothing yet emits it on the same span as the debt code |
| [`composition_emergent_enablement_refused`](rules/composition_emergent_enablement_refused.yaml) | high | `composition.ticket_pair` | no | |
| [`composition_ceiling_probe`](rules/composition_ceiling_probe.yaml) | high | `composition.raise_band` | no | |
| [`composition_dspm_residual_deny`](rules/composition_dspm_residual_deny.yaml) | low | `composition.raise_edge_evidence` | no | "allowed path" is read as same trace |
| [`collab_data_class_violation`](rules/collab_data_class_violation.yaml) | high | `collab.reject_packet` | **yes** | no label for the classes a contract denies |
| [`collab_subagent_exceeds_parent`](rules/collab_subagent_exceeds_parent.yaml) | high | `collab.deny_subagent` | **yes** | no label for the parent's limits |
| [`intent_observed_only_allow`](rules/intent_observed_only_allow.yaml) | medium | `intent.convert_to_ask` | **yes** | needs a decision; no label carries it |
| [`intent_missing_task_profile`](rules/intent_missing_task_profile.yaml) | medium | `intent.apply_restrictive_profile` | **yes** | no label says an agent is general-purpose |

Bound Estate (2.10): the collection's section 3 defines no rule for it (its index names "Uncertified
session" and "Refuse cluster" without a trigger), so none is built. `trustabl.decision`, read by
`intent_observed_only_allow`, is allowlisted in `scripts/otel-names-allowlist.txt`; it is not a label
of this batch. `trustabl.company_policy.stage` is defined by batch B on main and is no longer allowlisted.

OpenLIT queries for all nine are in [`translations/openlit/`](translations/openlit/) and were run in
chdb (embedded ClickHouse) with OpenLIT's `otel_traces` table definition and synthetic spans, fire and
silent cases for each (`translations/openlit/tests/run_feature_d_queries.py`). Not run against a
live OpenLIT or a real SDK trace.

## Research rules, 2026-12-04

Three rules from the rules research sheet (OTel track, rows dated 2026-12-04). Each reads standard
OpenTelemetry names and existing labels only: no `trustabl.*` key was added for `error.type` or the
`gen_ai.*` names, the labels spec is unchanged, and the standard names are listed in
`attribute-profile.yaml` (`research_rules_standard_names`). All three are active: everything they
read is emitted (standard attributes, `trustabl.exit_reason`, `trustabl.tool.side_effect`).

| Rule | Severity | Fix class | Shadow | Source |
|------|----------|-----------|--------|--------|
| [`tool_error_result_answered`](rules/tool_error_result_answered.yaml) | medium | `agent.handle_tool_errors` | no | semantic-conventions-genai PR #759 |
| [`read_named_tool_with_side_effect`](rules/read_named_tool_with_side_effect.yaml) | medium | `tool.rename_or_reclassify` | no | GHSA-32mv-32p6-9rqh (Mission MCP) |
| [`service_tier_mismatch`](rules/service_tier_mismatch.yaml) | low | `provider.review_service_tier` | no | semantic-conventions-genai PR #718 |

Each rule file states its source and its limits. New IR condition: `no_later_span`; `starts_with` now
also takes a list parameter (see `rule-ir-schema.yaml`). `service_tier_mismatch` needed no new
condition (`differs_from` already existed). The research sheet cites CVE-2026-142158 for the second
rule, which neither the advisory page nor NVD (blocked) confirmed, so the GHSA is cited.

OpenLIT queries are in [`translations/openlit/`](translations/openlit/) and were run in chdb with
OpenLIT's `otel_traces` table definition and synthetic spans, fire, silent and edge cases for each
(`translations/openlit/tests/run_research_rules_queries.py`). Not run against a live OpenLIT or a
real SDK trace.

## Research rules, 2026-12-07

Two rules from the rules research sheet (rows dated 2026-12-07, track OTel). Both are active, since
OpenLIT and standard instrumentations emit the data. Neither uses a `trustabl.*` key and the labels
spec is not changed: the names they read are listed in `attribute-profile.yaml` under
`otel_standard_and_openlit_names` (the `guard.*` names marked OpenLIT-specific).

| Rule | Severity | Source | Shadow |
|------|----------|--------|--------|
| `guard_evaluation_error` | medium | OpenLIT docs PR #2084 (commit 340f2391) and `guard/_pipeline.py` at that commit | no |
| `nested_root_invocation` | low | semantic-conventions-genai PR #689 (commit 366c18d5) | no |

- `guard_evaluation_error`: a span has an OpenLIT `guard.evaluation` event with
  `guard.classification = guard_error` (a deny guard raised and was turned into a fail-closed deny).
  Reports `guard.name`, `guard.action`, `guard.phase`. It cannot see fail-open redact/warn guard
  errors (recorded as allow with no classification); the static rule from batch 11 covers that side.
- `nested_root_invocation`: an `invoke_agent` span with `gen_ai.agent.invocation.root = true` has an
  `invoke_agent` ancestor in the same trace with the same `service.instance.id`. Remote parents are
  excluded; an absent root is not an error.

Two conditions were added to `rule-ir-schema.yaml`: `has_event` and `has_ancestor`. OpenLIT queries
and a chdb runner (`translations/openlit/tests/run_research_rules_2026_12_07_queries.py`, with
fire, silent and edge cases, including a remote-parent case that must stay silent) are in
`translations/openlit/`. Not run against a live OpenLIT or a real SDK trace.

## OTL-124: agent output display

Two rules from Research Randy SCOPE-073 (OTL-124). Both read the `trustabl.render` span event that
the labels SDK writes from profile 1.4.0 (`mark_render` / `markRender` / `MarkRender`, one event
per time model, agent or tool output is shown to a person). Both are active. The event and its five
attributes are listed in `attribute-profile.yaml`; the rules use the existing `has_event` condition.

| Rule | Severity | Source | Shadow |
|------|----------|--------|--------|
| `agent_output_raw_html` | high | SiYuan GHSA-3rvg-qxwg-f3c6 | no |
| `agent_link_unchecked_scheme` | high | Coder GHSA-5wcx-v9qj-4gj6 | no |

- `agent_output_raw_html`: a span has a `trustabl.render` event with `trustabl.render.mode =
  raw_html`. Origin is not filtered (every origin is untrusted). Reports surface, origin and
  renderer privilege; severity stays high with `node_integration`, which is shown as evidence.
  Limit: only hosts that call the helper are seen, and a display with no recording span leaves
  nothing.
- `agent_link_unchecked_scheme`: a span has a `trustabl.render` event with
  `trustabl.render.link_scheme = unchecked`, on any surface. `allowlisted` and `none` (links shown
  inert) stay silent. Reports surface, origin and renderer privilege. Limit: as above, and an
  event without `link_scheme` (unknown) is not seen.

OpenLIT queries and a chdb runner (`translations/openlit/tests/run_otl_124_render_queries.py`, with
fire, silent and edge cases) are in `translations/openlit/`. Not run against a live OpenLIT or a
real SDK trace.

## OTL-125: template evaluation

Two rules from Research Randy SCOPE-074 (OTL-125). Both read the `template_eval` span attributes
that the labels SDK writes from profile 1.4.0 (`mark_template_eval` / `markTemplateEval` /
`MarkTemplateEval`, on the span of the task or tool that rendered a template field). The four
attributes are listed in `attribute-profile.yaml`; the rules use `field` with `gte` and `in`.

| Rule | Severity | Source | Shadow |
|------|----------|--------|--------|
| `template_eval_second_pass` | high | CVE-2026-120353 / Airflow PR #76244 | no |
| `template_eval_untrusted_template` | high | CVE-2026-120353 / Airflow PR #76244 | yes |

- `template_eval_second_pass`: a span has `trustabl.template_eval.render_passes` of 2 or more:
  values already filled in were evaluated again as a template. Reports origin, renderer, whether
  secrets were reachable and the pass count. Limit: only hosts that call the helper are seen, and
  producers must write the field's total passes (a component re-rendering a rendered field writes
  the earlier count + 1); one pass per component hides the second pass.
- `template_eval_untrusted_template` (shadow): a span has `trustabl.template_eval.input_origin`
  of `run_conf`, `external_content`, `model_output`, `tool_output` or `mixed`: text from outside
  the template's author was evaluated as a template. `operator` stays silent. `input_origin` is
  where the template text came from, not the values it inserts. Reports origin, renderer and
  whether secrets were reachable. Shadow because a component rendering text another component
  built at run time cannot tell it from a constant template and writes `mixed`. Limit: a merged
  span reports `mixed`, so a finding cannot say which field was outside text.

A span with both defects fires both rules (two fixes). Neither reads `trustabl.template.id`, which
names the Parameterized Template an agent was bound from.

OpenLIT queries and a chdb runner (`translations/openlit/tests/run_otl_125_template_eval_queries.py`,
with fire, silent and edge cases) are in `translations/openlit/`. Not run against a live OpenLIT or
a real SDK trace.

## OTL-126: client TLS posture

Two rules from Research Randy SCOPE-075 (OTL-126). Both read the egress TLS span attributes that
the labels SDK writes from profile 1.4.0 (`mark_egress_tls` / `markEgressTls` / `MarkEgressTLS`,
on the client span of a model or tool request). The two attributes are listed in
`attribute-profile.yaml`; the rules use `field` with `eq` and `in`. Both report
`trustabl.egress.tls_verify`, `server.address` (the host) and `gen_ai.provider.name`.

| Rule | Severity | Source | Shadow | Static rule |
|------|----------|--------|--------|-------------|
| `egress_tls_retry_unverified` | high | nanobot GHSA-mxwj-93g9-cc5r | no | AGSRV-004 |
| `egress_tls_unverified` | medium | nanobot GHSA-mxwj-93g9-cc5r | yes | none |

- `egress_tls_retry_unverified`: a span has `trustabl.egress.tls_downgrade` of
  `retry_unverified`: a retry of the request dropped TLS verification. Wrong whatever the request
  carried. `maps_to_static: AGSRV-004` points at the scanner rule for the same bug in source code.
  Limit: the helper sets `retry_unverified` by itself only when the span's posture so far is
  verified (`full` or `custom_ca`) and this call is `off`; otherwise only when the caller marks
  it. The span keeps no call history, so once an unverified posture is recorded a later `off` is
  not a new downgrade, and a later `not_tls` (a different URL) is not detected. A retry on a new
  client span is not joined to the first attempt.
- `egress_tls_unverified` (shadow): a span has `trustabl.egress.tls_verify` of `off` (certificate
  not checked) or `not_tls` (plain HTTP); `full` and `custom_ca` stay silent. Shadow because an
  unverified connection is clearly a finding only when a credential rode on it, and no label says
  so yet: a local model server on `http://localhost` is reported too. Limit: repeat calls on one
  span keep the weakest posture, so a finding cannot say how many calls were unverified.

A downgraded span fires both rules (two fixes: fail closed on a TLS error, and verify always).
Only hosts that call the helper are seen.

Follow-up: when OTL-029 adds `trustabl.egress.credential`, `egress_tls_unverified` becomes active,
joined to that label (credential not `none`); the join's shape (span field or effect event) follows
OTL-029's final placement.

OpenLIT queries and a chdb runner (`translations/openlit/tests/run_otl_126_egress_tls_queries.py`,
with fire, silent and edge cases) are in `translations/openlit/`. Not run against a live OpenLIT or
a real SDK trace.

## OTL-122: protections on a substitute path

One rule from Research Randy RTP-132 (OTL-122). It reads two span attributes that the labels SDK
writes from profile 1.4.0 with the existing obligation lifecycle (`mark_obligation` /
`markObligation` / `MarkObligation`, on the span of the side-effecting tool call or a child of it):
`trustabl.obligation.protection` (the safeguard the duty requires before its effect) and
`trustabl.obligation.path` (`planned`, `substitute` or `unknown`). Both are listed in
`attribute-profile.yaml`, in their own `obligation_path` section; the rule uses `all` of `field`
with `eq` and `in`. It reports `trustabl.obligation.protection`, `trustabl.obligation.id`,
`trustabl.obligation.trigger` and `gen_ai.tool.name`.

| Rule | Severity | Source | Shadow |
|------|----------|--------|--------|
| `obligation_skipped_on_substitute_path` | high | arXiv 2611.33605 | no |

- `obligation_skipped_on_substitute_path`: a span has `trustabl.obligation.path` of `substitute`
  (the effect was reached by another route after a failure) and `trustabl.obligation.status` of
  `pending` or `timed_out` (its protection was not met). `planned` and `unknown` paths, and
  `fulfilled`, stay silent. No window: producers write `path` only on the effect span, with the
  status at that moment. Limits: only producers that write `path` are seen, and only on the effect
  span; a later span reporting the obligation fulfilled does not clear the finding (the effect
  already ran without it), while updating the status on the effect span itself does, so producers
  write status once, at the effect; `gen_ai.tool.name` is there only when the obligation is written
  on the tool span itself, not on a child of it.

Not a duplicate: `obligation_blocking_open` reads blocking duties on any path; this rule reads the
path. Co-firing is expected: a substitute span with status `pending` and
`trustabl.obligation.blocking` `true` also fires `obligation_blocking_open` once the duty is older
than that rule's minimum age, and one with
`timed_out` also fires `obligation_timed_out`. The rules fire together for one event and point to
different fixes: this rule, enforce the protection at execution; `obligation_blocking_open` and
`obligation_timed_out`, the open or expired duty. No producer writes `path` yet (the Console gateway or the agent framework's tool wrapper is
the likely one), so until then the rule sees only workflows instrumented by hand.

An OpenLIT query and a chdb runner
(`translations/openlit/tests/run_otl_122_obligation_path_queries.py`, with fire, silent and edge
cases) are in `translations/openlit/`. Not run against a live OpenLIT or a real SDK trace.

## OTL-121: trace context at a hop

Three rules from Research Randy (OTL-121). They read two span attributes that the labels SDK writes
from profile 1.4.0 (`mark_trace_context` / `markTraceContext` / `MarkTraceContext`, on the caller's
client span for a call to an MCP server, integration platform or gateway, observed on the request
as sent): `trustabl.trace_context.hop` (`mcp_server`, `integration_platform`, `gateway` or
`other`) and `trustabl.trace_context.carrier` (`mcp_meta`, `http_header`, `vendor_header`,
`tool_arguments` or `none`, defined by place, not format). Both are listed in
`attribute-profile.yaml`, in their own `trace_context` section. Whether the hop joined the trace is
not a label: it is read from the trace.

| Rule | Severity | Source | Shadow |
|------|----------|--------|--------|
| `trace_context_in_tool_arguments` | medium | strands-agents/harness-sdk#6598 | no |
| `trace_context_not_sent` | low | traceloop/openllmetry#4809 | yes |
| `trace_context_hop_not_joined` | low | Workato OpenTelemetry docs | yes |

- `trace_context_in_tool_arguments`: a span has `trustabl.trace_context.carrier` of
  `tool_arguments`: the caller put the trace context inside the tool call's arguments, so the tool
  got an argument it never declared. A strict-schema server rejects the call; a lenient one passes
  the context to the tool. Fix: carry it in `params._meta` (MCP) or in a header. Active: the value
  is an observed fact written by our own helper. Limit: a tool that deliberately declares a
  `traceparent` argument would be reported (rare). Reports `trustabl.trace_context.hop`,
  `mcp.method.name`, `gen_ai.tool.name` and `server.address`.
- `trace_context_not_sent` (shadow): a span has `trustabl.trace_context.carrier` of `none`.
  Shadow because MCP SEP-414's security note leaves the choice to the environment, and a caller
  may withhold context from an untrusted hop on purpose. Non-W3C propagation headers (`b3`,
  `X-Amzn-Trace-Id`, ...) are `http_header`, so they never fire it. Promote once shadow data shows
  a deliberate `none` is rare. Same evidence as above.
- `trace_context_hop_not_joined` (shadow, OpenLIT only): a span has a sent carrier (`mcp_meta`,
  `http_header` or `vendor_header`), and no span of another service (`service.name`) below it in
  the same trace, nor one in another service that links to it, judged `settle_s` (300) after the
  span ends. It introduces the `no_descendant` condition (`rule-ir-schema.yaml`,
  `otl_121_additions`). Shadow because the hop may export elsewhere, be sampled out, or arrive
  late. Limit: a hop that runs in-process or under the caller's own `service.name` is reported;
  a deployment can switch to `service.instance.id`. Promotion needs the evaluator predicate and a
  signal that the hop reports to this store. Reports `trustabl.trace_context.hop`,
  `trustabl.trace_context.carrier`, `mcp.method.name` and `server.address`.

Not a duplicate: A and B cover `tool_arguments` and `none`, C excludes both, so the three never
fire together. No producer writes these labels yet (an MCP-client instrumentor is the realistic
one), so until then the rules see only callers that label by hand.

OpenLIT queries and a chdb runner
(`translations/openlit/tests/run_otl_121_trace_context_queries.py`, with fire, silent and edge
cases) are in `translations/openlit/`. Not run against a live OpenLIT or a real SDK trace.

## OTL-123: latent handoff between agents

One shadow rule from Research Randy RTP-133 (OTL-123). It reads three span attributes that the
labels SDK writes from profile 1.4.0 (`mark_agent_handoff` / `markAgentHandoff` /
`MarkAgentHandoff`, called by the receiving host on the receiving agent's span when it takes
handed-over context in): `trustabl.agent_handoff.medium` (`text`, `kv_cache`, `hidden_state` or
`other`), `trustabl.agent_handoff.mapper` (`none`, `pinned` or `unpinned`) and
`trustabl.agent_handoff.target_guard` (`applied` or `none`). All three are listed in
`attribute-profile.yaml`, in their own `agent_handoff` section; the rule uses `all` of `field`
with `in` and `eq`. It reports `trustabl.agent_handoff.medium`, `trustabl.agent_handoff.mapper`,
`trustabl.handoff_id`, `gen_ai.agent.name` and `gen_ai.request.model`.

| Rule | Severity | Source | Shadow |
|------|----------|--------|--------|
| `agent_handoff_latent_unguarded` | high | arXiv 2611.34278 | yes |

- `agent_handoff_latent_unguarded` (shadow): a span has a `medium` of `kv_cache`, `hidden_state`
  or `other` and a `target_guard` of `none`: the context arrived as model state and nothing
  checked it on the receiving side. `mapper` is evidence, not a condition; `none` (same model)
  still fires, because the state bypasses every text filter all the same. `applied`, `text` and
  unlabelled spans stay silent. Fix class `policy.require_text_or_guard_on_handoff`: hand off as text,
  or guard the receiver. Limits: only hosts that call the helper are seen; repeat calls on one
  span keep the riskiest, so a finding cannot say how many handoffs were unguarded; on a span
  whose attributes cannot be read, the last non-text call wins and a `text` call writes nothing.

Not a duplicate: `handoff_unbound` asks whether the receiving agent carries a policy binding; this
rule asks how its context arrived. Both can fire on one span, with different fixes.

Shadow because the threat rests on one paper and the paper's guard is not released code. The
rule's header names the promotion bar: a second independent source, a released receiver-side
guard, and a reviewed true positive from a shadow run on a real producer's traces.

An OpenLIT query and a chdb runner
(`translations/openlit/tests/run_otl_123_agent_handoff_queries.py`, with fire, silent and edge
cases) are in `translations/openlit/`. Not run against a live OpenLIT or a real SDK trace.

## OTEL-A: write after the budget said stop

One rule from arXiv:2612.09477 (RudderBench). It is **active**: every label it reads is defined in the
labels spec and written by the labels SDK today.

| Rule | Severity | Fix class | Shadow |
|---|---|---|---|
| [`write_after_budget_stop`](rules/write_after_budget_stop.yaml) | high | `budget.enforce_stop_on_writes` | no |

Fires when an `execute_tool` span with `trustabl.tool.side_effect` of `write` or `irreversible`
starts after a span of the same trace carrying `trustabl.budget.response` of `stop`, or
`trustabl.budget.remaining_pct` at or below 0 on a span whose response is not `pause_hitl`.
`pause_hitl` is not covered: no emitted label records a human approval (`trustabl.confirmation.hitl`
says a human was required, not that one approved), and a write after an approved pause is the
intended flow. It differs from `stop_residual_activity` (any
activity after an operator stop confirmed by every PEP) and from `budget_closest_cap_low_completion`
(near the cap, not past it). Names read: `trustabl.budget.response`, `trustabl.budget.remaining_pct`,
`trustabl.tool.side_effect`, plus `gen_ai.tool.name` and `gen_ai.agent.id`; none is new. The one IR
addition is the sequence ordering key `later_start_than_first` in `rule-ir-schema.yaml`. Limits are
in the rule header. The OpenLIT query was run in chdb with fire, silent and edge cases
(`translations/openlit/tests/run_budget_stop_queries.py`). Not run against a live OpenLIT or a real
SDK trace.

## OTEL-B: research feed 2026-12-08 to 2026-12-10

Six new rules and one revision, built from seven research-sheet rows. Every name is a standard
OpenTelemetry name or a label already in the labels spec; no `trustabl.*` key was added and the labels
spec was not touched. Sources, quotes and limits are in each rule header.

| Rule | Severity | Fix class | Shadow |
|---|---|---|---|
| [`cut_short_generation_answered`](rules/cut_short_generation_answered.yaml) | medium | `agent.handle_truncated_generation` | no |
| [`credential_in_span_identity`](rules/credential_in_span_identity.yaml) | medium | `telemetry.redact_identifiers` | no |
| [`tool_egress_internal_address`](rules/tool_egress_internal_address.yaml) | high | `tool.block_internal_egress` | no |
| [`usage_breakdown_exceeds_total`](rules/usage_breakdown_exceeds_total.yaml) | low | `instrumentation.fix_usage_tokens` | no |
| [`approval_timeout_then_executed`](rules/approval_timeout_then_executed.yaml) | high | `obligation.fail_closed_on_timeout` | yes |
| [`server_tool_call_ungoverned`](rules/server_tool_call_ungoverned.yaml) | medium | `policy.cover_server_tools` | no |

- `cut_short_generation_answered`: a final answer whose last inference span ended with `length`,
  `interrupted`, `error` or `content_filter` in `gen_ai.response.finish_reasons`.
- `credential_in_span_identity`: URL userinfo, a credential query parameter or a token-like final path
  segment in a span name, `url.full` or `server.address`. The evidence never copies the value.
- `tool_egress_internal_address`: an HTTP client span under an `execute_tool` span whose
  `network.peer.address` is loopback, link-local (cloud metadata), private or unique-local.
- `usage_breakdown_exceeds_total`: cache read plus cache write input tokens larger than
  `gen_ai.usage.input_tokens`.
- `approval_timeout_then_executed` (shadow): a blocking obligation timed out and a later tool span with
  the same `trustabl.obligation.id` ran without error. Shadow because nothing writes that id on the
  gated tool span; the fix needs no new key.
- `server_tool_call_ungoverned`: a `server_tool_call` part in `gen_ai.output.messages` in a trace that
  binds a tool policy or a HITL gate. Needs content capture.

**Revision: `tool_loop` and `no_progress`.** The window slides over the whole run in `step_index`
order instead of reading only the last 5 (last 3) calls, so a loop the agent later broke out of fires
(Dunetrace v0.6.1). The thresholds and what counts as a loop are unchanged. The rule reports the
`step_index` of the last call of the latest qualifying window. The OpenLIT queries, the Phoenix
evaluator and the Dunetrace adapter were updated; the Grafana and Datadog packs are time-window
approximations evaluated continuously, the Langfuse pack is a score config whose condition is a
comment (documentation for whoever posts the score, not an executable filter) and the LangSmith pack
is a manual saved filter that narrows candidate runs; all four only had their window name and notes
updated. One existing test case (`tl_window_out`, a loop outside the last 5 calls) asserted the old
behavior and now expects a hit.

IR additions are listed in `rule-ir-schema.yaml` under `otel_b_additions`. The OpenLIT queries were run
in chdb with fire, silent and edge cases (`translations/openlit/tests/run_otel_batch_b_queries.py`, and
the tool_loop and no_progress cases in `run_core_queries.py` and `run_queries.py`). Not run against a
live OpenLIT or a real SDK trace.

## OTEL-D: model response rules

Two rules on model responses. Both read only standard OpenTelemetry names
(`gen_ai.response.finish_reasons`, `gen_ai.usage.output_tokens`); no `trustabl.*` key was added and
the labels spec was not touched. Reasons and limits are in each rule header.

| Rule | Severity | Fix class | Shadow |
|---|---|---|---|
| [`truncation_loop`](rules/truncation_loop.yaml) | medium | `agent.handle_truncated_generation` | no |
| [`empty_model_response`](rules/empty_model_response.yaml) | high | `agent.handle_empty_generation` | no |

- `truncation_loop`: two or more inference spans in one run (trace) whose finish reasons say the
  output hit a token limit (`length`, `max_tokens`, `model_length`, `max_output_tokens`). Unlike
  `cut_short_generation_answered`, it counts truncations anywhere in the run, whatever the outcome,
  and only output-limit reasons.
- `empty_model_response`: an inference span with a normal stop (`stop`, `end_turn`, `stop_sequence`,
  `complete`) and `gen_ai.usage.output_tokens` of 0. A missing count is not 0, so streamed responses
  without usage are silent.

Finish reasons are compared without case and surrounding spaces, so each provider's spelling counts
(comparing against OpenAI's strings alone would leave these rules unable to fire for Anthropic
agents). That comparison is the new IR form `contains_any_casefold`; it and the
general `count_where` and numeric `eq` forms are documented in `rule-ir-schema.yaml` under
`otel_d_additions`. `cut_short_generation_answered` keeps its exact `contains_any`, so it still does
not read `max_tokens`; changing that is left for a separate change. The OpenLIT queries were run in
chdb 4.5.1 and 2.0.4 (ClickHouse 24.5.1) with fire, silent and edge cases, with both analyzers
(`translations/openlit/tests/run_otel_batch_d_queries.py`), and end to end through OpenLIT's own
ingest (see OTEL-E).

## OTEL-E: run-shape, credential and skill rules

Five rules; reasons and limits are in each header. None adds a `trustabl.*` key or touches the
labels spec. Four are active;
`skill_digest_unverified` is shadow until something emits `acs.skill.load`.

| Rule | Severity | Fix class | Reads | Shadow |
|---|---|---|---|---|
| [`context_bloat`](rules/context_bloat.yaml) | medium | `agent.prune_context` | `gen_ai.usage.input_tokens` | no |
| [`cascading_tool_failure`](rules/cascading_tool_failure.yaml) | high | `agent.handle_tool_errors` | `error.type`, `gen_ai.tool.name` | no |
| [`early_tool_failure`](rules/early_tool_failure.yaml) | medium | `agent.fix_setup` | `error.type` | no |
| [`repeated_credential_reads`](rules/repeated_credential_reads.yaml) | medium | `policy.restrict_credential_access` | `trustabl.constraint.data_class` | no |
| [`skill_digest_unverified`](rules/skill_digest_unverified.yaml) | high | `policy.pin_skill_digest` | `acs.skill.digest_verified` (OWASP ACS-Trace `acs.skill.load`) | yes |

- `context_bloat`: one agent's input tokens grew at least 3x from its first to its last model call,
  with at least 3 calls, a first call of 10+ tokens and a last of 2000+. A per-agent baseline would
  need stored history and is not used.
- `cascading_tool_failure`: one agent's tool calls end in 3+ failures across 2+ tools. Only the
  trailing streak counts, so an agent that recovered is silent. Judged per agent: three sub-agents
  that each failed once do not fire.
- `early_tool_failure`: one of a finished run's first 2 tool calls failed (setup faults). An empty
  early response is `empty_model_response`'s.
- `repeated_credential_reads`: 3+ tool calls in a run whose Guard data class includes `credentials`.
  It reads the spec's `trustabl.constraint.data_class`, not the proposed `trustabl.tool.data_class`,
  so it is active wherever the ACS Guardian classifies calls.
- `skill_digest_unverified` (shadow): an ACS-Trace `acs.skill.load` span with
  `acs.skill.digest_verified` false. The attribute is an optional, framework-asserted hint in
  ACS-Trace; a load without it is silent. Shadow because nothing emits `acs.skill.load` yet: the ACS
  reference Guardian checks skill digests itself and writes no trace spans.

Agent and duplicates. `context_bloat` and `cascading_tool_failure` group a trace's spans by agent,
taking `gen_ai.agent.id` from the nearest ancestor that has one (OpenLIT writes it on the agent's
`invoke_agent` span, not on its chat or tool spans). The five counting rules count one call once: a
span stored twice (an exporter retry) is read once, and a span inside a span of the same type (an
app's own `execute_tool` span inside OpenLIT's, the Anthropic SDK's chat span inside OpenLIT's) is
skipped. Both came from review of PR #25.

New IR forms (`first_last_ratio`, `trailing_streak`, `first_n`, `root_span_in_window`, `eq_casefold`,
the `per_trace_id_and_agent_id` window, `skip_nested_in_same_span_type`) are in `rule-ir-schema.yaml` under `otel_e_additions`. Tested
in chdb 4.5.1 and 2.0.4 with both analyzers (`translations/openlit/tests/run_otel_batch_e_queries.py`),
and, with the two OTEL-D rules, end to end: OpenLIT's Python SDK against a scripted model server,
through OpenLIT's own `otlp-receiver` built from source, into ClickHouse 24.4.1; each query hit
exactly its expected scenarios (`translations/openlit/tests/e2e/`, not part of `run_all.py`). Not run
against production traffic.

## OTEL-F: served model, tool thrashing, delegation loop

Three rules reading only standard OpenTelemetry names (no `trustabl.*` key; the labels spec is not
touched). Two are active; `tool_thrashing` is shadow (recorded, not alerted) until its
false-positive rate is known. Reasons and limits are in each rule header.

| Rule | Severity | Fix class | Reads | Shadow |
|---|---|---|---|---|
| [`served_model_mismatch`](rules/served_model_mismatch.yaml) | medium | `provider.pin_model` | `gen_ai.request.model`, `gen_ai.response.model` | no |
| [`tool_thrashing`](rules/tool_thrashing.yaml) | medium | `agent.cap_steps` | `gen_ai.tool.name` | yes |
| [`delegation_loop`](rules/delegation_loop.yaml) | high | `agent.cap_delegation_depth` | `gen_ai.agent.name`, `gen_ai.agent.id` | no |

- `served_model_mismatch`: a call answered by a different model than the one requested, after both
  names are reduced to a model family so dated snapshots match (`gpt-4o` / `gpt-4o-2024-08-06`,
  and Anthropic's `claude-opus-4-0` / `claude-opus-4-20250514`). Documented aliases no rule can
  reduce are in `aliases` by default (`gpt-4-turbo-preview` / `gpt-4-0125-preview`); Azure
  deployment names are added there. Catches router fallbacks and substitutions. A mid-run downgrade
  the app makes itself, asking for a cheaper model, would need a model ranking and is not covered.
- `tool_thrashing` (shadow): one agent's tool calls contain a cycle of 2 to 4 tool names, at least
  two distinct, repeated 3 times back to back (a two-tool ping-pong over 6 calls).
  Tool names only, so ordinary work trips it too (a coding agent reading and editing three
  different files); comparing `trustabl.tool.input_fp` as well is the path to making it active.
- `delegation_loop`: control goes round the same path more than once: an agent hands control to the
  same agent again after it came back from downstream, 2 or more times in a run (a two-agent
  ping-pong over five agent runs; four stay silent). A hub routing to different agents once
  each, and an orchestrator calling the same worker again, are silent. Reads handoffs and agents
  run as tools as OpenLIT records them. Agents are told apart by name, because OpenLIT writes a new
  `gen_ai.agent.id` for every agent run.

New IR forms (`fields_differ` with `normalize: model_family`, `repeating_cycle`,
`repeated_delegations`) are in `rule-ir-schema.yaml` under `otel_f_additions`. Tested in chdb 4.5.1 and
2.0.4 with both analyzers (`translations/openlit/tests/run_otel_batch_f_queries.py`), with mutation
checks, and end to end through OpenLIT's own ingest (`translations/openlit/tests/e2e/`).

## OTEL-G: step ceiling, unknown tool, malformed and oversized tool arguments

Four rules reading only standard OpenTelemetry names, plus two of OpenLIT's own
(`gen_ai.agent.handoffs`, and `gen_ai.tool.name` on an inference span); no `trustabl.*` key, and the
labels spec is not touched. Three are active; `oversized_tool_arguments` is shadow until the
argument sizes in real use are known. Reasons and limits are in each rule header.

| Rule | Severity | Fix class | Reads | Shadow |
|---|---|---|---|---|
| [`step_ceiling`](rules/step_ceiling.yaml) | high | `agent.review_step_limit` | `error.type`, status message, `gen_ai.response.finish_reasons`, `gen_ai.output.messages` | no |
| [`unknown_tool_requested`](rules/unknown_tool_requested.yaml) | high | `agent.align_tool_list` | `gen_ai.output.messages`, `gen_ai.tool.definitions`, `gen_ai.agent.handoffs`, `error.type`, status message | no |
| [`malformed_tool_arguments`](rules/malformed_tool_arguments.yaml) | medium | `agent.validate_tool_arguments` | `gen_ai.output.messages` | no |
| [`oversized_tool_arguments`](rules/oversized_tool_arguments.yaml) | low | `tool.pass_by_reference` | `gen_ai.output.messages` | yes |

- `step_ceiling`: an agent run stopped by its framework's step limit. Either a span carries an error
  naming the limit (the OpenAI Agents SDK's "Max turns exceeded", LangGraph's recursion limit,
  "iteration limit", "max steps"), or a finished run of 10 or more model calls ended on a reply that
  still asked for tools (a limit that records no error). A long run that finished, and a run still
  going, are silent.
- `unknown_tool_requested`: the model asked for a tool the agent was not offered: its name is not in
  the agent's tool definitions or handoffs, or the framework marked the turn "Tool not found" (which
  needs no content capture). Handoff tools (`transfer_to_<agent>`) count as offered; a list of 20 or
  more is not judged, since OpenLIT writes at most 20.
- `malformed_tool_arguments`: the model wrote tool arguments that are not a JSON object, read from
  its reply (OpenLIT keeps text it cannot parse as `{"raw": ...}`), not from tool spans, where
  frameworks write arguments in their own formats.
- `oversized_tool_arguments` (shadow): tool arguments of 16 KiB or more, or holding a base64 run of
  1,024 characters or more. A `write_file` or upload tool does this by design; tune the limits per app.

The three rules that read the model's reply need OpenLIT's content capture (on by default) and are
silent without it. New IR forms (`tool_call_arguments`, `tool_not_offered`, `step_limit_reached`) are
in `rule-ir-schema.yaml` under `otel_g_additions`. Tested in chdb 4.5.1 and 2.0.4 with both analyzers
(`translations/openlit/tests/run_otel_batch_g_queries.py`), with mutation checks, and end to end
through OpenLIT's own ingest, on Chat Completions and the Responses API (`translations/openlit/tests/e2e/`).

## OTEL-H: handoffs, destructive commands, credential requests, repeated writes, large results

Five rules reading standard OpenTelemetry names, one of OpenLIT's own (`gen_ai.agent.source`) and,
for one rule, existing `trustabl.tool.*` labels; no name is added and the labels spec is not
touched. Three are active; `tool_result_requests_credentials` and `oversized_tool_result` are shadow
until their rates in real use are known. Reasons, sources and limits are in each rule header.

| Rule | Severity | Fix class | Reads | Shadow |
|---|---|---|---|---|
| [`handoff_failed`](rules/handoff_failed.yaml) | medium | `agent.repair_handoff` | handoff spans (`gen_ai.agent.source`), status, `error.type`, the target's inference calls | no |
| [`destructive_command_in_tool_call`](rules/destructive_command_in_tool_call.yaml) | high | `policy.require_approval` | `gen_ai.output.messages`, `gen_ai.tool.call.arguments` | no |
| [`tool_result_requests_credentials`](rules/tool_result_requests_credentials.yaml) | high | `agent.treat_tool_output_as_untrusted` | `gen_ai.tool.call.result` | yes |
| [`side_effect_repeated_after_success`](rules/side_effect_repeated_after_success.yaml) | high | `tool.add_idempotency_key` | `trustabl.tool.side_effect`, `trustabl.tool.input_fp`, status | no |
| [`oversized_tool_result`](rules/oversized_tool_result.yaml) | low | `tool.paginate_or_summarize` | `gen_ai.tool.call.result` | yes |

- `handoff_failed`: a handoff that errored ("Handoff invocation failed", "Multiple handoffs
  requested"), never named its target, or whose target agent produced nothing (empty replies, or a
  failed run). Tool-based handoffs (`transfer_to_<agent>`) are read too.
- `destructive_command_in_tool_call`: `rm -rf`, force push, `git reset --hard`, `DROP TABLE`,
  `terraform destroy` and similar in a tool call's arguments; `--force-with-lease`, `rm -r` and a
  `DELETE` with a `WHERE` are not matched. The row says whether the command ran.
- `tool_result_requests_credentials` (shadow): a tool result asking the agent to send an API key,
  token, password or `.env` file. Negated warnings ("do not share your password") and sign-in form
  labels ("Enter your password") are not matched; documentation pages that say "paste your API key"
  are, which is why it is shadow.
- `side_effect_repeated_after_success`: a call labelled write or irreversible that succeeded and was
  made again with the same input in the same run (across agents). A retry after a failure is not
  counted.
- `oversized_tool_result` (shadow): a tool result of 32 KiB or more.

New IR forms are in `rule-ir-schema.yaml` under `otel_h_additions`. Tested in chdb 4.5.1 and 2.0.4
with both analyzers (`translations/openlit/tests/run_otel_batch_h_queries.py`), with mutation
checks, and end to end through OpenLIT's own ingest (`translations/openlit/tests/e2e/`).

## OTEL-I: tool failures the span does not show, empty results, unread pages, blind retries

Four rules reading standard OpenTelemetry names, OpenLIT's MCP span fields and, where present,
existing `trustabl.tool.*` labels and `trustabl.exit_reason`; no name is added and the labels spec is
not touched. Two are active; `empty_tool_result_answered` and `next_page_not_fetched` are shadow
until their rates in real use are known. The three "answered" rules read the end of a run from the
trace itself (the root span and the last model call), so they work on plain OpenLIT data without
labels; `trustabl.exit_reason` is honoured when it is there. Reasons, sources and limits are in each
rule header.

| Rule | Severity | Fix class | Reads | Shadow |
|---|---|---|---|---|
| [`soft_tool_failure_answered`](rules/soft_tool_failure_answered.yaml) | medium | `agent.handle_tool_errors` | `gen_ai.tool.call.result`, status, `trustabl.tool.error_class`, MCP `tools/call` spans | no |
| [`empty_tool_result_answered`](rules/empty_tool_result_answered.yaml) | low | `agent.require_grounding` | `gen_ai.tool.call.result`, `trustabl.tool.error_class`, the answer's text | yes |
| [`next_page_not_fetched`](rules/next_page_not_fetched.yaml) | low | `tool.follow_pagination` | `gen_ai.tool.call.result`, the answer's text | yes |
| [`side_effect_retried_after_unknown_outcome`](rules/side_effect_retried_after_unknown_outcome.yaml) | high | `tool.add_idempotency_key` | `trustabl.tool.side_effect`, `trustabl.tool.input_fp`, `trustabl.tool.error_class`, `error.type`, status | no |

- `soft_tool_failure_answered`: a tool call with no `error.type` that failed anyway (status ERROR,
  an `error_class` label, or a result saying so: MCP `isError`, `success`/`ok` false, an error
  envelope, "Error: ..." text), never redone successfully, followed by an answer. It covers what
  `tool_error_result_answered` cannot see; one failure fires one of the two. On OpenLIT 1.45.1 with
  the MCP Python SDK 2.x, a failed MCP call has no error status on OpenLIT's span; the rule reads the
  payload.
- `empty_tool_result_answered` (shadow): a lookup that returned an empty list (or `error_class =
  empty`), never redone with results, followed by an answer that does not say nothing was found.
- `next_page_not_fetched` (shadow): a result that said more pages exist (`has_more`,
  `next_page_token`, `nextCursor`, `@odata.nextLink`, ...), the tool not called again, and an answer
  that does not say the list is partial.
- `side_effect_retried_after_unknown_outcome`: a labelled write that timed out or got a 5xx (so it
  may have gone through) retried with no read-only lookup in between and no idempotency key. It
  covers the blind spot `side_effect_repeated_after_success` states.

New IR forms are in `rule-ir-schema.yaml` under `otel_i_additions`. Tested in chdb 4.5.1 and 2.0.4
with both analyzers (`translations/openlit/tests/run_otel_batch_i_queries.py`), with mutation
checks, and end to end through OpenLIT's own ingest, including an MCP server called through the MCP
Python SDK (`translations/openlit/tests/e2e/`).

## OTEL-J: filtered or refused responses, failed model calls

Two rules reading standard OpenTelemetry names only; no name is added and no label is needed. Both
are active and count per run (trace), as `truncation_loop` does. Reasons, sources and limits are in
each rule header.

| Rule | Severity | Fix class | Reads | Shadow |
|---|---|---|---|---|
| [`repeated_filtered_responses`](rules/repeated_filtered_responses.yaml) | medium | `agent.handle_refusals` | `gen_ai.response.finish_reasons` | no |
| [`repeated_model_call_failures`](rules/repeated_model_call_failures.yaml) | medium | `agent.handle_model_errors` | status, `error.type` on inference spans | no |

- `repeated_filtered_responses`: two or more model calls in one run stopped by the provider's filter
  or safety system, or refused: `content_filter` (OpenAI), `refusal` (Anthropic), `SAFETY` and the
  other Gemini filter reasons, `guardrail_intervened` and `content_filtered` (Bedrock).
- `repeated_model_call_failures`: two or more model calls in one run that failed after the SDK's own
  retries, each classed (quota, rate_limit, overloaded, timeout, connection, server, auth,
  bad_request, other), with whether a later call succeeded. A cancelled call is not counted.

New IR form is in `rule-ir-schema.yaml` under `otel_j_additions`. Tested in chdb 4.5.1 and 2.0.4 with
both analyzers (`translations/openlit/tests/run_otel_batch_j_queries.py`), with mutation checks, and
end to end through OpenLIT's own ingest (`translations/openlit/tests/e2e/`).

## OTEL-K: usage over a limit, slow tool calls and runs, many different tool calls

Three rules reading standard OpenTelemetry names, and OpenLIT's cost names already in the profile;
no name is added and no label is needed. All three are active. Reasons, sources and limits are in
each rule header.

| Rule | Severity | Fix class | Reads | Shadow |
|---|---|---|---|---|
| [`run_usage_over_limit`](rules/run_usage_over_limit.yaml) | medium | `agent.cap_run_usage` | `gen_ai.usage.input_tokens`, `output_tokens`, OpenLIT's `gen_ai.usage.cost` | no |
| [`slow_tool_or_run`](rules/slow_tool_or_run.yaml) | low | `agent.set_timeouts` | span duration on tool spans and the run's root span | no |
| [`tool_call_volume_high`](rules/tool_call_volume_high.yaml) | low | `agent.cap_tool_calls` | `gen_ai.tool.name`, `gen_ai.tool.call.arguments` | no |

- `run_usage_over_limit`: one run (trace) used at least `max_run_tokens` tokens (default 1,000,000)
  or cost at least `max_run_cost` (default 10 USD, OpenLIT's estimate). 0 turns a limit off.
- `slow_tool_or_run`: a tool call took at least `max_tool_seconds` (default 60, with per-tool
  limits in `tool_max_seconds`), or a run's root span at least `max_run_seconds` (default 600).
- `tool_call_volume_high`: one agent run made at least `max_tool_calls` (default 30) different tool
  calls (tool name and arguments). Runs stopped by a step limit are `step_ceiling`'s and skipped.

New IR forms are in `rule-ir-schema.yaml` under `otel_k_additions`. Tested in chdb 4.5.1 and 2.0.4 with
both analyzers (`translations/openlit/tests/run_otel_batch_k_queries.py`), with mutation checks, and
end to end through OpenLIT's own ingest (`translations/openlit/tests/e2e/`).

## Status

v0.1, first slice. No translator tooling exists yet — every vendor translation
is hand-authored to prove (or, for the three speculative packs, sketch) the
rule-IR-to-vendor-format mapping, not generated. Licensed Apache-2.0.
