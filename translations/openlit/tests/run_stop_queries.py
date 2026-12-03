#!/usr/bin/env python3
"""Run the five Stop Everywhere OpenLIT queries against synthetic spans: cases that must fire and
cases that must stay silent. Uses chdb (embedded ClickHouse) with the table layout of the
OpenTelemetry ClickHouse Exporter (the one OpenLIT writes to).

  python3 translations/openlit/tests/run_stop_queries.py   # needs: pip install chdb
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


def pep(cmd, agent, p, status, ago_s, reason=None, dur=None):
    a = {"trustabl.stop.command_id": cmd, "trustabl.pep": p, "trustabl.stop.pep_status": status,
         "gen_ai.agent.id": agent}
    if reason:
        a["trustabl.stop.pep_reason"] = reason
    if dur is not None:
        a["trustabl.stop.duration_s"] = str(dur)
    span("stop_pep", ago_s, a)


def command(cmd, agent, ago_s, dur=None, resumed=False):
    a = {"trustabl.stop.command_id": cmd, "trustabl.stop.scope": "instance",
         "gen_ai.agent.id": agent}
    if dur is not None:
        a["trustabl.stop.duration_s"] = str(dur)
    if resumed:
        a["trustabl.stop.resumed"] = "true"
    span("stop_everywhere", ago_s, a)


def activity(agent, ago_s, name="execute_tool", extra=None):
    a = {"gen_ai.agent.id": agent, "gen_ai.operation.name": name}
    a.update(extra or {})
    span(name, ago_s, a)


# ---- stop_incomplete: key is the command id
pep("inc_failed", "ag", "hooks", "failed", 600, reason="error")              # fires: failed
pep("inc_pending_old", "ag", "gateway", "pending", 1200, reason="offline")   # fires: pending 20 min
pep("inc_pending_new", "ag", "gateway", "pending", 60, reason="offline")     # silent: 1 min
pep("inc_pending_acked", "ag", "gateway", "pending", 1200, reason="offline")  # silent: acked later
pep("inc_pending_acked", "ag", "gateway", "acked", 900)
pep("inc_failed_retried", "ag", "okta", "failed", 600, reason="error")       # silent: acked later
pep("inc_failed_retried", "ag", "okta", "acked", 300)
pep("inc_acked", "ag", "openshell", "acked", 600)                             # silent
pep("inc_acked", "ag", "gateway", "acked", 600)
pep("inc_two_agents", "ag_x", "hooks", "acked", 600)                          # fires for ag_y only
pep("inc_two_agents", "ag_y", "hooks", "failed", 600, reason="offline")

# ---- stop_residual_activity: key is the command id
for p in ("gateway", "openshell"):
    pep("res_fire", "res_a1", p, "acked", 600)
activity("res_a1", 300)                                                       # fires: after ack
activity("res_a1", 200, "chat")
for p in ("gateway", "openshell"):
    pep("res_quiet", "res_a2", p, "acked", 600)
activity("res_a2", 1200)                                                      # silent: before stop
for p in ("gateway", "hooks"):
    pep("res_resumed", "res_a3", p, "acked", 600)
command("res_resumed", "res_a3", 480, resumed=True)                           # resume at -480 s
activity("res_a3", 540)                                                       # fires: before resume
activity("res_a3", 180)                                                       # silent: after resume
pep("res_partial", "res_a5", "gateway", "acked", 600)
pep("res_partial", "res_a5", "hooks", "pending", 600, reason="offline")
activity("res_a5", 300)                                                       # silent: not confirmed
pep("res_grace", "res_a6", "gateway", "acked", 600)
activity("res_a6", 598)                                                       # silent: 2 s, in grace
pep("res_flag", "res_a7", "gateway", "acked", 600)
span("stop_probe", 300, {"gen_ai.agent.id": "res_a7", "trustabl.stop.command_id": "res_flag",
                         "trustabl.stop.residual_activity": "true"})          # fires: flagged
pep("res_machinery", "res_a8", "gateway", "acked", 600)
pep("res_machinery", "res_a8", "okta", "acked", 300)                          # silent: stop's own span
pep("res_late", "res_a9", "gateway", "acked", 3000)
activity("res_a9", 1000)                                                      # silent: 33 min after
pep("res_mixed", "res_a10", "gateway", "acked", 1500)
activity("res_a10", 1200)                                                     # fires: 5 min after
activity("res_a10", 100)                                                      # not counted: outside
pep("res_inside", "res_a11", "gateway", "acked", 1500)
activity("res_a11", 960)                                                      # fires: 9 min after
pep("res_noagent", "", "gateway", "acked", 600)                               # silent: no agent id
activity("res_other", 300)

# ---- stop_hook_already_disabled: key is the command id
pep("hook_failed", "ag", "hooks", "failed", 600, reason="already_disabled")   # fires
pep("hook_pending", "ag", "hooks", "pending", 600, reason="already_disabled")  # fires
pep("hook_offline", "ag", "hooks", "pending", 600, reason="offline")          # silent
pep("hook_error", "ag", "gateway", "failed", 600, reason="error")             # silent
pep("hook_none", "ag", "hooks", "acked", 600)                                 # silent

# ---- stop_slow: key is the command id
pep("slow_pep", "ag", "openshell", "acked", 600, dur=45)                      # fires: 45 > 10
pep("slow_pep_ok", "ag", "openshell", "acked", 600, dur=2.5)                  # silent
pep("slow_pep_edge", "ag", "openshell", "acked", 600, dur=10)                 # silent: not above
command("slow_overall", "ag", 600, dur=95)                                    # fires: 95 > 30
command("slow_overall_ok", "ag", 600, dur=20)                                 # silent: 20 < 30
pep("slow_none", "ag", "openshell", "acked", 600)                             # silent: unknown

# ---- stop_goal_blocked_correlation: key is the command id
command("gb_fire", "gb_a1", 600)
activity("gb_a1", 2400, extra={"trustabl.goal_blocked": "true"})             # 30 min before stop
command("gb_after", "gb_a2", 3000)
activity("gb_a2", 600, extra={"trustabl.goal_blocked": "true"})              # after the stop
command("gb_none", "gb_a3", 600)
activity("gb_a3", 2400)                                                       # no goal_blocked
command("gb_old", "gb_a4", 600)
activity("gb_a4", 600 + 18000, extra={"trustabl.goal_blocked": "true"})      # 5 h before stop
command("gb_false", "gb_a5", 600)
activity("gb_a5", 2400, extra={"trustabl.goal_blocked": "false"})

CASES = {  # query file -> (column, ids that must fire)
    # The res_* and hook_* groups seed failed or pending PEPs for the other rules' cases, so this
    # query reports them too: res_partial is pending 10 min, hook_offline is pending 10 min.
    "stop_incomplete": ("command_id", {"inc_failed", "inc_pending_old", "inc_two_agents",
                                       "res_partial", "hook_failed", "hook_pending",
                                       "hook_offline", "hook_error"}),
    "stop_residual_activity": ("command_id", {"res_fire", "res_resumed", "res_flag", "res_mixed",
                                              "res_inside"}),
    "stop_hook_already_disabled": ("command_id", {"hook_failed", "hook_pending"}),
    "stop_slow": ("command_id", {"slow_pep", "slow_overall"}),
    "stop_goal_blocked_correlation": ("command_id", {"gb_fire"}),
}
# Finer checks than "which command": the exact rows a query returns.
EXACT = {
    "stop_incomplete": lambda r: {(x["command_id"], x["agent_id"], x["status"]) for x in r} ==
    {("inc_failed", "ag", "failed"), ("inc_pending_old", "ag", "pending"),
     ("inc_two_agents", "ag_y", "failed"), ("res_partial", "res_a5", "pending"),
     ("hook_failed", "ag", "failed"), ("hook_pending", "ag", "pending"),
     ("hook_offline", "ag", "pending"), ("hook_error", "ag", "failed")},
    "stop_residual_activity": lambda r: {(x["command_id"], x["agent_id"], int(x["residual_spans"]))
                                         for x in r} ==
    {("res_fire", "res_a1", 2), ("res_resumed", "res_a3", 1), ("res_flag", "res_a7", 1),
     ("res_mixed", "res_a10", 1), ("res_inside", "res_a11", 1)},
    "stop_slow": lambda r: {(x["command_id"], x["measured"]) for x in r} ==
    {("slow_pep", "pep"), ("slow_overall", "overall")},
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
        ok = got == want and (rule not in EXACT or EXACT[rule](rows_out))
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {rule}: fired {sorted(got)}, expected {sorted(want)}")
        if not ok:
            print("   rows:", rows_out)
    sys.exit(1 if bad else 0)


main()
