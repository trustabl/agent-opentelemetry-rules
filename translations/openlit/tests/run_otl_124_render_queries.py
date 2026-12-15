#!/usr/bin/env python3
"""Run the two OTL-124 render queries (agent_output_raw_html and agent_link_unchecked_scheme)
against synthetic spans: cases that must fire, cases that must stay silent, and edge cases. Uses
chdb (embedded ClickHouse) with OpenLIT's own otel_traces definition (assets/clickhouse-init.sh at
openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95, including the Events.* columns; only the
TTL clause is left out).

  python3 translations/openlit/tests/run_otl_124_render_queries.py   # needs: chdb
Exit 0 when every case behaves, 1 otherwise.

Each case uses its own trace id, so one table holds all cases and each query is judged on exactly
the traces it must (or must not) report.
"""
import json
import sys
from pathlib import Path

from chdb import session

sys.path.insert(0, str(Path(__file__).resolve().parent))
from openlit_schema import DDL  # noqa: E402

HERE = Path(__file__).resolve().parent.parent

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


def render(surface, origin, mode, link_scheme=None, privilege=None):
    a = {"trustabl.render.surface": surface, "trustabl.render.origin": origin,
         "trustabl.render.mode": mode}
    if link_scheme:
        a["trustabl.render.link_scheme"] = link_scheme
    if privilege:
        a["trustabl.render.renderer_privilege"] = privilege
    return ("trustabl.render", a)


# ---------------- agent_output_raw_html
span("r_fire", "s1", "chat_turn", events=[render("chat_final", "model_output", "raw_html",
                                                 privilege="node_integration")])  # fires
span("r_stream_then_final", "s1", "chat_turn",
     events=[render("chat_stream", "model_output", "text"),
             render("chat_final", "model_output", "raw_html")])                  # fires once (2nd event)
span("r_sanitized", "s1", "chat_turn",
     events=[render("chat_final", "tool_output", "sanitized_html")])            # silent
span("r_text", "s1", "chat_turn", events=[render("chat_final", "model_output", "text")])  # silent
span("r_wrong_event", "s1", "chat_turn",
     events=[("other.event", {"trustabl.render.mode": "raw_html"})])             # silent: wrong name
span("r_split", "s1", "chat_turn",
     events=[("other.event", {"trustabl.render.mode": "raw_html"}),
             render("chat_final", "model_output", "text")])                      # silent: name and
#   raw_html are on different events; the query must tie both to the same event
span("r_old", "s1", "chat_turn", events=[render("chat_final", "model_output", "raw_html")],
     ago_s=3 * 86400)                                                             # silent: outside lookback

# ---------------- agent_link_unchecked_scheme
span("l_fire", "s1", "chat_turn", events=[render("status_link", "agent_reported", "text",
                                                 link_scheme="unchecked")])       # fires
span("l_allowlisted", "s1", "chat_turn", events=[render("status_link", "agent_reported", "text",
                                                        link_scheme="allowlisted")])  # silent
span("l_chat_link", "s1", "chat_turn", events=[render("chat_final", "model_output", "text",
                                                      link_scheme="unchecked")])  # fires: any surface
span("l_inert", "s1", "chat_turn", events=[render("chat_final", "model_output", "text",
                                                  link_scheme="none")])           # silent: links inert

CASES = {
    "agent_output_raw_html": ("TraceId", {"r_fire", "r_stream_then_final"}),
    "agent_link_unchecked_scheme": ("TraceId", {"l_fire", "l_chat_link"}),
}
# Exact rows: which event each query reports, and how many.
EXACT = {
    "agent_output_raw_html": lambda r: sorted(
        (x["TraceId"], x["surface"], x["renderer_privilege"]) for x in r) ==
    sorted([("r_fire", "chat_final", "node_integration"), ("r_stream_then_final", "chat_final", "")]),
    "agent_link_unchecked_scheme": lambda r: sorted((x["TraceId"], x["surface"], x["origin"]) for x in r) ==
    [("l_chat_link", "chat_final", "model_output"), ("l_fire", "status_link", "agent_reported")],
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
