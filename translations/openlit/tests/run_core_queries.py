#!/usr/bin/env python3
"""Run the eight original OpenLIT queries (query.sql = tool_loop, and the seven query-<rule>.sql
files) against synthetic spans: cases that must fire, cases that must stay silent, and edge
cases. Uses chdb (embedded ClickHouse) with OpenLIT's full otel_traces definition (see
openlit_schema.sql), including the Events.* columns that the four policy-binding queries read.

  python3 translations/openlit/tests/run_core_queries.py   # needs: pip install chdb==4.5.1
Exit 0 when every case behaves, 1 otherwise.

Each case has its own run id (and trace id), so one table holds all cases and each query is
judged on exactly the keys it must (or must not) report. Events go in the Events.* columns, the
way OpenLIT stores them: parallel arrays, one entry per event.
"""
import json
import sys
from pathlib import Path

from chdb import session

sys.path.insert(0, str(Path(__file__).resolve().parent))
from openlit_schema import DDL  # noqa: E402

HERE = Path(__file__).resolve().parent.parent
T = "trustabl"
BIND = f"{T}.policy.binding"
BT, BR, BI, BS = (f"{BIND}.{k}" for k in ("type", "required", "id", "sha256"))

rows = []  # (trace, span name, seconds ago, attrs, events)
_ids = [0]


def q(s):
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


def m(d):
    return "map(" + ",".join(f"{q(k)},{q(v)}" for k, v in (d or {}).items()) + ")"


def span(trace, name, ago_s, attrs=None, events=None):
    """events: list of (event name, attrs dict)."""
    rows.append((trace, name, ago_s, attrs or {}, events or []))


def binding(btype, required=None, bid=None, sha=None, **extra):
    a = {BT: btype}
    if required is not None:
        a[BR] = required
    if bid is not None:
        a[BI] = bid
    if sha is not None:
        a[BS] = sha
    a.update(extra)
    return (BIND, a)


def tool(run, name="execute_tool", ago=60, **kw):
    a = {f"{T}.run_id": run, "gen_ai.tool.name": "search"}
    a.update({f"{T}.{k.replace('__', '.')}": v for k, v in kw.items()})
    span(run, name, ago, a)


def agent(run, events=None, name="invoke_agent", ago=60, **kw):
    a = {f"{T}.run_id": run}
    a.update({f"{T}.{k.replace('__', '.')}": v for k, v in kw.items()})
    span(run, name, ago, a, events)


OLD = 1200  # seconds: outside the 10 minute lookback

# ---- tool_loop (query.sql): any 5 consecutive calls of a run (revised 2026-12-10; it used to be
# only the last 5), same input_fp >= 3, side effect not pure; step_index is the last call of the
# latest qualifying window
for i in (1, 2, 3):
    tool("tl_fire", step_index=str(i), tool__input_fp="fpA", tool__side_effect="read", tool__attempt="1")
for i in (1, 2):
    tool("tl_two", step_index=str(i), tool__input_fp="fpA", tool__side_effect="read")  # only 2
for i in (1, 2, 3):
    tool("tl_pure", step_index=str(i), tool__input_fp="fpA", tool__side_effect="pure")
# A loop the agent later broke out of must now fire. This case was silent while only the run's last
# 5 calls were read (x at 1-3, last 5 = steps 2-6 hold x twice); window 1-5 holds it three times.
for i, fp in enumerate(["x", "x", "x", "a", "b", "c"], 1):
    tool("tl_window_out", step_index=str(i), tool__input_fp=fp, tool__side_effect="write")
# A loop the agent broke out of: eight identical calls, then five other calls (13 calls). Fires.
for i, fp in enumerate(["x"] * 8 + ["a", "b", "c", "d", "e"], 1):
    tool("tl_broke_out", step_index=str(i), tool__input_fp=fp, tool__side_effect="write")
# A clean run: 13 different calls. Silent.
for i in range(1, 14):
    tool("tl_clean", step_index=str(i), tool__input_fp=f"u{i}", tool__side_effect="write")
