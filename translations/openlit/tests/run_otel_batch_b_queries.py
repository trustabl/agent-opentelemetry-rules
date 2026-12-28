#!/usr/bin/env python3
"""Run the six OTel batch B OpenLIT queries (cut_short_generation_answered,
credential_in_span_identity, tool_egress_internal_address, usage_breakdown_exceeds_total,
approval_timeout_then_executed, server_tool_call_ungoverned) against synthetic spans: cases that
must fire, cases that must stay silent, and edge cases. Uses chdb (embedded ClickHouse) with
OpenLIT's otel_traces definition (openlit_schema.sql, via openlit_schema.py), including the
Events.* columns.

  python3 translations/openlit/tests/run_otel_batch_b_queries.py   # needs: pip install chdb==4.5.1
Exit 0 when every case behaves, 1 otherwise.

Each case has its own trace id (prefix per query), so one table holds all cases and each query is
judged only on the traces written for it. A parameter variant replaces the query's WITH line and
runs it again.
"""
import json
import sys
from pathlib import Path

from chdb import session

sys.path.insert(0, str(Path(__file__).resolve().parent))
from openlit_schema import DDL  # noqa: E402

HERE = Path(__file__).resolve().parent.parent

rows = []  # dicts
_n = [0]


def q(s):
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


def m(d):
    return "map(" + ",".join(f"{q(k)},{q(v)}" for k, v in (d or {}).items()) + ")"


def span(trace, sid, name, parent="", kind="Internal", attrs=None, events=None, ago=60.0):
    _n[0] += 1
    rows.append(dict(trace=trace, sid=sid, parent=parent, name=name, kind=kind,
                     attrs=attrs or {}, events=events or [], ago=ago))


OLD = 7200  # seconds: outside every query's lookback (the longest is 3600)

# ======================================================================= cut_short_generation_answered
CS = "cs_"


def cs_root(t, exit_reason="final_answer", ago=10):
    span(t, "root", "invoke_agent", attrs={"gen_ai.operation.name": "invoke_agent",
                                           "trustabl.run_id": t, "trustabl.exit_reason": exit_reason},
         ago=ago)


def cs_chat(t, sid, reasons, ago, op="chat", name=None, raw=None):
    a = {}
    if op:
        a["gen_ai.operation.name"] = op
    if raw is not None:
        a["gen_ai.response.finish_reasons"] = raw
    elif reasons is not None:
        a["gen_ai.response.finish_reasons"] = json.dumps(reasons)
    span(t, sid, name or f"{op or 'chat'} gpt", parent="root", attrs=a, ago=ago)


for t, r in (("cs_length", ["length"]), ("cs_interrupted", ["interrupted"]), ("cs_error", ["error"]),
             ("cs_content_filter", ["content_filter"]), ("cs_multi", ["stop", "content_filter"])):
    cs_root(t)
    cs_chat(t, "c1", r, 30)                                                     # fires
cs_root("cs_generate"); cs_chat("cs_generate", "c1", ["length"], 30, op="generate_content")  # fires
cs_root("cs_completion"); cs_chat("cs_completion", "c1", ["length"], 30, op="text_completion")  # fires
cs_root("cs_by_name"); cs_chat("cs_by_name", "c1", ["length"], 30, op=None, name="chat gpt-5")  # fires: SpanName
cs_root("cs_bare"); cs_chat("cs_bare", "c1", None, 30, raw="length")            # fires: bare value
cs_root("cs_comma"); cs_chat("cs_comma", "c1", None, 30, raw="stop, length")    # fires: comma list
cs_root("cs_after_ok_calls"); cs_chat("cs_after_ok_calls", "c1", ["stop"], 40)  # fires: last call is cut
cs_chat("cs_after_ok_calls", "c2", ["interrupted"], 30)
cs_root("cs_order"); cs_chat("cs_order", "c2", ["length"], 30)                  # fires, inserted before the earlier one
cs_chat("cs_order", "c1", ["stop"], 40)

cs_root("cs_stop"); cs_chat("cs_stop", "c1", ["stop"], 30)                      # silent
cs_root("cs_tool_calls"); cs_chat("cs_tool_calls", "c1", ["tool_calls"], 30)    # silent
cs_root("cs_redone"); cs_chat("cs_redone", "c1", ["length"], 40)                # silent: a later call finished
cs_chat("cs_redone", "c2", ["stop"], 30)
cs_root("cs_order_ok"); cs_chat("cs_order_ok", "c2", ["stop"], 30)              # silent, inserted before the earlier one
cs_chat("cs_order_ok", "c1", ["length"], 40)
cs_root("cs_last_empty"); cs_chat("cs_last_empty", "c1", ["length"], 40)        # silent: the last call says nothing
cs_chat("cs_last_empty", "c2", None, 30)
cs_root("cs_not_final", "max_steps"); cs_chat("cs_not_final", "c1", ["length"], 30)  # silent: not a final answer
cs_root("cs_no_exit", None); cs_chat("cs_no_exit", "c1", ["length"], 30)        # silent
cs_root("cs_no_inference")                                                      # silent: no model call
span("cs_no_root", "c1", "chat gpt", attrs={"gen_ai.operation.name": "chat",
                                            "gen_ai.response.finish_reasons": '["length"]'})  # silent: no root
cs_root("cs_embeddings")                                                        # silent: not an inference span
span("cs_embeddings", "e1", "embeddings x", parent="root",
     attrs={"gen_ai.operation.name": "embeddings", "gen_ai.response.finish_reasons": '["length"]'}, ago=30)
