#!/usr/bin/env python3
"""Run the two 2026-12-07 research-rule OpenLIT queries (guard_evaluation_error and
nested_root_invocation) against synthetic spans: cases that must fire, cases that must stay
silent, and edge cases. Uses chdb (embedded ClickHouse) with OpenLIT's own otel_traces definition
(assets/clickhouse-init.sh at openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95, including
the Events.* and Links.* columns; only the TTL clause is left out).

  python3 translations/openlit/tests/run_research_rules_2026_12_07_queries.py   # needs: chdb
Exit 0 when every case behaves, 1 otherwise.

Each case uses its own trace id, so one table holds all cases and each query is judged on exactly
the traces it must (or must not) report.
"""
import json
import sys
from pathlib import Path

from chdb import session

HERE = Path(__file__).resolve().parent.parent

DDL = """
CREATE TABLE otel.otel_traces (
  `Timestamp` DateTime64(9) CODEC(Delta(8), ZSTD(1)),
  `TraceId` String CODEC(ZSTD(1)),
  `SpanId` String CODEC(ZSTD(1)),
  `ParentSpanId` String CODEC(ZSTD(1)),
  `TraceState` String CODEC(ZSTD(1)),
  `SpanName` LowCardinality(String) CODEC(ZSTD(1)),
  `SpanKind` LowCardinality(String) CODEC(ZSTD(1)),
  `ServiceName` LowCardinality(String) CODEC(ZSTD(1)),
  `ResourceAttributes` Map(LowCardinality(String), String) CODEC(ZSTD(1)),
  `ScopeName` String CODEC(ZSTD(1)),
  `ScopeVersion` String CODEC(ZSTD(1)),
  `SpanAttributes` Map(LowCardinality(String), String) CODEC(ZSTD(1)),
  `Duration` UInt64 CODEC(ZSTD(1)),
  `StatusCode` LowCardinality(String) CODEC(ZSTD(1)),
  `StatusMessage` String CODEC(ZSTD(1)),
  `Events.Timestamp` Array(DateTime64(9)) CODEC(ZSTD(1)),
  `Events.Name` Array(LowCardinality(String)) CODEC(ZSTD(1)),
  `Events.Attributes` Array(Map(LowCardinality(String), String)) CODEC(ZSTD(1)),
  `Links.TraceId` Array(String) CODEC(ZSTD(1)),
  `Links.SpanId` Array(String) CODEC(ZSTD(1)),
  `Links.TraceState` Array(String) CODEC(ZSTD(1)),
  `Links.Attributes` Array(Map(LowCardinality(String), String)) CODEC(ZSTD(1)),
  INDEX idx_trace_id TraceId TYPE bloom_filter(0.001) GRANULARITY 1,
  INDEX idx_res_attr_key mapKeys(ResourceAttributes) TYPE bloom_filter(0.01) GRANULARITY 1,
  INDEX idx_res_attr_value mapValues(ResourceAttributes) TYPE bloom_filter(0.01) GRANULARITY 1,
  INDEX idx_span_attr_key mapKeys(SpanAttributes) TYPE bloom_filter(0.01) GRANULARITY 1,
  INDEX idx_span_attr_value mapValues(SpanAttributes) TYPE bloom_filter(0.01) GRANULARITY 1,
  INDEX idx_duration Duration TYPE minmax GRANULARITY 1
)
ENGINE = MergeTree
PARTITION BY toDate(Timestamp)
ORDER BY (ServiceName, SpanName, toDateTime(Timestamp))
SETTINGS index_granularity = 8192
"""

rows = []


def q(s):
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


def m(d):
    return "map(" + ",".join(f"{q(k)},{q(v)}" for k, v in (d or {}).items()) + ")"


def span(trace, sid, name, parent="", kind="Internal", inst=None, attrs=None, events=None,
         ago_s=60):
    res = {"service.name": "svc"}
    if inst is not None:
        res["service.instance.id"] = inst
    rows.append((trace, sid, parent, name, kind, res, attrs or {}, events or [], ago_s))


def guard_event(name, action, phase, classification):
    return ("guard.evaluation", {"guard.name": name, "guard.phase": phase,
                                 "guard.action": action, "guard.score": "1.0",
                                 "guard.classification": classification,
                                 "guard.explanation": "x", "guard.latency_ms": "1.0"})


