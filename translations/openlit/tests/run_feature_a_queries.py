#!/usr/bin/env python3
"""Run the seven batch A OpenLIT queries (Graduated Containment, Sandbox Policy Assurance,
Contract-Drift, Fleet Watch) against synthetic spans: cases that must fire and cases that must
stay silent. Uses chdb (embedded ClickHouse) with the table layout of the OpenTelemetry
ClickHouse Exporter (the one OpenLIT writes to).

  python3 translations/openlit/tests/run_feature_a_queries.py   # needs: pip install chdb
Exit 0 when every case behaves, 1 otherwise.

Every group of spans uses its own agent or incident id, so one table holds all cases and each query
is judged on exactly the ids it must (or must not) report. Offsets are seconds before now. The
default lookback is 86400 s, so a span 200000 s old is outside it.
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

PREFIX = "trustabl."  # kept apart so the name check sees only complete names
OLD = 200000  # outside the 24 h lookback
TIP_A, TIP_B, TIP_C = "a" * 64, "b" * 64, "c" * 64

rows = []


def span(name, ago_s, attrs):
    rows.append((name, ago_s, attrs))


def agent(a, ago_s, **labels):
    """A span of agent a carrying the given labels (dots written as double underscores)."""
    attrs = {"gen_ai.agent.id": a}
    for k, v in labels.items():
        attrs[PREFIX + k.replace("__", ".")] = v
    span("agent_span", ago_s, attrs)


def incident(i, ago_s, **labels):
    attrs = {PREFIX + "fleet.incident_id": i}
    for k, v in labels.items():
        attrs[PREFIX + "fleet." + k] = v
    span("fleet_incident", ago_s, attrs)


# ---- containment_hook_disabled: key is the agent id
agent("hk_fire", 600, hook__status="disabled")                                   # fires: constrain
agent("hk_fire", 500, containment_level="constrain")
agent("hk_isolate", 600, hook__status="disabled", containment_level="isolate")   # fires: one span
agent("hk_graduate", 600, hook__status="disabled", containment_level="graduate")  # fires
agent("hk_discover", 600, hook__status="disabled", containment_level="discover")  # silent: discover
agent("hk_enabled", 600, hook__status="enabled", containment_level="constrain")  # silent: enabled
agent("hk_reenabled", 900, hook__status="disabled", containment_level="constrain")
agent("hk_reenabled", 300, hook__status="enabled")                               # silent: latest
agent("hk_no_level", 600, hook__status="disabled")                               # silent: no level
agent("hk_no_hook", 600, containment_level="constrain")                          # silent: no hook
agent("hk_moved", 900, hook__status="disabled", containment_level="constrain")
agent("hk_moved", 300, containment_level="discover")                             # silent: latest
agent("hk_old", OLD, hook__status="disabled", containment_level="constrain")     # silent: lookback
span("agent_span", 600, {"trustabl.hook.status": "disabled",
                         "trustabl.containment_level": "constrain"})              # silent: no agent id

# ---- containment_goal_blocked: key is the agent id
agent("gb_fire", 600, goal_blocked="true")                                       # fires
agent("gb_two", 900, goal_blocked="true")                                        # fires, 2 spans
agent("gb_two", 300, goal_blocked="true")
agent("gb_false", 600, goal_blocked="false")                                     # silent
agent("gb_none", 600, containment_level="constrain")                             # silent
agent("gb_old", OLD, goal_blocked="true")                                        # silent: lookback

# ---- sandbox_tip_hash_mismatch: key is the agent id
agent("tm_fire", 600, sandbox__tip_hash=TIP_A)                                   # fires: 600 s
agent("tm_fire", 600, sandbox__loaded_hash=TIP_B)
agent("tm_same_span", 400, sandbox__tip_hash=TIP_A, sandbox__loaded_hash=TIP_B)  # fires: one span
agent("tm_equal", 600, sandbox__tip_hash=TIP_A, sandbox__loaded_hash=TIP_A)      # silent
agent("tm_rollout", 500, sandbox__loaded_hash=TIP_A)
agent("tm_rollout", 10, sandbox__tip_hash=TIP_B)                                 # silent: 10 s < 60
agent("tm_rolled_out", 500, sandbox__tip_hash=TIP_A, sandbox__loaded_hash=TIP_A)
agent("tm_rolled_out", 300, sandbox__tip_hash=TIP_B)
agent("tm_rolled_out", 5, sandbox__loaded_hash=TIP_B)                            # silent: latest equal
agent("tm_only_tip", 600, sandbox__tip_hash=TIP_A)                               # silent
agent("tm_only_loaded", 600, sandbox__loaded_hash=TIP_A)                         # silent
agent("tm_stale", 500, sandbox__loaded_hash=TIP_A)
agent("tm_stale", 100, sandbox__tip_hash=TIP_B)                                  # fires: 100 s > 60
agent("tm_bad_load", 3000, sandbox__tip_hash=TIP_A)
agent("tm_bad_load", 300, sandbox__loaded_hash=TIP_C)                            # fires: 300 s
agent("tm_old", OLD, sandbox__tip_hash=TIP_A, sandbox__loaded_hash=TIP_B)        # silent: lookback

# ---- sandbox_prover_counterexample (shadow): key is the agent id
agent("pv_fire", 600, sandbox__prover_result="sat", sandbox__proof_result="fail")  # fires
agent("pv_two", 900, sandbox__prover_result="sat")                               # fires, 2 spans
agent("pv_two", 300, sandbox__prover_result="sat")
agent("pv_unsat", 600, sandbox__prover_result="unsat")                           # silent
agent("pv_unknown", 600, sandbox__prover_result="unknown")                       # silent
agent("pv_disabled", 600, sandbox__prover_result="disabled")                     # silent
agent("pv_old", OLD, sandbox__prover_result="sat")                               # silent: lookback

# ---- drift_detected: key is the agent id
agent("dr_fire", 600, drift__detected="true", drift__pep="openshell")            # fires
agent("dr_two_pep", 600, drift__detected="true", drift__pep="openshell")         # fires twice
agent("dr_two_pep", 300, drift__detected="true", drift__pep="gateway")
agent("dr_nopep", 600, drift__detected="true")                                   # fires, pep ''
agent("dr_flags", 600, drift__detected="true", drift__pep="mxc", drift__goal="true",
      drift__ceiling_narrowed="true")                                            # fires, flags seen
agent("dr_false", 600, drift__detected="false", drift__pep="openshell")          # silent
agent("dr_goal_only", 600, drift__goal="true")                                   # silent: not contract
agent("dr_old", OLD, drift__detected="true", drift__pep="opa")                   # silent: lookback

# ---- fleet_also_exposed (shadow): key is the incident id
incident("fe_fire", 600, also_exposed="3", top_correlation="file:3fa9c2", correlation_rank="1")  # fires
incident("fe_zero", 600, also_exposed="0")                                       # silent
incident("fe_dropped", 600, also_exposed="3")
incident("fe_dropped", 300, also_exposed="0")                                    # silent: latest 0
incident("fe_grew", 600, also_exposed="0")
incident("fe_grew", 300, also_exposed="5")                                       # fires: latest 5
incident("fe_old", OLD, also_exposed="4")                                        # silent: lookback
span("fleet_incident", 600, {"trustabl.fleet.also_exposed": "4"})                # silent: no id

# ---- fleet_blacklist_active: key is the incident id
incident("bl_fire", 600, blacklist_active="true", top_correlation="host:h_01")   # fires
incident("bl_lifted", 600, blacklist_active="true")
incident("bl_lifted", 300, blacklist_active="false")                             # silent: lifted
incident("bl_false", 600, blacklist_active="false")                              # silent
incident("bl_relisted", 900, blacklist_active="false")
incident("bl_relisted", 300, blacklist_active="true")                            # fires: latest true
incident("bl_other_label", 600, top_correlation="host:h_02")                    # silent: no flag
incident("bl_old", OLD, blacklist_active="true")                                 # silent: lookback

CASES = {  # query file -> (column, ids that must fire)
    "containment_hook_disabled": ("agent_id", {"hk_fire", "hk_isolate", "hk_graduate"}),
    "containment_goal_blocked": ("agent_id", {"gb_fire", "gb_two"}),
    "sandbox_tip_hash_mismatch": ("agent_id", {"tm_fire", "tm_same_span", "tm_stale", "tm_bad_load"}),
    "sandbox_prover_counterexample": ("agent_id", {"pv_fire", "pv_two"}),
    "drift_detected": ("agent_id", {"dr_fire", "dr_two_pep", "dr_nopep", "dr_flags"}),
    "fleet_also_exposed": ("incident_id", {"fe_fire", "fe_grew"}),
    "fleet_blacklist_active": ("incident_id", {"bl_fire", "bl_relisted"}),
}
# Finer checks than "which id": the exact rows a query returns.
EXACT = {
    "containment_hook_disabled": lambda r: {(x["agent_id"], x["hook_status"], x["containment_level"])
                                            for x in r} ==
    {("hk_fire", "disabled", "constrain"), ("hk_isolate", "disabled", "isolate"),
     ("hk_graduate", "disabled", "graduate")},
    "containment_goal_blocked": lambda r: {(x["agent_id"], int(x["blocked_spans"])) for x in r} ==
    {("gb_fire", 1), ("gb_two", 2)},
    "sandbox_tip_hash_mismatch": lambda r: {(x["agent_id"], x["tip_hash"][0], x["loaded_hash"][0])
                                            for x in r} ==
    {("tm_fire", "a", "b"), ("tm_same_span", "a", "b"), ("tm_stale", "b", "a"),
     ("tm_bad_load", "a", "c")},
    "sandbox_prover_counterexample": lambda r: {(x["agent_id"], int(x["sat_spans"])) for x in r} ==
    {("pv_fire", 1), ("pv_two", 2)},
    "drift_detected": lambda r: {(x["agent_id"], x["drift_pep"]) for x in r} ==
    {("dr_fire", "openshell"), ("dr_two_pep", "openshell"), ("dr_two_pep", "gateway"),
     ("dr_nopep", ""), ("dr_flags", "mxc")},
    "fleet_also_exposed": lambda r: {(x["incident_id"], int(x["also_exposed"])) for x in r} ==
    {("fe_fire", 3), ("fe_grew", 5)},
    "fleet_blacklist_active": lambda r: {x["incident_id"] for x in r} == {"bl_fire", "bl_relisted"},
}


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    for i, (name, ago, attrs) in enumerate(rows):
        m = "map(" + ",".join(f"'{k}','{v}'" for k, v in attrs.items()) + ")"
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, "
            f"SpanAttributes) VALUES (now64(9) - toIntervalSecond({ago}), 't{i}', 's{i}', '', "
            f"'{name}', {m})"
        )
    bad = 0
    for rule, (col, want) in CASES.items():
        sql = (HERE / f"{rule}.sql").read_text()
        out = s.query(sql, "JSONEachRow").bytes().decode().strip().splitlines()
        rows_out = [json.loads(line) for line in out]
        got = {r[col] for r in rows_out}
        ok = got == want and EXACT[rule](rows_out)
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {rule}: fired {sorted(got)}, expected {sorted(want)}")
        if not ok:
            print("   rows:", rows_out)
    sys.exit(1 if bad else 0)


main()