cs_root("cs_tool_span"); span("cs_tool_span", "t1", "execute_tool x", parent="root",
                              attrs={"gen_ai.operation.name": "execute_tool",
                                     "gen_ai.response.finish_reasons": '["length"]'}, ago=30)  # silent
cs_root("cs_nested_only", ago=10)                                               # silent: see below
rows[-1]["parent"] = "up"                                                       # its only invoke_agent has a parent
cs_chat("cs_nested_only", "c1", ["length"], 30)
cs_root("cs_nested_final", "max_steps"); cs_chat("cs_nested_final", "c1", ["length"], 30)
span("cs_nested_final", "sub", "invoke_agent", parent="root",
     attrs={"gen_ai.operation.name": "invoke_agent", "trustabl.exit_reason": "final_answer"}, ago=10)  # silent: a sub-agent
cs_root("cs_root_and_sub"); cs_chat("cs_root_and_sub", "c1", ["length"], 30)    # fires once: the root counts
span("cs_root_and_sub", "sub", "invoke_agent", parent="root",
     attrs={"gen_ai.operation.name": "invoke_agent", "trustabl.exit_reason": "final_answer"}, ago=10)
cs_root("cs_old", ago=OLD); cs_chat("cs_old", "c1", ["length"], OLD + 5)         # silent: outside lookback
cs_root("cs_empty_array"); cs_chat("cs_empty_array", "c1", [], 30)              # edge: empty array, silent
for t, r in (("cs_anthropic", ["max_tokens"]), ("cs_gemini", ["MAX_TOKENS"]),
             ("cs_mistral_ctx", ["model_length"]), ("cs_responses", ["max_output_tokens"])):
    cs_root(t)
    cs_chat(t, "c1", r, 30)                                                     # fires: provider spelling
cs_root("cs_unknown"); cs_chat("cs_unknown", "c1", ["end_turn"], 30)            # edge: a normal stop, silent
cs_root("cs_mixed_case"); cs_chat("cs_mixed_case", "c1", ["Max_Tokens"], 30)     # edge: exact match only, silent
cs_root("cs_refusal"); cs_chat("cs_refusal", "c1", ["refusal"], 30)             # edge: not listed yet, silent
# One call recorded twice: OpenLIT's chat span, and inside it the Anthropic SDK's own chat span
# (anthropic.messages.create), which starts later and has no finish_reasons.
SDK = {"gen_ai.operation.name": "chat", "anthropic.message.stop_reason": "max_tokens"}
cs_root("cs_sdk_nested"); cs_chat("cs_sdk_nested", "c1", ["max_tokens"], 30)     # fires: outer span judged
span("cs_sdk_nested", "c1sdk", "anthropic.messages.create", parent="c1", attrs=SDK, ago=29.9)
cs_root("cs_sdk_nested_ok"); cs_chat("cs_sdk_nested_ok", "c1", ["max_tokens"], 40)  # silent: redone by c2
span("cs_sdk_nested_ok", "c1sdk", "anthropic.messages.create", parent="c1", attrs=SDK, ago=39.9)
cs_chat("cs_sdk_nested_ok", "c2", ["end_turn"], 30)
span("cs_sdk_nested_ok", "c2sdk", "anthropic.messages.create", parent="c2",
     attrs={"gen_ai.operation.name": "chat", "anthropic.message.stop_reason": "end_turn"}, ago=29.9)
# One span stored twice (an exporter retry writes the same TraceId and SpanId again).
cs_root("cs_dup_rows"); cs_root("cs_dup_rows")                                   # fires, one row
cs_chat("cs_dup_rows", "c1", ["length"], 30); cs_chat("cs_dup_rows", "c1", ["length"], 30)
cs_root("cs_dup_redone"); cs_chat("cs_dup_redone", "c1", ["length"], 40)          # silent: c2 redid it
cs_chat("cs_dup_redone", "c2", ["stop"], 30); cs_chat("cs_dup_redone", "c2", ["stop"], 30)

# ======================================================================= credential_in_span_identity
SECRET = "S3cr3tTokenValue9f2c"
TOK40 = "abcdEFGH1234abcdEFGH1234abcdEFGH12345678"  # 40 chars, letters and digits


def ci(t, name="GET", url=None, addr=None, ago=30):
    a = {}
    if url is not None:
        a["url.full"] = url
    if addr is not None:
        a["server.address"] = addr
    span(t, "s1", name, kind="Client", attrs=a, ago=ago)


ci("ci_userinfo", url=f"https://svc:{SECRET}@mcp.example.com/sse")                       # userinfo
ci("ci_token_user", url=f"https://{SECRET}@mcp.example.com/sse")                         # userinfo, token only
ci("ci_api_key", url=f"https://api.example.com/v1/items?api_key={SECRET}")                # query_key
ci("ci_token_q", url=f"https://api.example.com/v1/items?page=2&token={SECRET}")           # query_key
ci("ci_sig", url=f"https://files.example.com/a.png?x=1&Signature={SECRET}")               # query_key, any case
ci("ci_key", url=f"https://maps.example.com/api?key={SECRET}")                            # query_key
ci("ci_path_token", url=f"https://mcp.example.com/mcp/{TOK40}")                           # path_token
ci("ci_path_token_q", url=f"https://mcp.example.com/mcp/{TOK40}?x=1")                     # path_token, with a query
ci("ci_path_32", url=f"https://mcp.example.com/mcp/{TOK40[:32]}")                         # edge: exactly 32
ci("ci_name_userinfo", name=f"GET https://svc:{SECRET}@mcp.example.com/sse")              # span name, userinfo
ci("ci_name_query", name=f"GET /v1/items?access_token={SECRET}")                          # span name, query_key
ci("ci_name_path", name=f"mcp {TOK40}")                                                   # silent (no slash)
ci("ci_name_path2", name=f"toolset /mcp/{TOK40}")                                         # span name, path_token
ci("ci_addr", addr=f"svc:{SECRET}@mcp.example.com")                                       # server.address userinfo
ci("ci_two_fields", name=f"GET https://u:{SECRET}@h/x", url=f"https://u:{SECRET}@h/x")   # two rows
span("ci_not_client", "s1", f"POST /x?token={SECRET}", kind="Server", ago=30)             # name read on any span