# Same fingerprint three times but never within 5 consecutive calls (steps 1, 5, 9). Silent.
for i, fp in enumerate(["x", "a", "b", "c", "x", "d", "e", "f", "x"], 1):
    tool("tl_spread", step_index=str(i), tool__input_fp=fp, tool__side_effect="write")
# Edge: steps 1, 5, 6 hold x but 1 and 6 are 5 apart (6 - 1 > 4): silent.
for i, fp in enumerate(["x", "a", "b", "c", "x", "x"], 1):
    tool("tl_edge_six", step_index=str(i), tool__input_fp=fp, tool__side_effect="write")
# Edge: steps 1, 3, 5 are the widest fit (5 - 1 = 4): fires, window ends at step 5.
for i, fp in enumerate(["x", "a", "x", "b", "x"], 1):
    tool("tl_edge_five", step_index=str(i), tool__input_fp=fp, tool__side_effect="write")
# Edge: a run shorter than 5 calls is one window. Fires, last call is step 4.
for i, fp in enumerate(["x", "x", "y", "x"], 1):
    tool("tl_short", step_index=str(i), tool__input_fp=fp, tool__side_effect="write")
# Edge: pure calls are not counted, so they do not separate the three (as before). Fires.
for i, (fp, se) in enumerate([("x", "write"), ("p", "pure"), ("x", "write"), ("q", "pure"),
                               ("x", "write")], 1):
    tool("tl_pure_between", step_index=str(i), tool__input_fp=fp, tool__side_effect=se)
# Edge: steps arrive out of start order; step_index decides. Spans start 3, 2, 1 but are steps 1-3.
for i in (3, 2, 1):
    tool("tl_reorder", step_index=str(i), tool__input_fp="fpA", tool__side_effect="read")
# Edge: two loops in one run, an early one on x and a later one on y: one row each.
for i, fp in enumerate(["x", "x", "x", "a", "b", "c", "d", "y", "y", "y"], 1):
    tool("tl_two_loops", step_index=str(i), tool__input_fp=fp, tool__side_effect="write")
for i, fp in enumerate(["a", "b", "x", "x", "x"], 1):  # last 5 hold x three times
    tool("tl_window_in", step_index=str(i), tool__input_fp=fp, tool__side_effect="write")
for i in (1, 2, 3):
    tool("tl_nofp", step_index=str(i), tool__side_effect="read")
for i in (1, 2, 3):
    tool("tl_old", ago=OLD, step_index=str(i), tool__input_fp="fpA", tool__side_effect="read")
for i in (1, 2, 3):
    tool("tl_named", name="execute_tool search", step_index=str(i), tool__input_fp="fpA",
         tool__side_effect="write")
for i in (1, 2, 3):  # step_index is numeric, not lexical: 9, 10, 11 are the last three of 11
    tool("tl_numeric", step_index=str(i + 8), tool__input_fp="fpA", tool__side_effect="read")
for i in (1, 2, 3):  # spans of another run must not be mixed in
    tool(f"tl_split_{i}", step_index="1", tool__input_fp="fpA", tool__side_effect="read")

# ---- retry_storm: attempt >= 4 on an execute_tool span
tool("rs_fire", tool__attempt="4")
tool("rs_five", tool__attempt="5")
tool("rs_three", tool__attempt="3")
tool("rs_none")
tool("rs_nan", tool__attempt="x")
tool("rs_old", ago=OLD, tool__attempt="6")
tool("rs_named", name="execute_tool search", tool__attempt="4")
for a in (1, 2, 3, 4):
    tool("rs_multi", tool__attempt=str(a))  # one span qualifies, so one row
span("rs_invoke", "invoke_agent", 60, {f"{T}.run_id": "rs_invoke", f"{T}.tool.attempt": "9"})

