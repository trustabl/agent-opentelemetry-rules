#!/usr/bin/env python3
"""Run the nine batch D OpenLIT queries (Agentic Identity, Compositional Risk / Admitter,
Collaboration Contracts, Intent Extractors) against synthetic spans: cases that must fire and
cases that must stay silent. Uses chdb (embedded ClickHouse) with the table layout of the
OpenTelemetry ClickHouse Exporter (the one OpenLIT writes to).

  python3 translations/openlit/tests/run_feature_d_queries.py   # needs: pip install chdb
Exit 0 when every case behaves, 1 otherwise.

Every group of spans uses its own ids, so one table holds all cases. Offsets are seconds before now.
"""
import json
import sys
from pathlib import Path

from chdb import session

HERE = Path(__file__).resolve().parent.parent

DDL = """
CREATE TABLE otel.otel_traces (
  Timestamp DateTime64(9) CODEC(Delta, ZSTD(1)),
  TraceId String, SpanId String, ParentSpanId String, TraceState String,
  SpanName LowCardinality(String), SpanKind LowCardinality(String),
  ServiceName LowCardinality(String),
  ResourceAttributes Map(LowCardinality(String), String),
  ScopeName String, ScopeVersion String,
  SpanAttributes Map(LowCardinality(String), String),
  Duration Int64, StatusCode LowCardinality(String), StatusMessage String
) ENGINE = MergeTree ORDER BY (ServiceName, SpanName, toDateTime(Timestamp))
"""

rows = []  # (span name, seconds ago, trace id, attributes)


def span(name, ago_s, attrs, trace=""):
    rows.append((name, ago_s, trace, attrs))


T = "trustabl"  # prefix kept apart so the name check sees only complete names


def attrs(agent, **kw):
    a = {"gen_ai.agent.id": agent} if agent else {}
    a.update({f"{T}.{k.replace('__', '.')}": v for k, v in kw.items()})
    return a


# ---- identity_child_wider_than_parent: key is the agent id
span("s", 600, attrs("ch_fire", identity__child_within_parent="false",
                     identity__binding_kind="okta_user"))                       # fires
span("s", 600, attrs("ch_ok", identity__child_within_parent="true"))            # silent
span("s", 600, attrs("ch_none", identity__delegator_id="00u1"))                 # silent: no label
span("s", 90000, attrs("ch_old", identity__child_within_parent="false"))        # silent: too old

# ---- identity_mismatch_or_stale_in_production (shadow): key is the agent id
stage = "company_policy.stage"
span("s", 600, {"gen_ai.agent.id": "id_stale", f"{T}.identity.debt_code": "IDENTITY_STALE",
                f"{T}.{stage}": "production"})                                  # fires
span("s", 600, {"gen_ai.agent.id": "id_neq", f"{T}.identity.debt_code": "IDENTITY_NEQ_RUNTIME",
                f"{T}.{stage}": "production"})                                  # fires
span("s", 600, {"gen_ai.agent.id": "id_dev", f"{T}.identity.debt_code": "IDENTITY_STALE",
                f"{T}.{stage}": "development"})                                 # silent: not prod
span("s", 600, {"gen_ai.agent.id": "id_unknown", f"{T}.identity.debt_code": "CEILING_UNKNOWN",
                f"{T}.{stage}": "production"})                                  # silent: other code
span("s", 600, attrs("id_nostage", identity__debt_code="IDENTITY_STALE"))       # silent: no stage
span("s", 600, {"gen_ai.agent.id": "id_split", f"{T}.{stage}": "production"})
span("s", 500, attrs("id_split", identity__debt_code="IDENTITY_STALE"))         # silent: other span

# ---- composition_emergent_enablement_refused: key is (agent id, reason)
span("s", 600, attrs("em_fire", admit__verdict="deny",
                     admit__expansion_reason="joint_capability_crm_to_email"))  # fires
span("s", 600, attrs("em_other_reason", admit__verdict="deny",
                     admit__expansion_reason="band_elevated"))                  # silent: no prefix
span("s", 600, attrs("em_allow", admit__verdict="allow",
                     admit__expansion_reason="joint_capability_x"))             # silent: not deny
span("s", 600, attrs("em_escalate", admit__verdict="escalate",
                     admit__expansion_reason="joint_capability_x"))             # silent