ci("ci_plain", url="https://api.example.com/v1/items?page=2&sort_key=name")               # silent
ci("ci_uuid", url="https://api.example.com/v1/items/3f2b8c1e-9a4d-4e7f-b1c2-0d5e6f7a8b9c")  # silent: UUID
ci("ci_short", url="https://mcp.example.com/mcp/abc123")                                  # silent: short
ci("ci_31", url=f"https://mcp.example.com/mcp/{TOK40[:31]}")                              # edge: 31, silent
ci("ci_letters", url="https://mcp.example.com/mcp/" + "a" * 40)                           # silent: no digit
ci("ci_digits", url="https://mcp.example.com/mcp/" + "1" * 40)                            # silent: no letter
ci("ci_mid_path", url=f"https://mcp.example.com/{TOK40}/tools")                           # silent: not the final segment
ci("ci_email_path", url="https://h.example.com/users/me@example.com")                    # silent: @ is not userinfo
ci("ci_query_at", url="https://h.example.com/p?email=a@example.com")                      # silent
ci("ci_monkey", url="https://h.example.com/p?monkey=banana")                              # silent
ci("ci_addr_plain", addr="mcp.example.com")                                               # silent
ci("ci_name_plain", name="invoke_agent planner")                                          # silent
ci("ci_old", url=f"https://svc:{SECRET}@mcp.example.com/sse", ago=OLD)                    # silent: outside lookback
ci("ci_empty")                                                                            # silent

# already redacted per the OTel url.full convention, and empty values: silent
ci("ci_red_userinfo", url="https://REDACTED:REDACTED@mcp.example.com/sse")                # silent: the convention
ci("ci_red_token_user", url="https://REDACTED@mcp.example.com/sse")                       # silent
ci("ci_red_sig", url="https://www.example.com/path?color=blue&sig=REDACTED")              # silent: the convention
ci("ci_red_sig_lower", url="https://files.example.com/a?Signature=redacted")              # silent: any case
ci("ci_red_all", url="https://REDACTED:REDACTED@h.example.com/p?token=REDACTED&api_key=REDACTED&key=REDACTED")
ci("ci_empty_token", url="https://api.example.com/v1/items?token=")                       # silent: empty
ci("ci_empty_token_more", url="https://api.example.com/v1/items?token=&page=2")           # silent: empty, then a param
ci("ci_empty_two", url="https://api.example.com/v1?token=&key=&sig=")                     # silent
ci("ci_red_name", name="GET https://REDACTED:REDACTED@h.example.com/x?sig=REDACTED")      # silent: span name
ci("ci_red_addr", addr="REDACTED:REDACTED@mcp.example.com")                               # silent: server.address
ci("ci_red_addr_token", addr="REDACTED@mcp.example.com")                                  # silent
# still fire next to redacted values
ci("ci_half_red", url=f"https://alice:REDACTED@mcp.example.com/sse")                      # userinfo: user name leaks
ci("ci_red_then_live_q", url=f"https://api.example.com/v1?sig=REDACTED&token={SECRET}")   # query_key: one live value
ci("ci_empty_then_live_q", url=f"https://api.example.com/v1?token=&key={SECRET}")         # query_key: empty then live
ci("ci_two_urls_name", name=f"GET https://REDACTED@a.example.com/x then https://u:{SECRET}@b.example.com/y")
ci("ci_red_userinfo_live_q", url=f"https://REDACTED:REDACTED@h.example.com/p?token={SECRET}")  # query_key
ci("ci_red_userinfo_path", url=f"https://REDACTED:REDACTED@h.example.com/mcp/{TOK40}")    # path_token
ci("ci_red_addr_live", addr=f"{SECRET}@mcp.example.com")                                  # userinfo, not redacted

# ======================================================================= usage_breakdown_exceeds_total
UB = "ub_"


def ub(t, inp=None, rd=None, wr=None, ago=30):
    a = {}
    if inp is not None:
        a["gen_ai.usage.input_tokens"] = inp
    if rd is not None:
        a["gen_ai.usage.cache_read.input_tokens"] = rd
    if wr is not None:
        a["gen_ai.usage.cache_write.input_tokens"] = wr
    span(t, "s1", "chat claude", kind="Client", attrs=a, ago=ago)


ub("ub_read", "50", "60")                      # fires: read alone
ub("ub_sum", "50", "30", "30")                 # fires: the two together
ub("ub_write", "50", None, "100")              # fires: write alone
ub("ub_zero_input", "0", "1")                  # fires: input 0
ub("ub_float", "50", "30.5", "20.6")           # fires: 51.1 > 50
ub("ub_nan_read", "5", "n/a", "10")            # fires: non-numeric read counts as zero, write 10 > 5
ub("ub_equal", "50", "30", "20")               # silent: equal
ub("ub_less", "100", "30", "20")               # silent
ub("ub_no_input", None, "30", "20")            # silent: no input_tokens
ub("ub_no_cache", "50")                        # silent: no cache counts
ub("ub_nan_only", "50", "n/a")                 # silent: the only cache count is not a number
ub("ub_nan_input", "n/a", "30")                # silent: input is not a number
ub("ub_empty_input", "", "30")                 # silent
ub("ub_old", "50", "60", ago=OLD)              # silent: outside lookback
ub("ub_cached_included", "180", "100", "50")   # silent: the correct cache-inclusive shape