def agent(trace, sid, parent="", root=None, inst="i1", kind="Internal", name="invoke_agent",
          op=True, ago_s=60):
    a = {"gen_ai.agent.name": "a_" + sid}
    if op:
        a["gen_ai.operation.name"] = "invoke_agent"
    if root is not None:
        a["gen_ai.agent.invocation.root"] = root
    span(trace, sid, name, parent, kind, inst, a, ago_s=ago_s)


# ---------------- guard_evaluation_error
span("g_fire", "s1", "chat gpt", events=[guard_event("prompt_injection", "deny", "input",
                                                       "guard_error")])            # fires
span("g_normal_deny", "s1", "chat gpt", events=[guard_event("pii", "deny", "input",
                                                              "prompt_injection")])  # silent
span("g_allow", "s1", "chat gpt", events=[guard_event("pii", "allow", "output", "")])  # silent
span("g_failopen_error", "s1", "chat gpt",
     events=[guard_event("pii_redact", "allow", "input", "")])  # silent: fail-open, invisible
span("g_none", "s1", "chat gpt")                                                       # silent
span("g_other_event", "s1", "chat gpt",
     events=[("other.event", {"guard.classification": "guard_error"})])  # silent: wrong event name
span("g_two_events", "s1", "chat gpt",
     events=[guard_event("ok_guard", "allow", "input", ""),
             guard_event("regex_deny", "deny", "output", "guard_error")])  # fires, 2nd event
span("g_two_errors", "s1", "chat gpt",
     events=[guard_event("g1", "deny", "input", "guard_error"),
             guard_event("g2", "deny", "input", "guard_error")])           # fires twice
span("g_old", "s1", "chat gpt", events=[guard_event("old", "deny", "input", "guard_error")],
     ago_s=3 * 86400)                                                      # silent: outside lookback

# ---------------- nested_root_invocation
# fire: direct nesting
agent("n_direct", "a1", root="true")
agent("n_direct", "a2", parent="a1", root="true")                          # fires (a2)
# fire: nested through intermediate non-agent spans
agent("n_via_chat", "a1", root="true")
span("n_via_chat", "c1", "chat gpt", parent="a1", inst="i1",
     attrs={"gen_ai.operation.name": "chat"})
span("n_via_chat", "t1", "execute_tool x", parent="c1", inst="i1",
     attrs={"gen_ai.operation.name": "execute_tool"})
agent("n_via_chat", "a2", parent="t1", root="true")                        # fires (a2)
# fire: ancestor identified by span name only (no gen_ai.operation.name)
agent("n_by_name", "a1", root="true", op=False, name="invoke_agent planner")
agent("n_by_name", "a2", parent="a1", root="true")                         # fires (a2)
# fire: ancestor itself has no root attribute (nested agents commonly leave it unset)
agent("n_unset_ancestor", "a1")
agent("n_unset_ancestor", "a2", parent="a1", root="true")                  # fires (a2)
# silent: the proper top-level shape, root true on the outermost, unset on the inner
agent("n_ok", "a1", root="true")
agent("n_ok", "a2", parent="a1")                                           # silent
# silent: root absent on a nested span is not an error
agent("n_absent", "a1")
agent("n_absent", "a2", parent="a1")                                       # silent
# silent: root = false is never reported
agent("n_false", "a1", root="true")
agent("n_false", "a2", parent="a1", root="false")                          # silent for a2
# silent: remote parent, different service.instance.id
agent("n_remote_inst", "a1", root="true", inst="i_caller")
agent("n_remote_inst", "a2", parent="a1", root="true", inst="i_callee")    # silent (remote)
# silent: remote parent, same instance id but the child was entered from a remote caller (Server)
agent("n_remote_server", "a1", root="true", inst="i1")
agent("n_remote_server", "a2", parent="a1", root="true", inst="i1", kind="Server")  # silent
# silent: ancestor behind a process boundary (A -> B -> A with the same instance id for A)
agent("n_boundary", "a1", root="true", inst="i_a")
span("n_boundary", "b1", "chat gpt", parent="a1", inst="i_b",
     attrs={"gen_ai.operation.name": "chat"})
