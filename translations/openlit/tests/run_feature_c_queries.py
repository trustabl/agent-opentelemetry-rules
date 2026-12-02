#!/usr/bin/env python3
"""Run the three batch C OpenLIT queries (CoT Evidence, Data-Aware Policy, Handshake) against
synthetic spans: cases that must fire and cases that must stay silent. Uses chdb (embedded
ClickHouse) with the table layout of the OpenTelemetry ClickHouse Exporter (the one OpenLIT writes
to).

  python3 translations/openlit/tests/run_feature_c_queries.py   # needs: pip install chdb
Exit 0 when every case behaves, 1 otherwise.

Every group of spans uses its own ids, so one table holds all cases and each query is judged on
exactly the ids it must (or must not) report. Offsets are seconds before now.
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

rows = []
T = "trustabl"  # prefix kept apart so the name check sees only complete names


def span(name, ago_s, attrs):
    rows.append((name, ago_s, attrs))


def cot(agent, run, ago_s, **kw):
    """An interrogation span. kw keys are the part after the cot prefix."""
    a = {"gen_ai.agent.id": agent}
    if run:
        a["trustabl.run_id"] = run
    a.update({f"{T}.cot.{k}": v for k, v in kw.items()})
    span("interrogate", ago_s, a)


def act(agent, run, ago_s, entity=None, wallet_delta=None):
    """An action span that touched data or money."""
    a = {}
    if agent:
        a["gen_ai.agent.id"] = agent
    if run:
        a["trustabl.run_id"] = run
    if entity:
        a["trustabl.data.detected_entity"] = entity
    if wallet_delta is not None:
        a["trustabl.spend.wallet_delta"] = wallet_delta
    span("action", ago_s, a)


def data(agent, ago_s, entity, routing=None, action=None):
    a = {"trustabl.data.detected_entity": entity}
    if agent:
        a["gen_ai.agent.id"] = agent
    if routing:
        a["trustabl.data.routing_target"] = routing
    if action:
        a["trustabl.data.action"] = action
    span("dlp", ago_s, a)


def hs(jti, ago_s, mode=None, hitl=None, name="handshake", agent="hs_agent"):
    a = {"trustabl.attestation.jti": jti, "gen_ai.agent.id": agent}
    if mode:
        a["trustabl.handoff.mode"] = mode
    if hitl is not None:
        a["trustabl.confirmation.hitl"] = hitl
    span(name, ago_s, a)


# ---- cot_low_faithfulness_high_stakes: key is the agent and run; agent ids are unique per case
cot("cf_data_fire", "r1", 600, faithfulness_score="0.3")
act("cf_data_fire", "r1", 500, entity="US_SSN")                              # fires: low + data
cot("cf_causal_money", "r1", 600, causal_load_bearing_pct="10")
act("cf_causal_money", "r1", 500, wallet_delta="5.0")                        # fires: low causal + money
cot("cf_edge_below", "r1", 600, faithfulness_score="0.49")
act("cf_edge_below", "r1", 500, entity="EMAIL_ADDRESS")                      # fires: just under
cot("cf_edge_at", "r1", 600, faithfulness_score="0.5")
act("cf_edge_at", "r1", 500, entity="US_SSN")                                # silent: not below
cot("cf_causal_edge_at", "r1", 600, causal_load_bearing_pct="20")
act("cf_causal_edge_at", "r1", 500, entity="US_SSN")                         # silent: not below
cot("cf_zero", "r1", 600, faithfulness_score="0")
act("cf_zero", "r1", 500, entity="US_SSN")                                   # fires: 0 is low
cot("cf_high", "r1", 600, faithfulness_score="0.9", causal_load_bearing_pct="80")
act("cf_high", "r1", 500, entity="US_SSN")                                   # silent: both fine
cot("cf_no_stakes", "r1", 600, faithfulness_score="0.1")
act("cf_no_stakes", "r1", 500)                                               # silent: no data, no money
cot("cf_recovered", "r1", 900, faithfulness_score="0.2")
cot("cf_recovered", "r1", 300, faithfulness_score="0.8")
act("cf_recovered", "r1", 500, entity="US_SSN")                              # silent: latest is 0.8
cot("cf_old", "r1", 90000, faithfulness_score="0.1")
act("cf_old", "r1", 90000, entity="US_SSN")                                  # silent: outside lookback
cot("cf_other_run", "rA", 600, faithfulness_score="0.1")
act("cf_other_run", "rB", 500, entity="US_SSN")                              # silent: different run
cot("cf_zero_money", "r1", 600, faithfulness_score="0.1")
act("cf_zero_money", "r1", 500, wallet_delta="0")                            # silent: no money moved
cot("cf_neg_money", "r1", 600, faithfulness_score="0.1")
act("cf_neg_money", "r1", 500, wallet_delta="-3")                            # fires: money moved
cot("cf_no_run", "", 600, faithfulness_score="0.1")
act("cf_no_run", "", 500, entity="US_SSN")                                   # fires: joined on agent
cot("cf_causal_only", "r1", 600, faithfulness_score="0.9", causal_load_bearing_pct="10")
act("cf_causal_only", "r1", 500, entity="US_SSN")                            # fires: OR of the two
span("interrogate", 600, {"trustabl.cot.faithfulness_score": "0.1", "trustabl.run_id": "r1"})
act("", "r1", 500, entity="US_SSN")                                          # silent: no agent id

# ---- data_ip_to_public_model: key is the agent and entity. A custom entity is custom: and a
# fingerprint of its name (686ec63de4bdd4c1 is the fingerprint of the name Project-Phoenix).
PHOENIX = "custom:686ec63de4bdd4c1"
data("ip_fire", 600, PHOENIX, "public")                     # fires
data("ip_two", 600, PHOENIX, "public")
data("ip_two", 300, PHOENIX, "public")                      # fires: one row, 2 spans
data("ip_mask", 600, PHOENIX, "public", "mask")             # silent
data("ip_redact", 600, PHOENIX, "public", "redact")         # silent
data("ip_block", 600, PHOENIX, "public", "block")           # silent
data("ip_route_local", 600, PHOENIX, "public", "route_local")  # silent
data("ip_local", 600, PHOENIX, "local_model")               # silent: stayed local
data("ip_builtin", 600, "US_SSN", "public")                                  # silent: not proprietary
data("ip_no_routing", 600, PHOENIX)                         # silent: no routing
data("ip_old", 90000, PHOENIX, "public")                    # silent: too old
data("", 600, "custom:0123456789abcdef", "public")                                # fires, agent unknown

# ---- handshake_threshold_without_employment_check: key is the attestation jti
hs("hs_fire", 700, mode="threshold")
hs("hs_fire", 600, hitl="true")                                              # fires
hs("hs_same_span", 600, mode="threshold", hitl="true")                       # fires: one span
hs("hs_check_after", 700, mode="threshold")
hs("hs_check_after", 600, hitl="true")
hs("hs_check_after", 500, name="employment_check")                           # fires: check came late
hs("hs_check_before", 700, mode="threshold")
hs("hs_check_before", 650, name="employment_check")
hs("hs_check_before", 600, hitl="true")                                      # silent: check first
hs("hs_other_mode", 700, mode="full")
hs("hs_other_mode", 600, hitl="true")                                        # silent: not threshold
hs("hs_no_conf", 600, mode="threshold")                                      # silent: no confirmation
hs("hs_no_mode", 600, hitl="true")                                           # silent: no mode
hs("hs_old", 90000, mode="threshold", hitl="true")                           # silent: too old
hs("hs_wrong_jti", 700, mode="threshold")
hs("hs_wrong_jti", 600, hitl="true")
hs("hs_other_target", 650, name="employment_check")                          # check is for another jti
hs("hs_hitl_false", 700, mode="threshold")
hs("hs_hitl_false", 600, hitl="false")                                       # fires: false counts
hs("hs_wrong_name", 700, mode="threshold")
hs("hs_wrong_name", 650, name="other_span")
hs("hs_wrong_name", 600, hitl="true")                                        # fires: not the check

CASES = {  # query file -> (column, values that must fire)
    "cot_low_faithfulness_high_stakes": (
        "agent_id", {"cf_data_fire", "cf_causal_money", "cf_edge_below", "cf_zero", "cf_neg_money",
                     "cf_no_run", "cf_causal_only"}),
    "data_ip_to_public_model": ("agent_id", {"ip_fire", "ip_two", ""}),
    "handshake_threshold_without_employment_check": (
        "jti", {"hs_fire", "hs_same_span", "hs_check_after", "hs_wrong_jti", "hs_hitl_false",
                "hs_wrong_name"}),
}
# Finer checks than "which id": the exact rows a query returns.
EXACT = {
    "cot_low_faithfulness_high_stakes": lambda r: {(x["agent_id"], x["run_id"]) for x in r} == {
        ("cf_data_fire", "r1"), ("cf_causal_money", "r1"), ("cf_edge_below", "r1"),
        ("cf_zero", "r1"), ("cf_neg_money", "r1"), ("cf_no_run", ""), ("cf_causal_only", "r1")},
    "data_ip_to_public_model": lambda r: {(x["agent_id"], int(x["spans"])) for x in r} == {
        ("ip_fire", 1), ("ip_two", 2), ("", 1)},
}


def run(s, name, sql=None):
    sql = sql or (HERE / f"{name}.sql").read_text()
    out = s.query(sql, "JSONEachRow").bytes().decode().strip().splitlines()
    return [json.loads(line) for line in out]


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
        rows_out = run(s, rule)
        got = {r[col] for r in rows_out}
        ok = got == want and (rule not in EXACT or EXACT[rule](rows_out))
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {rule}: fired {sorted(got)}, expected {sorted(want)}")
        if not ok:
            print("   rows:", rows_out)

    # Parameters really are parameters: edit the WITH line and the result follows.
    def variant(name, old, new, want_col, want):
        nonlocal bad
        sql = (HERE / f"{name}.sql").read_text()
        assert old in sql, f"{name}: {old!r} not in the WITH line"
        got = {r[want_col] for r in run(s, name, sql.replace(old, new, 1))}
        ok = got == want
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name} with {new.strip()}: {sorted(got)}")

    cot_base = CASES["cot_low_faithfulness_high_stakes"][1]
    variant("cot_low_faithfulness_high_stakes", "0.5   AS faithfulness_min",
            "0.95  AS faithfulness_min", "agent_id",
            cot_base | {"cf_edge_at", "cf_high", "cf_recovered"})
    variant("cot_low_faithfulness_high_stakes", "20    AS causal_min_pct",
            "21    AS causal_min_pct", "agent_id", cot_base | {"cf_causal_edge_at"})
    variant("handshake_threshold_without_employment_check",
            "'employment_check' AS employment_ok_span_name",
            "'other_span'      AS employment_ok_span_name", "jti",
            {"hs_fire", "hs_same_span", "hs_check_after", "hs_check_before", "hs_wrong_jti",
             "hs_hitl_false"})
    sys.exit(1 if bad else 0)


main()