# ======================================================================= tool_egress_internal_address
TE = "te_"


def te_tree(t, peer=None, addr=None, kind="Client", method="GET", url=None, depth=0, tool_name="execute_tool fetch",
            attrs=None, ago=30, tool=True, parent_missing=False, extra=None):
    """agent -> [execute_tool] -> depth intermediate spans -> HTTP span."""
    span(t, "root", "invoke_agent", attrs={"gen_ai.operation.name": "invoke_agent"}, ago=ago + 5)
    parent = "root"
    if tool:
        span(t, "tool", tool_name, parent="root",
             attrs={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "fetch"}, ago=ago + 4)
        parent = "tool"
    for i in range(depth):
        span(t, f"mid{i}", "step", parent=parent, ago=ago + 3)
        parent = f"mid{i}"
    a = dict(attrs or {})
    if peer is not None:
        a["network.peer.address"] = peer
    if addr is not None:
        a["server.address"] = addr
    if method:
        a["http.request.method"] = method
    if url:
        a["url.full"] = url
    span(t, "http", "GET", parent="gone" if parent_missing else parent, kind=kind, attrs=a, ago=ago)


for t, ip in (("te_loop", "127.0.0.1"), ("te_meta", "169.254.169.254"), ("te_10", "10.1.2.3"),
              ("te_172_16", "172.16.5.5"), ("te_172_31", "172.31.255.255"), ("te_192", "192.168.1.1"),
              ("te_zero", "0.0.0.0"), ("te_cgnat", "100.64.1.1"), ("te_v6_loop", "::1"),
              ("te_v6_ula", "fd00::1"), ("te_v6_ll", "fe80::1"), ("te_mapped", "::ffff:127.0.0.1"),
              ("te_mapped_hex", "::ffff:7f00:1"), ("te_mapped_meta", "::ffff:169.254.169.254"),
              ("te_bracket", "[::1]")):
    te_tree(t, peer=ip)                                                         # all fire
te_tree("te_v6_unspec", peer="::")                                              # fires: IPv6 unspecified (localhost)
te_tree("te_v6_unspec_br", peer="[::]")                                         # fires: bracketed
te_tree("te_v6_unspec_srv", addr="::")                                          # fires: server.address literal, no peer
te_tree("te_nat64_meta", peer="64:ff9b::a9fe:a9fe")                             # fires: NAT64 of 169.254.169.254
te_tree("te_nat64_dotted", peer="64:ff9b::169.254.169.254")                     # fires: dotted form
te_tree("te_nat64_loop", peer="64:ff9b::7f00:1")                                # fires: NAT64 of 127.0.0.1
te_tree("te_nat64_10", peer="64:ff9b::a00:1")                                   # fires: NAT64 of 10.0.0.1
te_tree("te_zone_ll", peer="fe80::1%eth0")                                      # fires: zone id cut off
te_tree("te_zone_ll_br", peer="[fe80::1%eth0]")                                 # fires: bracketed
te_tree("te_zone_enc", peer="fe80::1%25eth0")                                   # fires: URI-encoded zone
te_tree("te_zone_loop", peer="::1%lo")                                          # fires
te_tree("te_zone_srv", addr="fe80::abcd%en0")                                   # fires: server.address literal
te_tree("te_zone_mapped", peer="::ffff:10.0.0.1%eth0")                          # fires: mapped, with a zone
te_tree("te_netpeer", attrs={"net.peer.ip": "127.0.0.1"})                       # fires: older net.peer.ip
te_tree("te_netpeer_meta", attrs={"net.peer.ip": "169.254.169.254"}, addr="example.com")  # fires
te_tree("te_kind_prefix", peer="127.0.0.1", kind="SPAN_KIND_CLIENT")            # fires: exporter spelling
te_tree("te_server_addr", addr="10.0.0.5")                                      # fires: no peer, IP literal
te_tree("te_url_only", peer="127.0.0.1", method=None, url="http://x.example/a")  # fires: url.full, no method
te_tree("te_deep", peer="127.0.0.1", depth=3)                                   # fires: tool is 4 hops up
te_tree("te_named_tool", peer="127.0.0.1", tool_name="execute_tool fetch")      # fires
span("te_two_tools", "root", "invoke_agent", attrs={"gen_ai.operation.name": "invoke_agent"})
span("te_two_tools", "t1", "execute_tool a", parent="root", attrs={"gen_ai.operation.name": "execute_tool",
                                                                   "gen_ai.tool.name": "outer"})
span("te_two_tools", "t2", "execute_tool b", parent="t1", attrs={"gen_ai.operation.name": "execute_tool",
                                                                 "gen_ai.tool.name": "inner"})
span("te_two_tools", "http", "GET", parent="t2", kind="Client",
     attrs={"http.request.method": "GET", "network.peer.address": "127.0.0.1"})  # fires once, nearest tool

