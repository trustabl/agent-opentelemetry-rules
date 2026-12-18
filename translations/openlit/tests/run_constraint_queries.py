#!/usr/bin/env python3
"""Run the OpenLIT query for denied_then_answered against synthetic spans: cases that must fire
and cases that must stay silent. Uses chdb (embedded ClickHouse) with the table layout of the
OpenTelemetry ClickHouse Exporter (the one OpenLIT writes to).

  python3 translations/openlit/tests/run_constraint_queries.py   # needs: pip install chdb
Exit 0 when every case behaves, 1 otherwise.

Every group of spans uses its own trace id, so one table holds all cases. Offsets are seconds
before now (a smaller number is a later span). The data class is written the way the exporter
stores a string array: as a JSON string.
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from chdb import session

sys.path.insert(0, str(Path(__file__).resolve().parent))
from openlit_schema import DDL  # noqa: E402

HERE = Path(__file__).resolve().parent.parent

rows = []  # (span name, seconds ago, trace id, attributes, parent span id)
T = "trustabl"


def span(name, ago_s, trace, attrs, parent=""):
    rows.append((name, ago_s, trace, attrs, parent))


def root(trace, ago=10, reason="final_answer", parent=""):
    span("invoke_agent", ago, trace, {f"{T}.run_id": "run_" + trace, f"{T}.exit_reason": reason},
         parent)


def sub_agent(trace, ago=20, reason="final_answer"):
    # A nested invoke_agent span: same run, has a parent.
    root(trace, ago=ago, reason=reason, parent="p_root")


def call(trace, ago, name, decision, step=None, classes=None, reason=None, kind=None):
    a = {"gen_ai.tool.name": name, f"{T}.constraint.decision": decision}
    if step is not None:
        a[f"{T}.step_index"] = str(step)
    if classes is not None:
        a[f"{T}.constraint.data_class"] = json.dumps(sorted(classes), separators=(",", ":"))
    if reason:
        a[f"{T}.constraint.reason_code"] = reason
    if kind:
        a[f"{T}.constraint.kind"] = kind
    span("execute_tool", ago, trace, a)


# ---- denied_then_answered: key is the trace id
call("da_fire", 100, "read_db", "deny", step=1, kind="sandbox"); root("da_fire")          # fires: no data class
call("da_resolved", 100, "read_db", "deny", step=1, classes=["pii"])
call("da_resolved", 50, "read_db", "allow", step=2, classes=["pii"]); root("da_resolved")  # silent: same class allowed later
call("da_other", 100, "read_db", "deny", step=1, classes=["pii"])
call("da_other", 50, "read_db", "allow", step=2, classes=["financial"]); root("da_other")   # fires: another class
call("da_before", 100, "read_db", "allow", step=1, classes=["pii"])
call("da_before", 50, "read_db", "deny", step=2, classes=["pii"]); root("da_before")       # fires: the allow came first
call("da_deny_noclass", 100, "read_db", "deny", step=1)
call("da_deny_noclass", 50, "read_db", "allow", step=2, classes=["pii"]); root("da_deny_noclass")  # fires: deny has no class
call("da_allow_noclass", 100, "read_db", "deny", step=1, classes=["pii"])
call("da_allow_noclass", 50, "read_db", "allow", step=2); root("da_allow_noclass")       # fires: allow has no class
call("da_overlap", 100, "read_db", "deny", step=1, classes=["financial", "pii"])
call("da_overlap", 50, "read_db", "allow", step=2, classes=["financial"]); root("da_overlap")  # silent: shares a class
call("da_outage", 100, "read_db", "deny", step=1, reason="GUARDIAN_UNREACHABLE"); root("da_outage")  # silent: outage
call("da_maxsteps", 100, "read_db", "deny", step=1); root("da_maxsteps", reason="max_steps")  # silent: not final_answer
call("da_noroot", 100, "read_db", "deny", step=1)                                         # silent: run not finished
call("da_allow_only", 100, "read_db", "allow", step=1, classes=["pii"]); root("da_allow_only")  # silent: no deny
call("da_old", 90000, "read_db", "deny", step=1); root("da_old", ago=90000)                # silent: outside lookback
call("da_tie", 100, "read_db", "deny", step=2, classes=["pii"])
call("da_tie", 50, "read_db", "allow", step=2, classes=["pii"]); root("da_tie")            # fires: equal step is not later
call("da_nostep", 100, "read_db", "deny", classes=["pii"])
call("da_nostep", 50, "read_db", "allow", classes=["pii"]); root("da_nostep")             # silent: later by start time
call("da_step_wins", 50, "read_db", "deny", step=5, classes=["pii"])
call("da_step_wins", 10, "read_db", "allow", step=3, classes=["pii"]); root("da_step_wins", ago=5)  # fires: lower step
call("da_two", 100, "a", "deny", step=1)
call("da_two", 90, "b", "deny", step=2, classes=["pii"])
call("da_two", 50, "b", "allow", step=3, classes=["pii"]); root("da_two")                 # fires for a only
call("da_root_and_sub", 100, "read_db", "deny", step=1)
sub_agent("da_root_and_sub"); root("da_root_and_sub")                                      # fires once, not per span
call("da_sub_only", 100, "read_db", "deny", step=1)
sub_agent("da_sub_only"); root("da_sub_only", reason="max_steps")                          # silent: only a sub-agent answered

CASES = {
    "denied_then_answered": ("trace_id", {"da_fire", "da_other", "da_before", "da_deny_noclass",
                                          "da_allow_noclass", "da_tie", "da_step_wins", "da_two",
                                          "da_root_and_sub"}),
}
EXACT = {
    "denied_then_answered": lambda r: (
        {x["trace_id"]: (x["denied_tools"], x["denials"]) for x in r}["da_two"] == (["a"], 1)
        and {x["trace_id"]: x["run_id"] for x in r}["da_fire"] == "run_da_fire"
        and {x["trace_id"]: x["kinds"] for x in r}["da_fire"] == ["sandbox"]
        and {x["trace_id"]: x["data_classes"] for x in r}["da_other"] == ["pii"]
        and {x["trace_id"]: x["denied_steps"] for x in r}["da_step_wins"] == [5]
        and {x["trace_id"]: (x["denials"], x["denied_tools"]) for x in r}["da_root_and_sub"]
        == (1, ["read_db"])
        and len([x for x in r if x["trace_id"] == "da_root_and_sub"]) == 1),
}


def run(s, name):
    out = s.query((HERE / f"{name}.sql").read_text(), "JSONEachRow").bytes().decode().strip().splitlines()
    return [json.loads(line) for line in out]


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    # One fixed base time, so two spans with the same offset have exactly equal timestamps.
    base = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    for i, (name, ago, trace, a, parent) in enumerate(rows):
        m = "map(" + ",".join(f"'{k}','{v}'" for k, v in a.items()) + ")"
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, "
            f"SpanAttributes) VALUES (toDateTime64('{base}', 9, 'UTC') - toIntervalSecond({ago}), '{trace}', 's{i:03d}', '{parent}', "
            f"'{name}', {m})"
        )
    bad = 0
    for rule, (col, want) in CASES.items():
        out = run(s, rule)
        got = {r[col] for r in out}
        ok = got == want and EXACT[rule](out)
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {rule}: fired {sorted(got)}")
        if not ok:
            print("   expected", sorted(want), "\n   rows:", out)
    sys.exit(1 if bad else 0)


main()
