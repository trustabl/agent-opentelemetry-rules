#!/usr/bin/env python3
"""Run the eight batch B OpenLIT queries (Company Policy, Budget, Spending Controls, Agent Catalog,
Obligations) against synthetic spans: cases that must fire and cases that must stay silent. Uses
chdb (embedded ClickHouse) with the table layout of the OpenTelemetry ClickHouse Exporter (the one
OpenLIT writes to).

  python3 translations/openlit/tests/run_feature_b_queries.py   # needs: pip install chdb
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


def span(name, ago_s, attrs):
    rows.append((name, ago_s, attrs))


T = "trustabl"  # prefix kept apart so the name check sees only complete names


def policy(agent, ago_s, **kw):
    a = {"gen_ai.agent.id": agent}
    a.update({(f"{T}.company_policy.{k}" if k != "decision" else f"{T}.decision"): v
              for k, v in kw.items()})
    span("policy_check", ago_s, a)


def spend(res, agent, ago_s, **kw):
    a = {"trustabl.spend.reservation_id": res, "gen_ai.agent.id": agent}
    a.update({f"{T}.spend.{k}": v for k, v in kw.items()})
    span("spend", ago_s, a)


def budget(pack, agent, ago_s, pct, meter="money", response=None):
    a = {"trustabl.budget.pack_id": pack, "gen_ai.agent.id": agent,
         "trustabl.budget.meter": meter, "trustabl.budget.remaining_pct": str(pct)}
    if response:
        a["trustabl.budget.response"] = response
    span("budget", ago_s, a)


def launch(entry, agent, ago_s, **kw):
    a = {"trustabl.catalog.entry_id": entry, "gen_ai.agent.id": agent}
    a.update({f"{T}.catalog.{k}": v for k, v in kw.items()})
    span("catalog_launch", ago_s, a)


def obligation(oid, ago_s, status=None, blocking=None, trigger=None, agent="ob_ag"):
    a = {"trustabl.obligation.id": oid, "gen_ai.agent.id": agent}
    if status:
        a["trustabl.obligation.status"] = status
    if blocking is not None:
        a["trustabl.obligation.blocking"] = blocking
    if trigger:
        a["trustabl.obligation.trigger"] = trigger
    span("obligation", ago_s, a)


# ---- company_policy_security_rule_in_grace: key is the agent id
policy("sg_fire", 600, security_rule="true", enforcement="block", grace_remaining_days="14",
       decision="allow")                                              # fires
policy("sg_blocked", 600, security_rule="true", enforcement="block", grace_remaining_days="14",
       decision="block")                                              # silent: not allowed
policy("sg_warn", 600, security_rule="true", enforcement="warn", grace_remaining_days="14",
       decision="allow")                                              # silent: not blocking
policy("sg_not_security", 600, security_rule="false", enforcement="block",
       grace_remaining_days="14", decision="allow")                   # silent: not a security rule
policy("sg_grace_over", 600, security_rule="true", enforcement="block", grace_remaining_days="0",
       decision="allow")                                              # silent: grace is over
policy("sg_no_decision", 600, security_rule="true", enforcement="block",
       grace_remaining_days="14")                                     # silent: decision unknown
policy("sg_old", 90000, security_rule="true", enforcement="block", grace_remaining_days="14",
       decision="allow")                                              # silent: outside lookback

# ---- company_policy_waiver_expiring: key is the waiver id
policy("wv_a1", 600, waiver_id="wvr_fire", grace_remaining_days="2")           # fires
policy("wv_a2", 600, waiver_id="wvr_edge", grace_remaining_days="3")           # fires: at limit
policy("wv_a3", 600, waiver_id="wvr_far", grace_remaining_days="10")           # silent
policy("wv_a4", 600, waiver_id="wvr_renewed", grace_remaining_days="1")
policy("wv_a4", 300, waiver_id="wvr_renewed", grace_remaining_days="30")       # silent: latest 30
policy("wv_a5", 600, grace_remaining_days="1")                                 # silent: no waiver
policy("wv_a6", 600, waiver_id="wvr_zero", grace_remaining_days="0")           # fires: 0 days left
policy("wv_a7", 600, waiver_id="wvr_nodays")                                   # silent: no days

# ---- budget_closest_cap_low_completion: key is the pack id
budget("bg_fire", "bg_a1", 600, 18, response="alert")                          # fires
budget("bg_edge", "bg_a2", 600, 20)                                            # silent: not below
budget("bg_ok", "bg_a3", 600, 55)                                              # silent
budget("bg_recovered", "bg_a4", 900, 10)
budget("bg_recovered", "bg_a4", 300, 70)                                       # silent: topped up
budget("bg_zero", "bg_a5", 600, 0, meter="tokens")                             # fires: 0 is low
budget("bg_two_meters", "bg_a6", 600, 15, meter="money")                       # fires: money
budget("bg_two_meters", "bg_a6", 500, 80, meter="tokens")                      # tokens fine

# ---- spend_reservation_misuse: key is the reservation id
spend("rs_two_agents", "rs_a1", 900, function_tag="airline")
spend("rs_two_agents", "rs_a2", 600, function_tag="airline")                   # fires: 2 agents
spend("rs_after_residual", "rs_a3", 900, wallet_delta="0.8")
spend("rs_after_residual", "rs_a3", 600, residual_returned="0.2")
spend("rs_after_residual", "rs_a3", 300, function_tag="airline")                # fires: used after
spend("rs_clean", "rs_a4", 900, wallet_delta="0.8")
spend("rs_clean", "rs_a4", 600, function_tag="airline")
spend("rs_clean", "rs_a4", 300, residual_returned="0.2")                        # silent: residual last
spend("rs_no_agent", "", 900, wallet_delta="1")
spend("rs_no_agent", "rs_a5", 600, function_tag="airline")                      # silent: one agent
spend("rs_residual_only", "rs_a6", 600, residual_returned="0.2")                # silent
spend("rs_residual_twice", "rs_a7", 900, residual_returned="0.1")
spend("rs_residual_twice", "rs_a7", 600, residual_returned="0.1")               # silent: both sweeps

# ---- spend_hitl_not_performed: key is the reservation id
spend("hl_fire", "hl_a1", 1200, hitl_required="true")                           # fires
spend("hl_approved", "hl_a2", 1200, hitl_required="true")
span("hitl_approval", 900, {"trustabl.spend.reservation_id": "hl_approved"})    # silent: approved
spend("hl_recent", "hl_a3", 60, hitl_required="true")                           # silent: in grace
spend("hl_not_required", "hl_a4", 1200, hitl_required="false")                  # silent
spend("hl_other_approval", "hl_a5", 1200, hitl_required="true")
span("hitl_approval", 900, {"trustabl.spend.reservation_id": "someone_else"})   # fires: not theirs
spend("hl_wrong_name", "hl_a6", 1200, hitl_required="true")
span("other_span", 900, {"trustabl.spend.reservation_id": "hl_wrong_name"})     # fires: not approval

# ---- catalog_launch_failed_or_break_glass: key is the entry id
launch("ct_failed", "ct_a1", 600, launch_result="failed", grant_type="role")    # fires
launch("ct_glass", "ct_a2", 600, launch_result="chat_ready", break_glass="true")  # fires
launch("ct_both", "ct_a3", 600, launch_result="failed", break_glass="true")     # fires, both reasons
launch("ct_ok", "ct_a4", 600, launch_result="chat_ready", break_glass="false")  # silent
launch("ct_ok_bare", "ct_a5", 600, launch_result="chat_ready")                  # silent
launch("ct_old", "ct_a6", 90000, launch_result="failed")                        # silent: too old

# ---- obligation_blocking_open: key is the obligation id
obligation("ob_open", 600, "pending", "true", "ceiling_hit")                    # fires
obligation("ob_fulfilled", 900, "pending", "true")
obligation("ob_fulfilled", 300, "fulfilled", "false")                           # silent: closed
obligation("ob_not_blocking", 600, "pending", "false")                          # silent
obligation("ob_status_only", 900, "pending", "true")
obligation("ob_status_only", 600, "pending")                                    # fires: still blocking
obligation("ob_closed_no_label", 900, "pending", "true")
obligation("ob_closed_no_label", 600, "fulfilled")                              # silent: fulfilled
obligation("ob_timed", 600, "timed_out", "true")                                # silent: not pending
obligation("ob_no_status", 600, None, "true")                                   # silent: no status

# ---- obligation_timed_out: key is the obligation id
obligation("to_fire", 600, "timed_out", "true", "otel_rule")                    # fires
obligation("to_late_fulfilled", 900, "timed_out")
obligation("to_late_fulfilled", 300, "fulfilled")                               # silent: cleared
obligation("to_pending", 600, "pending", "true")                                # silent
obligation("to_fulfilled", 600, "fulfilled")                                    # silent
obligation("to_after_pending", 900, "pending", "true")
obligation("to_after_pending", 600, "timed_out")                                # fires
obligation("to_old", 90000, "timed_out")                                        # silent: too old

CASES = {  # query file -> (column, ids that must fire)
    "company_policy_security_rule_in_grace": ("agent_id", {"sg_fire"}),
    "company_policy_waiver_expiring": ("waiver_id", {"wvr_fire", "wvr_edge", "wvr_zero"}),
    "budget_closest_cap_low_completion": ("pack_id", {"bg_fire", "bg_zero", "bg_two_meters"}),
    "spend_reservation_misuse": ("reservation_id", {"rs_two_agents", "rs_after_residual"}),
    "spend_hitl_not_performed": ("reservation_id", {"hl_fire", "hl_other_approval",
                                                    "hl_wrong_name"}),
    "catalog_launch_failed_or_break_glass": ("entry_id", {"ct_failed", "ct_glass", "ct_both"}),
    # to_pending is seeded for the obligation_timed_out group and is a blocking pending one too.
    "obligation_blocking_open": ("obligation_id", {"ob_open", "ob_status_only", "to_pending"}),
    # ob_timed is also a timed_out obligation: the obligation_blocking_open group seeds it.
    "obligation_timed_out": ("obligation_id", {"to_fire", "to_after_pending", "ob_timed"}),
}
# Finer checks than "which id": the exact rows a query returns.
EXACT = {
    "company_policy_waiver_expiring": lambda r: {(x["waiver_id"], int(x["remaining_days"])) for x in r}
    == {("wvr_fire", 2), ("wvr_edge", 3), ("wvr_zero", 0)},
    "budget_closest_cap_low_completion": lambda r: {(x["pack_id"], x["meter"]) for x in r}
    == {("bg_fire", "money"), ("bg_zero", "tokens"), ("bg_two_meters", "money")},
    "spend_reservation_misuse": lambda r: {(x["reservation_id"], x["reason"]) for x in r} ==
    {("rs_two_agents", "multiple_agents"), ("rs_after_residual", "spend_after_residual")},
    "catalog_launch_failed_or_break_glass": lambda r: {(x["entry_id"], x["reason"]) for x in r} ==
    {("ct_failed", "launch_failed"), ("ct_glass", "break_glass"),
     ("ct_both", "launch_failed,break_glass")},
    "obligation_blocking_open": lambda r: {(x["obligation_id"], x["trigger"]) for x in r} ==
    {("ob_open", "ceiling_hit"), ("ob_status_only", ""), ("to_pending", "")},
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

    variant("company_policy_waiver_expiring", "3     AS warn_days", "10    AS warn_days",
            "waiver_id", {"wvr_fire", "wvr_edge", "wvr_zero", "wvr_far"})
    variant("budget_closest_cap_low_completion", "20    AS remaining_pct_max",
            "60    AS remaining_pct_max", "pack_id",
            {"bg_fire", "bg_zero", "bg_two_meters", "bg_edge", "bg_ok"})
    variant("budget_closest_cap_low_completion", "1     AS early_stop_signal",
            "0     AS early_stop_signal", "pack_id", set())
    variant("spend_hitl_not_performed", "300            AS grace_s", "30             AS grace_s",
            "reservation_id", {"hl_fire", "hl_other_approval", "hl_wrong_name", "hl_recent"})
    variant("spend_hitl_not_performed", "'hitl_approval' AS approval_span_name",
            "'other_span'    AS approval_span_name", "reservation_id",
            {"hl_fire", "hl_approved", "hl_other_approval"})
    variant("obligation_blocking_open", "0     AS min_age_s", "800   AS min_age_s",
            "obligation_id", {"ob_status_only"})
    sys.exit(1 if bad else 0)


main()