# ---- false_idempotent: pure tool, same input_fp, more than one distinct output_fp in a run
tool("fi_fire", tool__side_effect="pure", tool__input_fp="i1", tool__output_fp="oA")
tool("fi_fire", tool__side_effect="pure", tool__input_fp="i1", tool__output_fp="oB")
tool("fi_same", tool__side_effect="pure", tool__input_fp="i1", tool__output_fp="oA")
tool("fi_same", tool__side_effect="pure", tool__input_fp="i1", tool__output_fp="oA")
tool("fi_diffin", tool__side_effect="pure", tool__input_fp="i1", tool__output_fp="oA")
tool("fi_diffin", tool__side_effect="pure", tool__input_fp="i2", tool__output_fp="oB")
tool("fi_impure", tool__side_effect="read", tool__input_fp="i1", tool__output_fp="oA")
tool("fi_impure", tool__side_effect="read", tool__input_fp="i1", tool__output_fp="oB")
tool("fi_unknown", tool__side_effect="pure", tool__input_fp="i1", tool__output_fp="oA")
tool("fi_unknown", tool__side_effect="pure", tool__input_fp="i1")  # no output_fp: unknown
tool("fi_x1", tool__side_effect="pure", tool__input_fp="i1", tool__output_fp="oA")  # other run
tool("fi_x2", tool__side_effect="pure", tool__input_fp="i1", tool__output_fp="oB")
tool("fi_old", ago=OLD, tool__side_effect="pure", tool__input_fp="i1", tool__output_fp="oA")
tool("fi_old", ago=OLD, tool__side_effect="pure", tool__input_fp="i1", tool__output_fp="oB")
for o in ("o1", "o2", "o3"):
    tool("fi_three", name="execute_tool search", tool__side_effect="pure", tool__input_fp="i1",
         tool__output_fp=o)

# ---- policy_absent: no sandbox and no content_safety binding event (reading: neither present)
agent("pa_fire")
agent("pa_sandbox", [binding("sandbox")])
agent("pa_cs", [binding("content_safety")])
agent("pa_both", [binding("sandbox"), binding("content_safety")])
agent("pa_custom", [binding("custom")])  # fires: custom is neither type (documented in the SQL)
agent("pa_wrongname", [("other.event", {BT: "sandbox"})])  # not a binding event
agent("pa_tool", name="execute_tool")  # not an agent span
agent("pa_named", name="invoke_agent bot")
span("pa_op", "agent", 60, {f"{T}.run_id": "pa_op", "gen_ai.operation.name": "invoke_agent"})
agent("pa_old", ago=OLD)
agent("pa_late", [("other.event", {}), binding("sandbox")])  # binding is the second event

# ---- handoff_unbound: handoff_id present and no binding event of any of the six types
agent("ho_fire", handoff_id="h1")
agent("ho_noid")
agent("ho_bound", [binding("sandbox")], handoff_id="h1")
agent("ho_inherited", [binding("tool_grants", source="inherited")], handoff_id="h1")
agent("ho_custom", [binding("custom")], handoff_id="h1")
agent("ho_unknown", [binding("bogus")], handoff_id="h1")  # not one of the six types
agent("ho_wrongname", [("other.event", {BT: "sandbox"})], handoff_id="h1")
agent("ho_tool", name="execute_tool", handoff_id="h1")
agent("ho_old", ago=OLD, handoff_id="h1")
agent("ho_empty", handoff_id="")  # empty id is absent
for t in ("sandbox", "content_safety", "tool_grants", "retention", "data_security", "custom"):
    agent(f"ho_type_{t}", [binding(t)], handoff_id="h1")  # each of the six clears the rule

# ---- instrumentation_degraded: attempt present, step_index absent, on an execute_tool span
tool("id_fire", tool__attempt="1")
tool("id_ok", tool__attempt="1", step_index="0")
tool("id_untouched")
tool("id_step_only", step_index="3")
tool("id_zero", tool__attempt="0")  # present (even if zero) and no step_index: fires
tool("id_named", name="execute_tool search", tool__attempt="2")
tool("id_old", ago=OLD, tool__attempt="1")
span("id_invoke", "invoke_agent", 60, {f"{T}.run_id": "id_invoke", f"{T}.tool.attempt": "1"})