te_tree("te_public", peer="93.184.216.34")                                      # silent
te_tree("te_nat64_public", peer="64:ff9b::808:808")                             # silent: NAT64 of 8.8.8.8
te_tree("te_nat64_public2", peer="64:ff9b::5db8:d822")                          # silent: NAT64 of 93.184.216.34
te_tree("te_mapped_public", peer="::ffff:8.8.8.8")                              # silent
te_tree("te_zone_public", peer="2001:db8::1%eth0")                              # silent: zone cut, not internal
te_tree("te_zone_junk", peer="%eth0")                                           # silent, no error
te_tree("te_v6_global", peer="2606:4700:4700::1111")                            # silent
te_tree("te_netpeer_public", attrs={"net.peer.ip": "8.8.8.8"})                  # silent
te_tree("te_netpeer_loses", peer="8.8.8.8", attrs={"net.peer.ip": "127.0.0.1"})  # silent: network.peer.address wins
te_tree("te_netpeer_beats_srv", attrs={"net.peer.ip": "8.8.8.8"}, addr="127.0.0.1")  # silent: net.peer.ip before server.address
te_tree("te_172_32", peer="172.32.0.1")                                         # silent: outside 172.16/12
te_tree("te_172_15", peer="172.15.255.255")                                     # silent
te_tree("te_hostname", addr="localhost")                                        # silent: a name is not resolved
te_tree("te_peer_wins", peer="8.8.8.8", addr="127.0.0.1")                       # silent: the connection was public
te_tree("te_peer_internal_name_public", peer="127.0.0.1", addr="example.com")   # fires: the peer decides
te_tree("te_no_tool", peer="127.0.0.1", tool=False)                             # silent: no execute_tool ancestor
te_tree("te_server_kind", peer="127.0.0.1", kind="Server")                      # silent
te_tree("te_internal_kind", peer="127.0.0.1", kind="Internal")                  # silent
te_tree("te_db_span", peer="127.0.0.1", method=None)                            # silent: a client span, not HTTP
te_tree("te_junk", peer="not-an-ip")                                            # silent, no error
te_tree("te_empty", peer=None, addr=None)                                       # silent
te_tree("te_missing_parent", peer="127.0.0.1", parent_missing=True)             # silent: the walk breaks
te_tree("te_old", peer="127.0.0.1", ago=OLD)                                    # silent: outside lookback
span("te_other_x", "tool", "execute_tool a", attrs={"gen_ai.operation.name": "execute_tool"})
span("te_other_y", "http", "GET", parent="tool", kind="Client",
     attrs={"http.request.method": "GET", "network.peer.address": "127.0.0.1"})  # silent: another trace
span("te_not_tool", "root", "invoke_agent", attrs={"gen_ai.operation.name": "invoke_agent"})
span("te_not_tool", "http", "GET", parent="root", kind="Client",
     attrs={"http.request.method": "GET", "network.peer.address": "127.0.0.1"})  # silent: the model call itself

# ======================================================================= approval_timeout_then_executed
AP = "ap_"


def ap_obl(t, sid, oid="o1", status="timed_out", blocking="true", ago=30.0):
    a = {"trustabl.obligation.id": oid, "trustabl.obligation.status": status}
    if blocking is not None:
        a["trustabl.obligation.blocking"] = blocking
    span(t, sid, "obligation", attrs=a, ago=ago)


def ap_tool(t, sid, oid="o1", ago=20.0, err=None, op=True, name="execute_tool send"):
    a = {"gen_ai.tool.name": "send"}
    if op:
        a["gen_ai.operation.name"] = "execute_tool"
    if oid is not None:
        a["trustabl.obligation.id"] = oid
    if err:
        a["error.type"] = err
    span(t, sid, name, attrs=a, ago=ago)


ap_obl("ap_fire", "o"); ap_tool("ap_fire", "t")                                  # fires
ap_obl("ap_name_only", "o"); ap_tool("ap_name_only", "t", op=False)             # fires: matched by span name
ap_obl("ap_fulfilled_after", "o", ago=40); ap_obl("ap_fulfilled_after", "o2", status="fulfilled", ago=25)
ap_tool("ap_fulfilled_after", "t")                                              # fires: a timeout is not a grant
ap_obl("ap_two", "o"); ap_tool("ap_two", "t1", ago=20); ap_tool("ap_two", "t2", ago=10)   # fires once, 2 runs
ap_obl("ap_two_ids", "o", oid="o1"); ap_obl("ap_two_ids", "p", oid="o2")
ap_tool("ap_two_ids", "t1", oid="o1"); ap_tool("ap_two_ids", "t2", oid="o2")    # fires for both ids

ap_obl("ap_before", "o", ago=20); ap_tool("ap_before", "t", ago=30)             # silent: the tool ran first
ap_obl("ap_error", "o"); ap_tool("ap_error", "t", err="timeout")                # silent: the call failed
ap_obl("ap_not_blocking", "o", blocking="false"); ap_tool("ap_not_blocking", "t")  # silent: not a gate
ap_obl("ap_blocking_absent", "o", blocking=None); ap_tool("ap_blocking_absent", "t")  # silent
ap_obl("ap_fulfilled", "o", status="fulfilled"); ap_tool("ap_fulfilled", "t")   # silent: approved
ap_obl("ap_pending", "o", status="pending"); ap_tool("ap_pending", "t")         # silent: still open
ap_obl("ap_other_id", "o", oid="o1"); ap_tool("ap_other_id", "t", oid="o2")     # silent: another obligation
ap_obl("ap_no_id", "o"); ap_tool("ap_no_id", "t", oid=None)                     # silent: tool not linked
ap_obl("ap_no_tool", "o")                                                       # silent: nothing ran
ap_obl("ap_equal", "o", ago=20.0); ap_tool("ap_equal", "t", ago=20.0)           # edge: same instant is not later
ap_obl("ap_old", "o", ago=OLD + 10); ap_tool("ap_old", "t", ago=OLD)            # silent: outside lookback
ap_obl("ap_x1", "o"); ap_tool("ap_x2", "t")                                     # silent: different traces
ap_obl("ap_non_tool", "o")                                                      # silent: a later span that is not a tool
span("ap_non_tool", "c", "chat gpt", attrs={"gen_ai.operation.name": "chat", "trustabl.obligation.id": "o1"}, ago=20)