span("s", 600, attrs("em_noreason", admit__verdict="deny"))                     # silent: no reason
span("s", 90000, attrs("em_old", admit__verdict="deny",
                       admit__expansion_reason="joint_capability_old"))         # silent: too old

# ---- composition_ceiling_probe: key is (agent id, pattern)
span("s", 600, attrs("pr_ceiling", probe__pattern="ceiling_probe", session__band="elevated"))
span("s", 600, attrs("pr_dist", probe__pattern="distributed_probe"))
span("s", 600, attrs("pr_other", probe__pattern="not_a_pattern"))               # silent
span("s", 600, attrs("pr_none", session__band="baseline"))                      # silent

# ---- composition_dspm_residual_deny: key is the trace id
span("dspm", 600, attrs("ds_a", dspm__residual_verdict="deny"), trace="tr_fire")
span("admit", 610, attrs("ds_a", admit__verdict="allow"), trace="tr_fire")      # fires
span("dspm", 600, attrs("ds_b", dspm__residual_verdict="deny"), trace="tr_oblig")
span("admit", 610, attrs("ds_b", admit__verdict="allow_obligations"), trace="tr_oblig")  # fires
span("dspm", 600, attrs("ds_c", dspm__residual_verdict="deny"), trace="tr_denied")
span("admit", 610, attrs("ds_c", admit__verdict="deny"), trace="tr_denied")     # silent: not allowed
span("dspm", 600, attrs("ds_d", dspm__residual_verdict="deny"), trace="tr_noadmit")  # silent
span("dspm", 600, attrs("ds_e", dspm__residual_verdict="abstain"), trace="tr_abstain")
span("admit", 610, attrs("ds_e", admit__verdict="allow"), trace="tr_abstain")   # silent: abstain
span("admit", 610, attrs("ds_f", admit__verdict="allow"), trace="tr_allowonly") # silent
span("dspm", 600, attrs("ds_g", dspm__residual_verdict="deny"), trace="tr_othertrace")
span("admit", 610, attrs("ds_g", admit__verdict="allow"), trace="tr_elsewhere") # silent: other trace

# ---- collab_data_class_violation (shadow): key is (collab contract, class)
span("s", 600, attrs("dc_a", collab__contract_id="cc_fire", message_type="WorkPacket",
                     data_class="structured_artifact"))
span("s", 600, attrs("dc_b", collab__contract_id="cc_ok", message_type="WorkPacket",
                     data_class="insight"))
span("s", 600, attrs("dc_c", collab__contract_id="cc_assign", message_type="TaskAssign",
                     data_class="structured_artifact"))

# ---- collab_subagent_exceeds_parent (shadow): key is the agent id
span("s", 600, attrs("sa_fire", subagent="true", collab__contract_id="cc_child",
                     collab__parent_contract_id="cc_parent"))
span("s", 600, attrs("sa_plain", collab__contract_id="cc_top"))

# ---- intent_observed_only_allow (shadow): key is (trace, intent rule)
span("pep", 600, attrs("oa_a", intent__rule_id="r-017", intent__rule_source="observed",
                       decision="allow"), trace="oa_fire")                      # fires
span("pep", 600, attrs("oa_b", intent__rule_id="r-017", intent__rule_source="observed",
                       decision="allow"), trace="oa_higher")
span("pep", 590, attrs("oa_b", intent__rule_id="r-017", intent__rule_source="owner"),
     trace="oa_higher")                                                         # silent: owner
span("pep", 600, attrs("oa_c", intent__rule_id="r-018", intent__rule_source="observed",
                       decision="deny"), trace="oa_deny")                       # silent: not allow
span("pep", 600, attrs("oa_d", intent__rule_id="r-019", intent__rule_source="observed"),
     trace="oa_nodecision")                                                     # silent: no decision
span("pep", 600, attrs("oa_e", intent__rule_id="r-020", intent__rule_source="config",
                       decision="allow"), trace="oa_config")                    # silent: config
span("pep", 600, attrs("oa_f", intent__rule_id="r-021", intent__rule_source="observed",
                       decision="allow"), trace="oa_otherrule")
span("pep", 590, attrs("oa_f", intent__rule_id="r-022", intent__rule_source="owner"),
     trace="oa_otherrule")                                                      # fires: other rule