# ---- dspm_unbound: no data_security binding with required = true
agent("ds_fire")
agent("ds_bound", [binding("data_security", required="true")])
agent("ds_upper", [binding("data_security", required="True")])
agent("ds_notreq", [binding("data_security", required="false")])  # does not satisfy the rule
agent("ds_missingreq", [binding("data_security")])  # no required flag: fires
agent("ds_sandbox", [binding("sandbox", required="true")])
agent("ds_two", [binding("data_security", required="false"), binding("data_security", required="true")])
agent("ds_tool", name="execute_tool")
agent("ds_old", ago=OLD)

# ---- policy_drift: one binding id with more than one sha256 inside one trace (key: trace + id)
agent("pd_fire", [binding("sandbox", bid="b1", sha="A")])
span("pd_fire", "invoke_agent", 50, {}, [binding("sandbox", bid="b1", sha="B")])  # child span
agent("pd_same", [binding("sandbox", bid="b1", sha="A")])
span("pd_same", "invoke_agent", 50, {}, [binding("sandbox", bid="b1", sha="A")])
agent("pd_two", [binding("sandbox", bid="b1", sha="A"), binding("custom", bid="b2", sha="B")])
agent("pd_empty", [binding("sandbox", bid="b1", sha="A")])
span("pd_empty", "invoke_agent", 50, {}, [binding("sandbox", bid="b1", sha="")])  # unknown
span("pd_noid", "invoke_agent", 50, {}, [binding("sandbox", sha="A")])
span("pd_noid", "invoke_agent", 49, {}, [binding("sandbox", sha="B")])
agent("pd_onespan", [binding("sandbox", bid="b1", sha="A"), binding("sandbox", bid="b1", sha="B")])
span("pd_cross_1", "invoke_agent", 50, {}, [binding("sandbox", bid="b1", sha="A")])
span("pd_cross_2", "invoke_agent", 50, {}, [binding("sandbox", bid="b1", sha="B")])
agent("pd_tool", name="execute_tool", events=[binding("sandbox", bid="b1", sha="A")])
span("pd_tool", "execute_tool", 49, {}, [binding("sandbox", bid="b1", sha="B")])
agent("pd_old", [binding("sandbox", bid="b1", sha="A")], ago=OLD)
span("pd_old", "invoke_agent", OLD, {}, [binding("sandbox", bid="b1", sha="B")])
agent("pd_three", [binding("sandbox", bid="b1", sha="A")])
span("pd_three", "invoke_agent", 50, {}, [binding("sandbox", bid="b1", sha="B")])
span("pd_three", "invoke_agent", 40, {}, [binding("sandbox", bid="b1", sha="C")])
agent("pd_noevent")  # no events at all


def key_run(r):
    return r["run_id"]


def key_trace_binding(r):
    return f"{r['TraceId']}/{r['binding_id']}"


PREFIX = {"query": "tl_", "query-retry_storm": "rs_", "query-false_idempotent": "fi_",
          "query-policy_absent": "pa_", "query-handoff_unbound": "ho_",
          "query-instrumentation_degraded": "id_", "query-dspm_unbound": "ds_",
          "query-policy_drift": "pd_"}