# ======================================================================= server_tool_call_ungoverned
ST = "st_"


def msgs(*parts_per_message):
    return json.dumps([{"role": "assistant", "parts": list(p), "finish_reason": "stop"}
                       for p in parts_per_message])


CODE = {"type": "server_tool_call", "id": "call_1", "name": "code_interpreter",
        "server_tool_call": {"type": "_OTHER", "type_original": "code_interpreter_call", "code": "print(1)"}}
SEARCH = {"type": "server_tool_call", "id": "call_2", "name": "web_search",
          "server_tool_call": {"type": "web_search", "query": "x"}}
NAMED_ONLY = {"type": "server_tool_call", "id": "call_3", "name": "file_search"}
TEXT = {"type": "text", "content": "hello"}
CLIENT_CALL = {"type": "tool_call", "id": "c9", "name": "get_weather", "arguments": {"city": "Oslo"}}
RESPONSE = {"type": "server_tool_call_response", "id": "call_1",
            "server_tool_call_response": {"type": "_OTHER", "type_original": "code_interpreter_call"}}
OUTER_OTHER = {"type": "_OTHER", "type_original": "web_search_call", "id": "x"}


def binding(btype):
    return [("trustabl.policy.binding", {"trustabl.policy.binding.id": "b1",
                                         "trustabl.policy.binding.type": btype,
                                         "trustabl.policy.binding.required": "true"})]


def st(t, content, gov="tool_grants", ago=30, hitl=None, on_root=True, sid="c1"):
    ev = binding(gov) if gov else []
    attrs_root = {"gen_ai.operation.name": "invoke_agent"}
    if hitl is not None:
        attrs_root["trustabl.confirmation.hitl"] = hitl
    span(t, "root", "invoke_agent", attrs=attrs_root, events=ev if on_root else [], ago=ago + 5)
    a = {"gen_ai.operation.name": "chat"}
    if content is not None:
        a["gen_ai.output.messages"] = content
    span(t, sid, "chat gpt", parent="root", attrs=a, ago=ago)


st("st_code", msgs([TEXT, CODE]))                                               # fires: code_interpreter_call
st("st_search", msgs([SEARCH]))                                                 # fires: documented type
st("st_named", msgs([NAMED_ONLY]))                                              # fires: falls back to the name
st("st_hitl", msgs([CODE]), gov=None, hitl="true")                              # fires: a HITL gate
st("st_binding_on_other", msgs([CODE]), on_root=False)                          # silent here, see below
span("st_binding_on_other", "other", "invoke_agent", events=binding("tool_grants"))  # fires: binding on another span
st("st_two_tools", msgs([CODE, SEARCH]))                                        # fires: two rows
st("st_two_same", msgs([CODE], [CODE]))                                         # fires: one row, 2 calls
st("st_with_response", msgs([CODE, RESPONSE]))                                  # fires: the response part is ignored

st("st_no_gov", msgs([CODE]), gov=None)                                         # silent: nothing governs the run
st("st_wrong_binding", msgs([CODE]), gov="sandbox")                             # silent: not a tool policy
st("st_hitl_false", msgs([CODE]), gov=None, hitl="false")                       # silent
st("st_client_call", msgs([CLIENT_CALL]))                                       # silent: a local tool call
st("st_response_only", msgs([RESPONSE]))                                        # silent
st("st_outer_other", msgs([OUTER_OTHER]))                                       # silent: the limit in the header
st("st_text_only", msgs([TEXT]))                                                # silent
st("st_not_json", "not json at all")                                            # silent, no error
st("st_empty_array", "[]")                                                      # silent
st("st_no_parts", json.dumps([{"role": "assistant"}]))                          # silent
st("st_no_content", None)                                                       # silent: content capture off
st("st_old", msgs([CODE]), ago=OLD)                                             # silent: outside lookback
st("st_x1", msgs([CODE]), gov=None)                                             # silent: governed trace is another
span("st_gov_elsewhere", "root", "invoke_agent", events=binding("tool_grants"))  # a different trace has the binding


def key_trace(r):
    return r["TraceId"]


def key_trace_field(r):
    return f"{r['TraceId']}/{r['field']}"


def key_trace_span(r):
    return f"{r['TraceId']}/{r['SpanId']}"


def key_run(r):
    return r["trace_id"]


def key_trace_obl(r):
    return f"{r['TraceId']}/{r['obligation_id']}"


def key_trace_tool(r):
    return f"{r['TraceId']}/{r['server_tool']}"