# ---- intent_missing_task_profile (shadow): key is the agent id
span("s", 600, attrs("tp_gp_missing"))
span("s", 600, attrs("tp_gp_has", task_profile="repo-work@2"))
span("s", 500, attrs("tp_gp_late", task_profile="repo-work@2"))
span("s", 600, attrs("tp_gp_late"))
span("s", 600, attrs("tp_specific"))                                            # not general-purpose

CASES = {  # query file -> (column, ids that must fire). Shadow stand-ins are empty by default.
    "identity_child_wider_than_parent": ("agent_id", {"ch_fire"}),
    "identity_mismatch_or_stale_in_production": ("agent_id", {"id_stale", "id_neq"}),
    "composition_emergent_enablement_refused": ("agent_id", {"em_fire"}),
    "composition_ceiling_probe": ("agent_id", {"pr_ceiling", "pr_dist"}),
    "composition_dspm_residual_deny": ("trace_id", {"tr_fire", "tr_oblig"}),
    "collab_data_class_violation": ("contract_id", set()),
    "collab_subagent_exceeds_parent": ("agent_id", set()),
    # Shadow because nothing emits trustabl.decision; the synthetic spans supply it, so the query
    # logic is tested as if a producer existed. Without the decision label it returns nothing.
    "intent_observed_only_allow": ("trace_id", {"oa_fire", "oa_otherrule"}),
    "intent_missing_task_profile": ("agent_id", set()),
}
EXACT = {
    "composition_emergent_enablement_refused": lambda r: {
        (x["agent_id"], x["expansion_reason"]) for x in r} == {
        ("em_fire", "joint_capability_crm_to_email")},
    "composition_ceiling_probe": lambda r: {(x["agent_id"], x["pattern"]) for x in r} == {
        ("pr_ceiling", "ceiling_probe"), ("pr_dist", "distributed_probe")},
    "identity_child_wider_than_parent": lambda r: r[0]["binding_kind"] == "okta_user",
}


def run(s, name, sql=None):
    sql = sql or (HERE / f"{name}.sql").read_text()
    out = s.query(sql, "JSONEachRow").bytes().decode().strip().splitlines()
    return [json.loads(line) for line in out]


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    for i, (name, ago, trace, a) in enumerate(rows):
        m = "map(" + ",".join(f"'{k}','{v}'" for k, v in a.items()) + ")"
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, "
            f"SpanAttributes) VALUES (now64(9) - toIntervalSecond({ago}), '{trace}', 's{i}', '', "
            f"'{name}', {m})"
        )
    bad = 0
    for rule, (col, want) in CASES.items():
        out = run(s, rule)
        got = {r[col] for r in out}
        ok = got == want and (rule not in EXACT or EXACT[rule](out))
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {rule}: fired {sorted(got)}, expected {sorted(want)}")
        if not ok:
            print("   rows:", out)

    def variant(name, old, new, col, want):
        nonlocal bad
        sql = (HERE / f"{name}.sql").read_text()
        assert old in sql, f"{name}: {old!r} not in the WITH line"
        got = {r[col] for r in run(s, name, sql.replace(old, new, 1))}
        ok = got == want
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name} with {new.strip()}: {sorted(got)}")

    variant("composition_emergent_enablement_refused", "'joint_capability_'  AS reason_prefix",
            "'band_'  AS reason_prefix", "agent_id", {"em_other_reason"})
    variant("collab_data_class_violation", "CAST([], 'Array(String)') AS denied_data_classes",
            "['structured_artifact'] AS denied_data_classes", "contract_id", {"cc_fire"})
    variant("collab_subagent_exceeds_parent", "0     AS exceeds_parent_signal",
            "1     AS exceeds_parent_signal", "agent_id", {"sa_fire"})
    variant("intent_missing_task_profile", "CAST([], 'Array(String)') AS general_purpose_agents",
            "['tp_gp_missing','tp_gp_has','tp_gp_late'] AS general_purpose_agents",
            "agent_id", {"tp_gp_missing"})
    # With no decision label anywhere (what production looks like today) the query is silent.
    sql = (HERE / "intent_observed_only_allow.sql").read_text()
    sql = sql.replace("SpanAttributes['trustabl.decision'] = 'allow'",
                      "SpanAttributes['absent.decision'] = 'allow'")
    got = run(s, "x", sql)
    ok = got == []
    bad += not ok
    print(f"{'PASS' if ok else 'FAIL'} intent_observed_only_allow without a decision label: {got}")
    sys.exit(1 if bad else 0)


main()
