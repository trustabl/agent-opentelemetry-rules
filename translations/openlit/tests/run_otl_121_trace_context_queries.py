#!/usr/bin/env python3
"""Run the three OTL-121 trace-context queries (trace_context_in_tool_arguments,
trace_context_not_sent and trace_context_hop_not_joined) against synthetic spans: cases that must
fire, cases that must stay silent, and edge cases. Uses chdb (embedded ClickHouse) with OpenLIT's
own otel_traces definition (assets/clickhouse-init.sh at openlit commit
463a1c1b3cd72a94fab4155efe0f28d90d87fe95, including the Links.* columns; only the TTL clause is
left out).

  python3 translations/openlit/tests/run_otl_121_trace_context_queries.py   # needs: chdb
Exit 0 when every case behaves, 1 otherwise.

Each case uses its own trace id. Span ids repeat across traces on purpose, so a query that matched
a span or a link by span id alone would report the wrong case.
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


def arr(xs):
    return "[" + ",".join(q(x) for x in xs) + "]"


def span(trace, sid, name, parent="", kind="Internal", svc="caller", attrs=None, ago_s=60,
         dur_s=1, links=()):
    """links: (trace_id, span_id) pairs this span links to. svc "" leaves service.name out."""
    rows.append((trace, sid, parent, name, kind, svc, attrs or {}, ago_s, dur_s, list(links)))


def sent(carrier, hop="mcp_server", method="tools/call", tool="search", host="mcp.example.com"):
    a = {"trustabl.trace_context.carrier": carrier}
    for k, v in (("trustabl.trace_context.hop", hop), ("mcp.method.name", method),
                 ("gen_ai.tool.name", tool), ("server.address", host)):
        if v is not None:
            a[k] = v
    return a


# ---------------- A and B: one span each, 60 s old (younger than C's settle_s, so C ignores them)
span("a_mcp", "s1", "tools/call search", kind="Client", attrs=sent("tool_arguments"))   # A fires
span("a_platform", "s1", "execute_tool crm_sync",
     attrs=sent("tool_arguments", "integration_platform", None, "crm_sync",
                "www.workato.com"))                                                     # A fires
span("a_gateway", "s1", "POST", kind="Client",
     attrs=sent("tool_arguments", "gateway", None, None, "gw.example.com"))            # A fires
span("a_other", "s1", "execute_tool lookup",
     attrs=sent("tool_arguments", "other", None, "lookup", "hop.example.com"))         # A fires
span("a_no_hop", "s1", "tools/call search", kind="Client",
     attrs=sent("tool_arguments", hop=None))           # A fires: another producer wrote no hop
span("b_none", "s1", "tools/call search", kind="Client", attrs=sent("none"))            # B fires
span("b_none_platform", "s1", "execute_tool crm_sync",
     attrs=sent("none", "integration_platform", None, "crm_sync", "www.workato.com"))  # B fires
span("s_mcp_meta", "s1", "tools/call search", kind="Client", attrs=sent("mcp_meta"))    # silent
span("s_http_b3", "s1", "POST", kind="Client",       # silent: a b3 header is http_header (M-2)
     attrs=sent("http_header", "gateway", None, None, "kong.example.com"))
span("s_vendor", "s1", "execute_tool crm_sync",
     attrs=sent("vendor_header", "integration_platform", None, "crm_sync", "www.workato.com"))
span("s_unlabelled", "s1", "tools/call search", kind="Client",
     attrs={"mcp.method.name": "tools/call", "server.address": "mcp.example.com"})      # silent
span("s_upper", "s1", "tools/call search", kind="Client", attrs=sent("TOOL_ARGUMENTS"))  # silent
span("s_space", "s1", "tools/call search", kind="Client", attrs=sent(" tool_arguments"))  # silent
span("s_empty", "s1", "tools/call search", kind="Client", attrs=sent(""))               # silent
span("s_upper_none", "s1", "tools/call search", kind="Client", attrs=sent("NONE"))       # silent
span("s_old_args", "s1", "tools/call search", kind="Client", attrs=sent("tool_arguments"),
     ago_s=3 * 86400)                                                         # silent: lookback
span("s_old_none", "s1", "tools/call search", kind="Client", attrs=sent("none"),
     ago_s=3 * 86400)                                                         # silent: lookback

# ---------------- C: candidates ended 599 s ago (past settle_s = 300) unless stated
span("c_alone", "s1", "tools/call search", kind="Client", ago_s=600,
     attrs=sent("mcp_meta"))                                            # fires: no descendant
span("c_own", "s1", "execute_tool search", ago_s=600,
     attrs=sent("http_header", "gateway", None, "search", "gw.example.com"))
span("c_own", "s2", "POST", parent="s1", kind="Client", ago_s=600)      # fires: only the caller
span("c_split", "s1", "execute_tool crm_sync", ago_s=600,
     attrs=sent("vendor_header", "integration_platform", None, "crm_sync", "www.workato.com"))
span("c_split_hop", "h1", "recipe run", kind="Server", svc="workato",
     ago_s=600)                                 # fires: the hop's span is in a new trace, no link
span("c_selflink", "s1", "tools/call search", kind="Client", ago_s=600, attrs=sent("mcp_meta"))
span("c_selflink_back", "h1", "batch", svc="caller", ago_s=600,
     links=[("c_selflink", "s1")])              # fires: the only link is from the caller's service
span("j_child", "s1", "tools/call search", kind="Client", ago_s=600, attrs=sent("mcp_meta"))
span("j_child", "s2", "tools/call search", parent="s1", kind="Server", svc="mcp-server",
     ago_s=600)                                 # silent: the MCP server continued the trace
span("j_grand", "s1", "execute_tool search", ago_s=600,
     attrs=sent("http_header", "gateway", None, "search", "gw.example.com"))
span("j_grand", "s2", "POST", parent="s1", kind="Client", ago_s=600)
span("j_grand", "s3", "handle", parent="s2", kind="Server", svc="upstream",
     ago_s=600)                                 # silent: a grandchild in another service
span("j_link", "s1", "tools/call search", kind="Client", ago_s=600, attrs=sent("mcp_meta"))
span("j_link_hop", "h1", "tools/call search", kind="Server", svc="mcp-server", ago_s=600,
     links=[("j_link", "s1")])                  # silent: another service, another trace, linked
span("j_no_svc", "s1", "tools/call search", kind="Client", svc="", ago_s=600,
     attrs=sent("mcp_meta"))
span("j_no_svc", "s2", "tools/call search", parent="s1", kind="Server", svc="mcp-server",
     ago_s=600)                                 # silent: caller has no service.name, child has one
span("c_none", "s1", "tools/call search", kind="Client", ago_s=600,
     attrs=sent("none"))                        # C silent (B's case); B fires
span("c_args", "s1", "tools/call search", kind="Client", ago_s=600,
     attrs=sent("tool_arguments"))              # C silent (A's case); A fires
span("c_young", "s1", "tools/call search", kind="Client", ago_s=120,
     attrs=sent("mcp_meta"))                    # silent: ended 119 s ago, younger than settle_s
span("c_long", "s1", "tools/call search", kind="Client", ago_s=600, dur_s=400,
     attrs=sent("mcp_meta"))                    # silent: started 600 s ago, ended 200 s ago
span("c_old", "s1", "tools/call search", kind="Client", ago_s=3 * 86400,
     attrs=sent("mcp_meta"))                    # silent: outside the lookback


def chain(trace, depth):
    """A candidate whose only span in another service sits `depth` levels below it."""
    span(trace, "s0", "tools/call search", kind="Client", ago_s=600, attrs=sent("mcp_meta"))
    for d in range(1, depth + 1):
        span(trace, f"s{d}", f"step {d}", parent=f"s{d - 1}", ago_s=600,
             svc="mcp-server" if d == depth else "caller")


chain("d_32", 32)   # silent: the other service is at depth 32, the max_depth cap
chain("d_33", 33)   # fires: the other service is at depth 33, past the cap

A_COLS = ["TraceId", "SpanId", "SpanName", "hop", "mcp_method", "tool_name", "server_address",
          "rule_id", "severity"]
C_COLS = ["TraceId", "SpanId", "SpanName", "hop", "carrier", "mcp_method", "server_address",
          "rule_id", "severity"]


def full(r, cols):
    if any(list(x) != cols for x in r):
        return None
    return sorted(tuple(x[c] for c in cols) for x in r)


A = "trustabl.trace_context_in_tool_arguments"
B = "trustabl.trace_context_not_sent"
C = "trustabl.trace_context_hop_not_joined"
CASES = {
    "trace_context_in_tool_arguments": ("TraceId", {"a_mcp", "a_platform", "a_gateway", "a_other",
                                                    "a_no_hop", "c_args"}),
    "trace_context_not_sent": ("TraceId", {"b_none", "b_none_platform", "c_none"}),
    "trace_context_hop_not_joined": ("TraceId", {"c_alone", "c_own", "c_split", "c_selflink",
                                                  "d_33"}),
}
EXACT = {
    "trace_context_in_tool_arguments": lambda r: full(r, A_COLS) == sorted([
        ("a_mcp", "s1", "tools/call search", "mcp_server", "tools/call", "search",
         "mcp.example.com", A, "medium"),
        ("a_platform", "s1", "execute_tool crm_sync", "integration_platform", "", "crm_sync",
         "www.workato.com", A, "medium"),
        ("a_gateway", "s1", "POST", "gateway", "", "", "gw.example.com", A, "medium"),
        ("a_other", "s1", "execute_tool lookup", "other", "", "lookup", "hop.example.com", A,
         "medium"),
        ("a_no_hop", "s1", "tools/call search", "", "tools/call", "search", "mcp.example.com", A,
         "medium"),
        ("c_args", "s1", "tools/call search", "mcp_server", "tools/call", "search",
         "mcp.example.com", A, "medium"),
    ]),
    "trace_context_not_sent": lambda r: full(r, A_COLS) == sorted([
        ("b_none", "s1", "tools/call search", "mcp_server", "tools/call", "search",
         "mcp.example.com", B, "low"),
        ("b_none_platform", "s1", "execute_tool crm_sync", "integration_platform", "", "crm_sync",
         "www.workato.com", B, "low"),
        ("c_none", "s1", "tools/call search", "mcp_server", "tools/call", "search",
         "mcp.example.com", B, "low"),
    ]),
    "trace_context_hop_not_joined": lambda r: full(r, C_COLS) == sorted([
        ("c_alone", "s1", "tools/call search", "mcp_server", "mcp_meta", "tools/call",
         "mcp.example.com", C, "low"),
        ("c_own", "s1", "execute_tool search", "gateway", "http_header", "", "gw.example.com", C,
         "low"),
        ("c_split", "s1", "execute_tool crm_sync", "integration_platform", "vendor_header", "",
         "www.workato.com", C, "low"),
        ("c_selflink", "s1", "tools/call search", "mcp_server", "mcp_meta", "tools/call",
         "mcp.example.com", C, "low"),
        ("d_33", "s0", "tools/call search", "mcp_server", "mcp_meta", "tools/call",
         "mcp.example.com", C, "low"),
    ]),
}


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    for trace, sid, parent, name, kind, svc, attrs, ago, dur, links in rows:
        res = {"service.name": svc} if svc else {}
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, "
            "SpanKind, ServiceName, ResourceAttributes, SpanAttributes, Duration, `Links.TraceId`, "
            "`Links.SpanId`, `Links.TraceState`, `Links.Attributes`) VALUES "
            f"(now64(9) - toIntervalSecond({ago}), {q(trace)}, {q(sid)}, {q(parent)}, {q(name)}, "
            f"{q(kind)}, {q(svc)}, {m(res)}, {m(attrs)}, {dur * 1_000_000_000}, "
            f"{arr(t for t, _ in links)}, {arr(x for _, x in links)}, {arr('' for _ in links)}, "
            f"[{','.join('map()' for _ in links)}])"
        )
    bad = 0
    for rule, (col, want) in CASES.items():
        path = HERE / f"{rule}.sql"
        if not path.is_file():
            bad += 1
            print(f"FAIL {rule}: {path.name} not found")
            continue
        out = s.query(path.read_text(), "JSONEachRow").bytes().decode().strip().splitlines()
        rows_out = [json.loads(line) for line in out]
        got = {r[col] for r in rows_out}
        try:
            exact = EXACT[rule](rows_out)
        except KeyError as e:
            exact = False
            print(f"   missing column {e}")
        ok = got == want and exact
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {rule}: fired {sorted(got)}, expected {sorted(want)}")
        if not ok:
            print("   rows:", rows_out)
    sys.exit(1 if bad else 0)


main()