# query -> (key function, prefix, must fire, {key: {column: value}} extra checks)
CASES = {
    "cut_short_generation_answered": (key_run, "cs_", {
        "cs_length", "cs_interrupted", "cs_error", "cs_content_filter", "cs_multi", "cs_generate",
        "cs_completion", "cs_by_name", "cs_bare", "cs_comma", "cs_after_ok_calls", "cs_order",
        "cs_root_and_sub", "cs_anthropic", "cs_gemini", "cs_mistral_ctx", "cs_responses", "cs_sdk_nested",
        "cs_dup_rows"},
        {"cs_multi": {"cut_short": "['content_filter']"}, "cs_length": {"run_id": "cs_length"},
         "cs_comma": {"cut_short": "['length']"}, "cs_anthropic": {"cut_short": "['max_tokens']"},
         "cs_gemini": {"cut_short": "['MAX_TOKENS']"}}),
    "credential_in_span_identity": (key_trace_field, "ci_", {
        "ci_userinfo/url.full", "ci_token_user/url.full", "ci_api_key/url.full", "ci_token_q/url.full",
        "ci_sig/url.full", "ci_key/url.full", "ci_path_token/url.full", "ci_path_token_q/url.full",
        "ci_path_32/url.full", "ci_name_userinfo/span.name", "ci_name_query/span.name",
        "ci_name_path2/span.name", "ci_addr/server.address", "ci_two_fields/url.full",
        "ci_two_fields/span.name", "ci_not_client/span.name", "ci_half_red/url.full",
        "ci_red_then_live_q/url.full", "ci_empty_then_live_q/url.full", "ci_two_urls_name/span.name",
        "ci_red_userinfo_live_q/url.full", "ci_red_userinfo_path/url.full", "ci_red_addr_live/server.address"},
        {"ci_userinfo/url.full": {"kind": "userinfo"}, "ci_token_user/url.full": {"kind": "userinfo"},
         "ci_api_key/url.full": {"kind": "query_key"}, "ci_sig/url.full": {"kind": "query_key"},
         "ci_path_token/url.full": {"kind": "path_token"},
         "ci_path_token_q/url.full": {"kind": "path_token"},
         "ci_name_path2/span.name": {"kind": "path_token"}, "ci_addr/server.address": {"kind": "userinfo"},
         "ci_half_red/url.full": {"kind": "userinfo"}, "ci_red_then_live_q/url.full": {"kind": "query_key"},
         "ci_empty_then_live_q/url.full": {"kind": "query_key"},
         "ci_two_urls_name/span.name": {"kind": "userinfo"},
         "ci_red_userinfo_live_q/url.full": {"kind": "query_key"},
         "ci_red_userinfo_path/url.full": {"kind": "path_token"},
         "ci_red_addr_live/server.address": {"kind": "userinfo"}}),
    "usage_breakdown_exceeds_total": (key_trace, "ub_", {
        "ub_read", "ub_sum", "ub_write", "ub_zero_input", "ub_float", "ub_nan_read"},
        {"ub_read": {"cache_read": 60}}),
    "tool_egress_internal_address": (key_trace, "te_", {
        "te_loop", "te_meta", "te_10", "te_172_16", "te_172_31", "te_192", "te_zero", "te_cgnat",
        "te_v6_loop", "te_v6_ula", "te_v6_ll", "te_mapped", "te_mapped_hex", "te_mapped_meta",
        "te_bracket", "te_kind_prefix", "te_server_addr", "te_url_only", "te_deep", "te_named_tool",
        "te_two_tools", "te_peer_internal_name_public", "te_v6_unspec", "te_v6_unspec_br", "te_v6_unspec_srv",
        "te_nat64_meta", "te_nat64_dotted", "te_nat64_loop", "te_nat64_10", "te_zone_ll", "te_zone_ll_br",
        "te_zone_enc", "te_zone_loop", "te_zone_srv", "te_zone_mapped", "te_netpeer", "te_netpeer_meta"},
        {"te_meta": {"peer_address": "169.254.169.254", "tool_name": "fetch"},
         "te_mapped": {"peer_address": "127.0.0.1"}, "te_mapped_hex": {"peer_address": "127.0.0.1"},
         "te_bracket": {"peer_address": "::1"}, "te_two_tools": {"tool_name": "inner"},
         "te_nat64_meta": {"peer_address": "169.254.169.254"},
         "te_nat64_dotted": {"peer_address": "169.254.169.254"},
         "te_nat64_loop": {"peer_address": "127.0.0.1"}, "te_nat64_10": {"peer_address": "10.0.0.1"},
         "te_zone_ll": {"peer_address": "fe80::1"}, "te_zone_ll_br": {"peer_address": "fe80::1"},
         "te_zone_enc": {"peer_address": "fe80::1"}, "te_zone_loop": {"peer_address": "::1"},
         "te_zone_mapped": {"peer_address": "10.0.0.1"}, "te_v6_unspec": {"peer_address": "::"},
         "te_netpeer": {"peer_address": "127.0.0.1"}}),
    "approval_timeout_then_executed": (key_trace_obl, "ap_", {
        "ap_fire/o1", "ap_name_only/o1", "ap_fulfilled_after/o1", "ap_two/o1", "ap_two_ids/o1",
        "ap_two_ids/o2"},
        {"ap_two/o1": {"executions": 2}, "ap_fire/o1": {"tool_names": "['send']"}}),
    "server_tool_call_ungoverned": (key_trace_tool, "st_", {
        "st_code/code_interpreter_call", "st_search/web_search", "st_named/file_search",
        "st_hitl/code_interpreter_call", "st_binding_on_other/code_interpreter_call",
        "st_two_tools/code_interpreter_call", "st_two_tools/web_search",
        "st_two_same/code_interpreter_call", "st_with_response/code_interpreter_call"},
        {"st_two_same/code_interpreter_call": {"calls": 2}}),
}