# query file -> (key function, set that must fire, {key: {column: value}} extra checks)
CASES = {
    "query": (key_run, {"tl_fire", "tl_window_in", "tl_named", "tl_numeric", "tl_window_out",
                        "tl_broke_out", "tl_edge_five", "tl_short", "tl_pure_between",
                        "tl_reorder", "tl_two_loops"},
              {"tl_fire": {"call_count": 3, "input_fp": "fpA", "step_index": 3},
               "tl_window_in": {"call_count": 3, "input_fp": "x", "step_index": 5},
               "tl_window_out": {"call_count": 3, "input_fp": "x", "step_index": 5},
               "tl_broke_out": {"call_count": 3, "input_fp": "x", "step_index": 10},
               "tl_edge_five": {"call_count": 3, "step_index": 5},
               "tl_short": {"call_count": 3, "step_index": 4},
               "tl_pure_between": {"call_count": 3, "step_index": 5},
               "tl_reorder": {"call_count": 3, "step_index": 3},
               "tl_numeric": {"step_index": 11},
               "tl_two_loops": {"input_fp": "y", "step_index": 10}}),
    "query-retry_storm": (key_run, {"rs_fire", "rs_five", "rs_named", "rs_multi"},
                          {"rs_fire": {"attempt": 4}, "rs_five": {"attempt": 5}}),
    "query-false_idempotent": (key_run, {"fi_fire", "fi_three"},
                               {"fi_fire": {"distinct_outputs": 2, "call_count": 2},
                                "fi_three": {"distinct_outputs": 3}}),
    "query-policy_absent": (key_run, {"pa_fire", "pa_custom", "pa_wrongname", "pa_named", "pa_op"}, {}),
    "query-handoff_unbound": (key_run, {"ho_fire", "ho_unknown", "ho_wrongname"}, {}),
    "query-instrumentation_degraded": (key_run, {"id_fire", "id_zero", "id_named"},
                                       {"id_fire": {"attempt": "1"}}),
    "query-dspm_unbound": (key_run, {"ds_fire", "ds_notreq", "ds_missingreq", "ds_sandbox"}, {}),
    "query-policy_drift": (key_trace_binding, {"pd_fire/b1", "pd_onespan/b1", "pd_three/b1"},
                           {"pd_fire/b1": {"distinct_hashes": 2},
                            "pd_three/b1": {"distinct_hashes": 3}}),
}
# Keys that carry no run id in the output (policy_drift) are matched on trace id; the ids above
# were chosen so a run's trace id equals its run id.


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    n = 0
    for trace, name, ago, attrs, events in rows:
        n += 1
        ev_ts = "[" + ",".join(f"now64(9) - toIntervalSecond({ago})" for _ in events) + "]"
        ev_nm = "[" + ",".join(q(e[0]) for e in events) + "]"
        ev_at = "[" + ",".join(m(e[1]) for e in events) + "]"
        if not events:
            ev_ts, ev_nm, ev_at = (f"CAST([], 'Array(DateTime64(9))')",
                                   "CAST([], 'Array(LowCardinality(String))')",
                                   "CAST([], 'Array(Map(LowCardinality(String), String))')")
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, "
            "SpanAttributes, `Events.Timestamp`, `Events.Name`, `Events.Attributes`) VALUES "
            f"(now64(9) - toIntervalSecond({ago}), {q(trace)}, {q('s%d' % n)}, '', {q(name)}, "
            f"{m(attrs)}, {ev_ts}, {ev_nm}, {ev_at})"
        )
    bad = 0
    for name, (keyf, want, checks) in CASES.items():
        sql = (HERE / f"{name}.sql").read_text()
        out = s.query(sql, "JSONEachRow").bytes().decode().strip().splitlines()
        res = [json.loads(line) for line in out]
        by_key = {}
        for r in res:
            by_key.setdefault(keyf(r), []).append(r)
        # Queries read the whole table, so keep only the cases written for this query; the
        # other queries' spans are ignored here (and are what each query must not match by
        # accident, which the per-query silent cases cover).
        by_key = {k: v for k, v in by_key.items() if k.startswith(PREFIX[name])}
        got = set(by_key)
        problems = []
        if got != want:
            problems.append(f"fired {sorted(got)}, expected {sorted(want)}")
        for k, cols in checks.items():
            for col, val in cols.items():
                vals = [r.get(col) for r in by_key.get(k, [])]
                if not any(str(v) == str(val) for v in vals):
                    problems.append(f"{k}.{col} = {vals}, expected {val}")
        if name == "query" and len(by_key.get("tl_two_loops", [])) != 2:
            problems.append("tl_two_loops should give one row per fingerprint")
        if name == "query-retry_storm" and len(by_key.get("rs_multi", [])) != 1:
            problems.append("rs_multi should give exactly one row")
        bad += bool(problems)
        print(f"{'FAIL' if problems else 'PASS'} {name}: fired {sorted(got)}"
              + ("" if not problems else "\n  " + "\n  ".join(problems)))
    sys.exit(1 if bad else 0)


main()