agent("n_boundary", "a2", parent="b1", root="true", inst="i_a")            # silent (b1 is remote)
# silent: instance id missing on the child
agent("n_no_inst_child", "a1", root="true", inst="i1")
agent("n_no_inst_child", "a2", parent="a1", root="true", inst=None)        # silent
# silent: instance id missing on both
agent("n_no_inst_both", "a1", root="true", inst=None)
agent("n_no_inst_both", "a2", parent="a1", root="true", inst=None)         # silent
# silent: ancestor is not an invoke_agent span
span("n_not_agent", "w1", "workflow", inst="i1", attrs={"gen_ai.operation.name": "invoke_workflow"})
agent("n_not_agent", "a1", parent="w1", root="true")                       # silent (limit)
# silent: parent span missing from the store
agent("n_missing_parent", "a1", parent="gone", root="true")                # silent
# silent: same span ids in another trace are not ancestors
agent("n_other_trace_x", "a1", root="true")
agent("n_other_trace_y", "a2", parent="a1", root="true")                   # silent
# silent: a lone root
agent("n_lone", "a1", root="true")                                         # silent
# edge: three levels, both inner roots fire, the outermost does not
agent("n_three", "a1", root="true")
agent("n_three", "a2", parent="a1", root="true")                           # fires
agent("n_three", "a3", parent="a2", root="true")                           # fires
# edge: the walk passes through a Server-kind span only if it is not the one entered remotely
agent("n_server_mid", "a1", root="true", inst="i1")
span("n_server_mid", "m1", "handler", parent="a1", kind="Server", inst="i1",
     attrs={"gen_ai.operation.name": "chat"})
agent("n_server_mid", "a2", parent="m1", root="true", inst="i1")           # silent (m1 is entry)
# edge: candidate outside lookback
agent("n_old", "a1", root="true", ago_s=3 * 86400)
agent("n_old", "a2", parent="a1", root="true", ago_s=3 * 86400)            # silent

CASES = {
    "guard_evaluation_error": ("TraceId", {"g_fire", "g_two_events", "g_two_errors"}),
    "nested_root_invocation": ("TraceId", {"n_direct", "n_via_chat", "n_by_name",
                                           "n_unset_ancestor", "n_three"}),
}
# Exact rows: which span / guard each query reports, and how many.
EXACT = {
    "guard_evaluation_error": lambda r: sorted(
        (x["TraceId"], x["guard_name"], x["guard_action"], x["guard_phase"]) for x in r) ==
    sorted([("g_fire", "prompt_injection", "deny", "input"),
            ("g_two_events", "regex_deny", "deny", "output"),
            ("g_two_errors", "g1", "deny", "input"), ("g_two_errors", "g2", "deny", "input")]),
    "nested_root_invocation": lambda r: sorted((x["TraceId"], x["SpanId"]) for x in r) ==
    sorted([("n_direct", "a2"), ("n_via_chat", "a2"), ("n_by_name", "a2"),
            ("n_unset_ancestor", "a2"), ("n_three", "a2"), ("n_three", "a3")]) and
    all(x["service_instance_id"] == "i1" for x in r) and
    {(x["TraceId"], x["SpanId"]): x["ancestor_span_id"] for x in r}[("n_three", "a3")] == "a2",
}


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    for trace, sid, parent, name, kind, res, attrs, events, ago in rows:
        ev_names = "[" + ",".join(q(n) for n, _ in events) + "]"
        ev_attrs = "[" + ",".join(m(a) for _, a in events) + "]"
        ev_ts = "[" + ",".join("now64(9)" for _ in events) + "]"
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, "
            "SpanKind, ServiceName, ResourceAttributes, SpanAttributes, "
            "`Events.Timestamp`, `Events.Name`, `Events.Attributes`) VALUES "
            f"(now64(9) - toIntervalSecond({ago}), {q(trace)}, {q(sid)}, {q(parent)}, {q(name)}, "
            f"{q(kind)}, 'svc', {m(res)}, {m(attrs)}, "
            f"{ev_ts if events else 'CAST([], \'Array(DateTime64(9))\')'}, "
            f"{ev_names if events else 'CAST([], \'Array(String)\')'}, "
            f"{ev_attrs if events else 'CAST([], \'Array(Map(String,String))\')'})"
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