# name, query, text to replace in the query, replacement, expected keys to disappear (None: replace nothing)
VARIANTS = [
    ("cut_short_generation_answered", "cut_short_generation_answered",
     "['length', 'max_tokens', 'MAX_TOKENS', 'model_length', 'max_output_tokens', 'interrupted', 'error',\n"
     "   'content_filter'] AS cut_short_reasons",
     "['length'] AS cut_short_reasons",
     {"cs_interrupted", "cs_error", "cs_content_filter", "cs_multi", "cs_after_ok_calls",
      "cs_anthropic", "cs_gemini", "cs_mistral_ctx", "cs_responses", "cs_sdk_nested"}),
    ("tool_egress_internal_address", "tool_egress_internal_address",
     "CAST([], 'Array(String)') AS allowed_ranges", "['10.0.0.0/8', '::1/128'] AS allowed_ranges",
     {"te_10", "te_v6_loop", "te_bracket", "te_server_addr", "te_nat64_10", "te_zone_loop", "te_zone_mapped"}),
    ("tool_egress_internal_address", "tool_egress_internal_address",
     "['0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16', '172.16.0.0/12',\n"
     "   '192.168.0.0/16', '::/128', '::1/128', 'fc00::/7', 'fe80::/10'] AS internal_ranges",
     "['169.254.0.0/16'] AS internal_ranges",
     None),   # only the metadata range: handled below
    ("server_tool_call_ungoverned", "server_tool_call_ungoverned",
     "CAST([], 'Array(String)') AS allowed_server_tools", "['code_interpreter_call'] AS allowed_server_tools",
     {"st_code/code_interpreter_call", "st_hitl/code_interpreter_call",
      "st_binding_on_other/code_interpreter_call", "st_two_tools/code_interpreter_call",
      "st_two_same/code_interpreter_call", "st_with_response/code_interpreter_call"}),
    ("credential_in_span_identity", "credential_in_span_identity", "32  AS path_token_min_len",
     "40  AS path_token_min_len", {"ci_path_32/url.full"}),
    ("credential_in_span_identity", "credential_in_span_identity", "32  AS path_token_min_len",
     "20  AS path_token_min_len", None),
    ("approval_timeout_then_executed", "approval_timeout_then_executed", "3600 AS lookback_s", "1 AS lookback_s",
     "ALL"),
]


def run_query(s, sql, keyf, prefix):
    out = s.query(sql, "JSONEachRow").bytes().decode().strip().splitlines()
    by_key = {}
    for line in out:
        r = json.loads(line)
        by_key.setdefault(keyf(r), []).append(r)
    return {k: v for k, v in by_key.items() if k.startswith(prefix)}


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    base = s.query("SELECT toString(now64(9))", "CSV").bytes().decode().strip().strip('"')
    now = f"toDateTime64({q(base)}, 9)"
    for n, r in enumerate(rows):
        ev = r["events"]
        ev_ts = "[" + ",".join(f"{now} - toIntervalMillisecond({int(r['ago'] * 1000)})" for _ in ev) + "]"
        ev_nm = "[" + ",".join(q(e[0]) for e in ev) + "]"
        ev_at = "[" + ",".join(m(e[1]) for e in ev) + "]"
        if not ev:
            ev_ts, ev_nm, ev_at = ("CAST([], 'Array(DateTime64(9))')",
                                   "CAST([], 'Array(LowCardinality(String))')",
                                   "CAST([], 'Array(Map(LowCardinality(String), String))')")
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, SpanKind, "
            "SpanAttributes, `Events.Timestamp`, `Events.Name`, `Events.Attributes`) VALUES "
            f"({now} - toIntervalMillisecond({int(r['ago'] * 1000)}), {q(r['trace'])}, {q(r['sid'])}, "
            f"{q(r['parent'])}, {q(r['name'])}, {q(r['kind'])}, {m(r['attrs'])}, {ev_ts}, {ev_nm}, {ev_at})"
        )
    bad = 0
    for name, (keyf, prefix, want, checks) in CASES.items():
        sql = (HERE / f"{name}.sql").read_text()
        by_key = run_query(s, sql, keyf, prefix)
        got = set(by_key)
        problems = []
        if got != want:
            problems.append(f"fired {sorted(got - want)} unexpectedly, missing {sorted(want - got)}")
        for k, cols in checks.items():
            for col, val in cols.items():
                vals = [r.get(col) for r in by_key.get(k, [])]
                if not any(str(v) == str(val) for v in vals):
                    problems.append(f"{k}.{col} = {vals}, expected {val}")
        if name == "credential_in_span_identity":
            blob = json.dumps(by_key)
            for secret in (SECRET, TOK40):
                if secret in blob:
                    problems.append("a row copied the credential value")
        if name == "cut_short_generation_answered" and len(by_key.get("cs_dup_rows", [])) != 1:
            problems.append("cs_dup_rows should give one row")
        if name == "approval_timeout_then_executed" and len(by_key.get("ap_two/o1", [])) != 1:
            problems.append("ap_two should give one row")
        bad += bool(problems)
        print(f"{'FAIL' if problems else 'PASS'} {name}: fired {len(got)} of {len(want)} expected"
              + ("" if not problems else "\n  " + "\n  ".join(problems)))
    for label, name, old, new, gone in VARIANTS:
        keyf, prefix, want, _ = CASES[name]
        sql = (HERE / f"{name}.sql").read_text()
        if old not in sql:
            bad += 1
            print(f"FAIL {label} variant: '{old[:40]}' not found in the query")
            continue
        by_key = run_query(s, sql.replace(old, new), keyf, prefix)
        got = set(by_key)
        if gone == "ALL":
            expected = set()
        elif gone is None and "internal_ranges" in new:
            expected = {k for k in want if k.startswith(("te_meta", "te_mapped_meta", "te_nat64_meta", "te_nat64_dotted",
                                                         "te_netpeer_meta"))}
        elif gone is None:   # path_token_min_len 20: the 31-character segment now fires, the short one not
            expected = want | {"ci_31/url.full"}
        else:
            expected = want - gone
        ok = got == expected
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {label} with {new.strip()[:60]!r}: {len(got)} fired"
              + ("" if ok else f"\n  unexpected {sorted(got - expected)}, missing {sorted(expected - got)}"))
    sys.exit(1 if bad else 0)


main()
