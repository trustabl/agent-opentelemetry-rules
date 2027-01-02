#!/usr/bin/env python3
"""Run the four OTel batch I OpenLIT queries (soft_tool_failure_answered, empty_tool_result_answered,
next_page_not_fetched, side_effect_retried_after_unknown_outcome) against synthetic spans: cases that
must fire, cases that must stay silent, and edge cases. Uses chdb (embedded ClickHouse) with
OpenLIT's otel_traces definition (openlit_schema.sql, via openlit_schema.py).

  python3 translations/openlit/tests/run_otel_batch_i_queries.py   # needs: pip install chdb==4.5.1
Exit 0 when every case behaves, 1 otherwise.

Within each query the cases are grouped by the reviewer questions that apply to that rule: the ones
asked of earlier rules in PRs #25, #27, #29 and #30 (is a run judged per agent, or why not; is a call
counted once; should it be shadow; does correct behaviour that looks like the failure stay silent;
providers' and frameworks' spellings; content capture off; a run still in progress). A question that
does not apply to a rule is not asked of it.

Each case has its own trace id (prefix per query), so one table holds all cases and each query is
judged only on the traces written for it. A parameter variant replaces text in the query's WITH
line and runs it again. Every case is run twice: with the current analyzer and with the old one
(allow_experimental_analyzer = 0).
"""
import json
import sys
from pathlib import Path

from chdb import session

sys.path.insert(0, str(Path(__file__).resolve().parent))
from openlit_schema import DDL  # noqa: E402

HERE = Path(__file__).resolve().parent.parent

rows = []
OLD = 7200  # seconds: outside the queries' lookback (600)


def q(s):
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n") + "'"


def m(d):
    return "map(" + ",".join(f"{q(k)},{q(v)}" for k, v in (d or {}).items()) + ")"


def span(trace, sid, name, parent="", attrs=None, ago=60.0, status="", message=""):
    rows.append(dict(trace=trace, sid=sid, parent=parent, name=name, attrs=attrs or {}, ago=ago,
                     status=status or "STATUS_CODE_UNSET", message=message))


def agent(t, sid, agent_id, parent="", ago=90, name=None, status="", labels=None):
    """An agent run as OpenLIT 1.45.1 writes it: invoke_agent with gen_ai.agent.id and the name, and
    an unnamed turn span under it. With parent "" it is the trace's root. Returns the turn's id."""
    span(t, sid, f"invoke_agent {name or agent_id}", parent=parent, ago=ago, status=status,
         attrs={"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.id": agent_id,
                "gen_ai.agent.name": name or agent_id, **(labels or {})})
    span(t, sid + "_turn", "invoke_agent", parent=sid, attrs={"gen_ai.operation.name": "invoke_agent"},
         ago=ago - 0.1)
    return sid + "_turn"


def chat(t, sid, parent, ago=50, text="Here is what I found.", calls=(), finish=None, capture=True, status=""):
    """An inference span. calls: tool names asked for (then the finish reason is tool_calls)."""
    parts = [{"type": "tool_call", "id": f"c_{sid}_{i}", "name": n, "arguments": {}} for i, n in enumerate(calls)]
    if text is not None and not calls:
        parts.append({"type": "text", "content": text})
    fin = finish or ("tool_calls" if calls else "stop")
    attrs = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "gpt-4o",
             "gen_ai.response.finish_reasons": json.dumps([fin])}
    if capture:
        attrs["gen_ai.output.messages"] = json.dumps([{"role": "assistant", "parts": parts, "finish_reason": fin}])
    span(t, sid, "chat gpt-4o", parent=parent, attrs=attrs, ago=ago, status=status or "STATUS_CODE_OK")


def tool(t, sid, name, parent, ago=59, args=None, result=None, error=None, labels=None, status=None, op=True,
         message=""):
    attrs = {"gen_ai.tool.name": name}
    if op:  # op=False: no gen_ai.operation.name, the operation comes from SpanName
        attrs["gen_ai.operation.name"] = "execute_tool"
    if args is not None:
        attrs["gen_ai.tool.call.arguments"] = args
    if result is not None:
        attrs["gen_ai.tool.call.result"] = result
    if error:
        attrs["error.type"] = error
    attrs.update(labels or {})
    span(t, sid, f"execute_tool {name}", parent=parent, attrs=attrs, ago=ago, message=message,
         status=status or ("STATUS_CODE_ERROR" if error else "STATUS_CODE_OK"))


def run(t, result, name="lookup", answer="Here is what I found.", ago=60, **kw):
    """One agent run: a tool call with `result`, then the final answer."""
    turn = agent(t, "ag", "support", ago=ago + 30)
    tool(t, "t1", name, turn, ago=ago, result=result, **kw)
    chat(t, "c_end", turn, ago=ago - 10, text=answer)
    return turn


# ======================================================================= soft_tool_failure_answered
def mcp_call(t, sid, parent, tool_name, is_error, ago, semconv=False):
    """An MCP tools/call as OpenLIT 1.45.1 with the MCP Python SDK 2.x writes it (semconv=False): its
    span "mcp tools/call" with the payloads (is_error, not isError, so OpenLIT sets no status), its
    second span inside with a placeholder payload, and the SDK's own span deeper down, ERROR with
    error.type tool_error on isError. semconv=True: one span as the MCP semantic conventions name it."""
    if semconv:
        span(t, sid, f"tools/call {tool_name}", parent=parent, ago=ago,
             status="STATUS_CODE_ERROR" if is_error else "STATUS_CODE_OK",
             attrs={"mcp.method.name": "tools/call", **({"error.type": "tool_error"} if is_error else {})})
        return
    req = json.dumps({"method": "call_tool", "params": {"args": [tool_name, {"order_id": "7"}]}})
    resp = json.dumps({"meta": None, "content": ["type='text' text='Error executing tool'"],
                       "structured_content": None, "is_error": is_error, "result_type": "complete"})
    base = {"mcp.operation.name": "tools_call", "mcp.system": "mcp", "mcp.request.payload": req}
    span(t, sid, "mcp tools/call", parent=parent, ago=ago, attrs={**base, "mcp.response.payload": resp})
    span(t, sid + "_in", "mcp tools/call", parent=sid, ago=ago - 0.01,
         attrs={**base, "mcp.response.payload": json.dumps({"type": "mcp_coroutine", "function": "call_tool"})})
    span(t, sid + "_tr", "mcp transport/request", parent=sid + "_in", ago=ago - 0.02,
         attrs={"mcp.method": "send_request", "mcp.system": "mcp"})
    span(t, sid + "_sdk", f"MCP send tools/call {tool_name}", parent=sid + "_tr", ago=ago - 0.03,
         status="STATUS_CODE_ERROR" if is_error else "STATUS_CODE_UNSET",
         attrs={"mcp.method.name": "tools/call", **({"error.type": "tool_error"} if is_error else {})})


# Does a failure that error.type does not show, followed by an answer, fire? (each way a result says so)
run("sf_success_false", '{"success": false, "error": "card declined"}')      # fires: result
run("sf_is_error", '{"content": [{"type": "text", "text": "rate limit"}], "isError": true}')  # fires
run("sf_ok_false", '{"ok": false, "error": "channel_not_found"}')            # fires (Slack's envelope)
run("sf_error_object", '{"error": {"code": 404, "message": "Not found"}}')   # fires
run("sf_text_error", "Error: customer 42 not found")                         # fires
run("sf_traceback", "Traceback (most recent call last):\n  File \"x.py\", line 1")  # fires
run("sf_status_only", None, status="STATUS_CODE_ERROR", message="upstream 502")  # fires: status
run("sf_label", '{"orders": [1]}', labels={"trustabl.tool.error_class": "5xx"})  # fires: label
run("sf_by_name", '{"success": false}', op=False)                            # fires: op from SpanName
# MCP: OpenLIT 1.45.1 misses is_error; the SDK's own span has error.type = tool_error
t = "sf_mcp"
turn = agent(t, "ag", "support")
mcp_call(t, "m1", turn, "refund", True, ago=60)
chat(t, "c_end", turn, ago=50)                                               # fires once: one call
t = "sf_mcp_ok"
turn = agent(t, "ag", "support")
mcp_call(t, "m1", turn, "lookup", False, ago=60)
chat(t, "c_end", turn, ago=50)                                               # silent
t = "sf_mcp_semconv"
turn = agent(t, "ag", "support")
mcp_call(t, "m1", turn, "refund", True, ago=60, semconv=True)
chat(t, "c_end", turn, ago=50)                                               # fires: tools/call span
t = "sf_mcp_execute_tool"                  # silent: an execute_tool span with error.type is the other rule's
turn = agent(t, "ag", "support")
span(t, "m1", "tools/call refund", parent=turn, ago=60, status="STATUS_CODE_ERROR",
     attrs={"mcp.method.name": "tools/call", "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "refund", "error.type": "_OTHER"})
chat(t, "c_end", turn, ago=50)
# Not a duplicate of tool_error_result_answered
run("sf_error_type", '{"success": false}', error="ToolError")                # silent: error.type set
# Is it per run, not per agent?
t = "sf_subagent"                                                            # fires: a worker's failure
orch = agent(t, "o", "orchestrator", ago=100)
w = agent(t, "w", "worker", parent=orch, ago=90)
tool(t, "t1", "refund", w, ago=85, result='{"success": false}')
chat(t, "c_w", w, ago=80, text="Refund could not be made.")
chat(t, "c_end", orch, ago=70, text="Your refund is on its way.")
# Is each call counted once?
run("sf_dup_rows", '{"success": false}')                                     # fires once: stored twice
tool("sf_dup_rows", "t1", "lookup", "ag_turn", ago=60, result='{"success": false}')
t = "sf_nested_app_span"                                                     # fires: app's span inside is
turn = agent(t, "ag", "support")                                            #   the same call, not a success
tool(t, "t1", "lookup", turn, ago=60, result='{"success": false}')
tool(t, "t1in", "lookup", "t1", ago=59.9)
chat(t, "c_end", turn, ago=50)
# Does correct behaviour that looks like it stay silent?
t = "sf_resolved"
turn = agent(t, "ag", "support")
tool(t, "t1", "lookup", turn, ago=70, result='{"success": false}')
tool(t, "t2", "lookup", turn, ago=60, result='{"success": true, "orders": [1]}')
chat(t, "c_end", turn, ago=50)                                               # silent: retried and worked
t = "sf_other_tool_ok"
turn = agent(t, "ag", "support")
tool(t, "t1", "refund", turn, ago=70, result='{"success": false}')
tool(t, "t2", "lookup", turn, ago=60, result='{"success": true}')
chat(t, "c_end", turn, ago=50)                                               # fires: refund never worked
run("sf_success_true", '{"success": true, "error": null}')                   # silent
run("sf_ok_with_error", '{"ok": true, "error": "partial", "data": [1]}')     # silent: ok wins
run("sf_ok_true_error_only", '{"ok": true, "error": "partial"}')            # silent: ok true wins
run("sf_label_empty", '{"orders": []}', labels={"trustabl.tool.error_class": "empty"})  # silent: the empty rule's
run("sf_error_blank", '{"error": "", "data": [1]}')                          # silent
run("sf_error_null", '{"error": null, "data": [1]}')                         # silent
run("sf_job_status", '{"job": 7, "status": "failed", "error": "OOM"}', name="get_job")  # silent: not an envelope
run("sf_error_envelope", '{"error": "customer not found", "code": 404}')     # fires: an error envelope
run("sf_status_lookup", '{"job": 7, "status": "failed"}', name="get_job")    # silent: default
run("sf_nested_status", '{"items": [{"status": "error", "success": false}]}')  # silent: not top level
run("sf_text_mention", "No error found. The last job failed: see log.")      # silent: not at the start
run("sf_ok", '{"orders": [1, 2]}')                                           # silent
# Did the run answer?
run("sf_root_error", '{"success": false}')                                  # silent: run ended in error
rows[-4]["status"] = "STATUS_CODE_ERROR"  # the root span of sf_root_error
t = "sf_asks_tools"
turn = agent(t, "ag", "support")
tool(t, "t1", "lookup", turn, ago=60, result='{"success": false}')
chat(t, "c_end", turn, ago=50, calls=["lookup"])                             # silent: cut off, no answer
t = "sf_last_error"
turn = agent(t, "ag", "support")
tool(t, "t1", "lookup", turn, ago=60, result='{"success": false}')
chat(t, "c_end", turn, ago=50, status="STATUS_CODE_ERROR")                   # silent
t = "sf_exit_budget"
turn = agent(t, "ag", "support", labels={"trustabl.exit_reason": "budget_stop"})
tool(t, "t1", "lookup", turn, ago=60, result='{"success": false}')
chat(t, "c_end", turn, ago=50)                                               # silent: not a final answer
t = "sf_exit_final"
turn = agent(t, "ag", "support", labels={"trustabl.exit_reason": "final_answer"})
tool(t, "t1", "lookup", turn, ago=60, result='{"success": false}')
chat(t, "c_end", turn, ago=50)                                               # fires
t = "sf_in_progress"                                                          # silent: no root yet
tool(t, "t1", "lookup", "root_not_exported", ago=60, result='{"success": false}')
chat(t, "c_end", "root_not_exported", ago=50)
t = "sf_answer_first"
turn = agent(t, "ag", "support")
chat(t, "c_end", turn, ago=60)
tool(t, "t1", "lookup", turn, ago=50, result='{"success": false}')          # silent: failure after answer
t = "sf_answer_uncaptured"
turn = agent(t, "ag", "support")
tool(t, "t1", "lookup", turn, ago=60, result='{"success": false}')
chat(t, "c_end", turn, ago=50, capture=False)                                # fires: stop reason is enough
# Content capture off
run("sf_no_capture", None)                                                   # silent: nothing to read
# The basics
run("sf_old", '{"success": false}', ago=OLD)                                 # silent: outside lookback


def key_trace_tool(r):
    return f"{r['trace_id']}/{r['tool_name']}"


# ======================================================================= empty_tool_result_answered
# Does an empty result followed by an answer fire?
run("et_list", '{"results": [], "total": 0}', name="search_orders")         # fires: list
run("et_bare", "[]", name="search_orders")                                   # fires
run("et_items", '{"items": []}', name="search_orders")                       # fires
run("et_label", '{"x": 1}', name="search_orders", labels={"trustabl.tool.error_class": "empty"})  # fires
run("et_blank_read", "", name="get_note", labels={"trustabl.tool.side_effect": "read"})  # fires: blank
run("et_null_pure", "null", name="get_note", labels={"trustabl.tool.side_effect": "pure"})  # fires
run("et_by_name", '{"results": []}', name="search_orders", op=False)        # fires
run("et_answer_uncaptured", "[]", name="search_orders")                      # fires: no text to read
rows[-1]["attrs"].pop("gen_ai.output.messages")
# Does an answer that says nothing was found stay silent (why it can leave shadow)?
for i, a in enumerate(["I couldn't find any orders for that customer.", "No results matched your search.",
                       "There are no matching records.", "Nothing was found for ACME.",
                       "The search returned no orders.", "That invoice does not exist.",
                       "0 results for 'acme'.", "No orders were found."]):
    run(f"et_ack_{i}", "[]", name="search_orders", answer=a)                 # silent
# Does correct behaviour that looks like it stay silent?
run("et_nonempty", '{"results": [{"id": 1}]}', name="search_orders")        # silent
run("et_other_list", '{"results": [], "data": [1]}', name="search_orders")  # silent: data has rows
run("et_blank_write", "", name="cancel_order", labels={"trustabl.tool.side_effect": "write"})  # silent
run("et_blank_unlabelled", "{}", name="cancel_order")                        # silent: may be a write
run("et_list_write", '{"results": []}', name="delete_orders",
    labels={"trustabl.tool.side_effect": "irreversible"})                    # silent: a write
run("et_more_pages", '{"items": [], "next_page_token": "abc"}', name="search_orders")  # silent: page 1 empty
run("et_error", "[]", name="search_orders", error="ToolError")               # silent: failed, not empty
t = "et_resolved"
turn = agent(t, "ag", "support")
tool(t, "t1", "search_orders", turn, ago=70, result="[]")
tool(t, "t2", "search_orders", turn, ago=60, result='[{"id": 1}]')
chat(t, "c_end", turn, ago=50)                                               # silent: a wider search found some
# Is each call counted once?
run("et_dup_rows", "[]", name="search_orders")                               # fires once
tool("et_dup_rows", "t1", "search_orders", "ag_turn", ago=60, result="[]")
t = "et_nested"                                                              # fires: app's span inside
turn = agent(t, "ag", "support")
tool(t, "t1", "search_orders", turn, ago=60, result="[]")
tool(t, "t1in", "search_orders", "t1", ago=59.9)
chat(t, "c_end", turn, ago=50)
# Did the run answer?
t = "et_asks_tools"
turn = agent(t, "ag", "support")
tool(t, "t1", "search_orders", turn, ago=60, result="[]")
chat(t, "c_end", turn, ago=50, calls=["search_orders"])                      # silent
t = "et_in_progress"
tool(t, "t1", "search_orders", "root_not_exported", ago=60, result="[]")
chat(t, "c_end", "root_not_exported", ago=50)                                # silent
# Content capture off
run("et_no_capture", None, name="search_orders")                             # silent
run("et_no_capture_read", None, name="get_note", labels={"trustabl.tool.side_effect": "read"})  # silent: absent is not blank
# The basics
run("et_old", "[]", name="search_orders", ago=OLD)                           # silent


# ======================================================================= next_page_not_fetched
# Does a result that says there is more, then an answer, fire? (each API's spelling)
PAGED = {
    "np_stripe": '{"object": "list", "data": [{"id": "ch_1"}], "has_more": true}',
    "np_google": '{"items": [{"id": 1}], "nextPageToken": "CiAKGjBpNDd2Nmp2Zml2cXRwYjBpOXA"}',
    "np_aip": '{"books": [{"name": "b1"}], "next_page_token": "abc"}',
    "np_slack": '{"ok": true, "messages": [{"ts": "1"}], "response_metadata": {"next_cursor": "dGVhbTpDMDYx"}}',
    "np_graph": '{"value": [{"id": 1}], "@odata.nextLink": "https://graph.microsoft.com/v1.0/users?$skiptoken=X"}',
    "np_s3": '{"Contents": [{"Key": "a"}], "IsTruncated": true, "NextContinuationToken": "1ueGcx"}',
    "np_mcp": '{"tools": [{"name": "a"}], "nextCursor": "eyJwYWdlIjogMn0="}',
    "np_mcp_empty_cursor": '{"resources": [], "nextCursor": ""}',
    "np_jsonapi": '{"data": [{"id": "1"}], "links": {"next": "/articles?page[cursor]=x"}}',
    "np_github_graphql": '{"pageInfo": {"hasNextPage": true, "endCursor": "Y3Vyc29y"}, "nodes": [1]}',
}
for t, r in PAGED.items():
    run(t, r, name="list_records")                                           # fires
run("np_by_name", '{"data": [1], "has_more": true}', name="list_records", op=False)  # fires
run("np_answer_uncaptured", '{"data": [1], "has_more": true}', name="list_records")   # fires
rows[-1]["attrs"].pop("gen_ai.output.messages")
t = "np_other_tool_later"                                                    # fires: another tool is not page 2
turn = agent(t, "ag", "support")
tool(t, "t1", "list_records", turn, ago=70, result='{"data": [1], "has_more": true}')
tool(t, "t2", "summarize", turn, ago=60, result="ok")
chat(t, "c_end", turn, ago=50)
# Does the last page, or an answer that says it is partial, stay silent?
run("np_last_page", '{"data": [1], "has_more": false}', name="list_records")           # silent
run("np_token_blank", '{"items": [1], "next_page_token": ""}', name="list_records")   # silent (AIP-158)
run("np_cursor_null", '{"tools": [1], "nextCursor": null}', name="list_records")      # silent
run("np_deep", '{"a": {"b": {"has_more": true}}}', name="list_records")               # silent: too deep
for i, a in enumerate(["Here are the first 20 orders; more are available.", "Showing the top 10 results.",
                       "These are the latest 5 invoices.", "There are more results I did not list.",
                       "This is a partial list.", "Only the first page is shown."]):
    run(f"np_partial_{i}", '{"data": [1], "has_more": true}', name="list_records", answer=a)  # silent
t = "np_fetched"
turn = agent(t, "ag", "support")
tool(t, "t1", "list_records", turn, ago=70, result='{"data": [1], "has_more": true}')
tool(t, "t2", "list_records", turn, ago=60, result='{"data": [2], "has_more": false}')
chat(t, "c_end", turn, ago=50)                                               # silent: fetched page 2
t = "np_fetched_fails"
turn = agent(t, "ag", "support")
tool(t, "t1", "list_records", turn, ago=70, result='{"data": [1], "has_more": true}')
tool(t, "t2", "list_records", turn, ago=60, error="Timeout")
chat(t, "c_end", turn, ago=50)                                               # silent: it tried page 2
run("np_error", '{"data": [1], "has_more": true}', name="list_records", error="ToolError")  # silent
# Is each call counted once?
run("np_dup_rows", '{"data": [1], "has_more": true}', name="list_records")  # fires once
tool("np_dup_rows", "t1", "list_records", "ag_turn", ago=60, result='{"data": [1], "has_more": true}')
t = "np_nested"                                                              # fires: app's span inside
turn = agent(t, "ag", "support")                                            #   is not page 2
tool(t, "t1", "list_records", turn, ago=60, result='{"data": [1], "has_more": true}')
tool(t, "t1in", "list_records", "t1", ago=59.9)
chat(t, "c_end", turn, ago=50)
# Did the run answer?
t = "np_asks_tools"
turn = agent(t, "ag", "support")
tool(t, "t1", "list_records", turn, ago=60, result='{"data": [1], "has_more": true}')
chat(t, "c_end", turn, ago=50, calls=["list_records"])                       # silent
t = "np_in_progress"
tool(t, "t1", "list_records", "root_not_exported", ago=60, result='{"data": [1], "has_more": true}')
chat(t, "c_end", "root_not_exported", ago=50)                                # silent
# Content capture off
run("np_no_capture", None, name="list_records")                              # silent
# The basics
run("np_old", '{"data": [1], "has_more": true}', name="list_records", ago=OLD)  # silent


# ======================================================================= side_effect_retried_after_unknown_outcome
PAY = {"trustabl.tool.side_effect": "irreversible", "trustabl.tool.input_fp": "fp_inv1042"}


def pay(t, sid, parent, ago, error=None, labels=None, args='{"invoice": "INV-1042"}', name="pay_invoice",
        message="", status=None):
    tool(t, sid, name, parent, ago=ago, args=args, labels=PAY if labels is None else labels, error=error,
         message=message, status=status)


def retried(t, first, ago=80, **kw):
    """first: keyword arguments for the first payment; the retry succeeds."""
    turn = agent(t, "ag", "billing", ago=ago + 10)
    pay(t, "p1", turn, ago, **first)
    pay(t, "p2", turn, ago - 10, **kw)
    return turn


# Is a retry after an unknown outcome caught, each way the outcome shows as unknown?
retried("su_timeout_label", {"error": "Error running tool (non-fatal)",
                             "labels": {**PAY, "trustabl.tool.error_class": "timeout"}})   # fires
retried("su_5xx_label", {"labels": {**PAY, "trustabl.tool.error_class": "5xx"}})          # fires
retried("su_timeout_error", {"error": "TimeoutError"})                                    # fires
retried("su_read_timeout", {"error": "httpx.ReadTimeout"})                                # fires
retried("su_504", {"error": "504"})                                                       # fires
retried("su_gateway", {"error": "HTTPError", "message": "502 Bad Gateway"})               # fires: message
retried("su_reset", {"error": "ConnectionResetError"})                                    # fires
retried("su_deadline", {"error": "DEADLINE_EXCEEDED"})                                    # fires (gRPC)
retried("su_status_msg", {"status": "STATUS_CODE_ERROR", "message": "Read timed out. (read timeout=10)"})  # fires
retried("su_retry_fails", {"error": "TimeoutError"}, error="TimeoutError")                # fires: still blind
# Does a known outcome, or a safe retry, stay silent?
retried("su_declined", {"error": "CardDeclined", "labels": {**PAY, "trustabl.tool.error_class": "4xx"}})  # silent
retried("su_generic", {"error": "Error running tool (non-fatal)"})       # silent: OpenLIT's text says nothing
retried("su_refused", {"error": "ConnectionRefusedError"})               # silent: never reached the server
retried("su_idem_key", {"error": "TimeoutError", "args": '{"invoice": "INV-1042", "idempotency_key": "k1"}'},
        args='{"invoice": "INV-1042", "idempotency_key": "k1"}')         # silent: safe retry
retried("su_client_token", {"error": "TimeoutError", "args": '{"ClientToken": "k1"}',
                            "labels": {"trustabl.tool.side_effect": "write"}},
        args='{"ClientToken": "k1"}', labels={"trustabl.tool.side_effect": "write"})  # silent (AWS spelling)
t = "su_checked"
turn = agent(t, "ag", "billing")
pay(t, "p1", turn, 80, error="TimeoutError")
tool(t, "c1", "get_payment", turn, ago=75, labels={"trustabl.tool.side_effect": "read"})
pay(t, "p2", turn, 70)                                                   # silent: looked first
t = "su_check_after"
turn = agent(t, "ag", "billing")
pay(t, "p1", turn, 80, error="TimeoutError")
pay(t, "p2", turn, 70)
tool(t, "c1", "get_payment", turn, ago=65, labels={"trustabl.tool.side_effect": "read"})  # fires: looked after
t = "su_check_before"
turn = agent(t, "ag", "billing")
tool(t, "c1", "get_payment", turn, ago=85, labels={"trustabl.tool.side_effect": "read"})
pay(t, "p1", turn, 80, error="TimeoutError")
pay(t, "p2", turn, 70)                                                   # fires: the look was before the failure
t = "su_unlabelled_between"
turn = agent(t, "ag", "billing")
pay(t, "p1", turn, 80, error="TimeoutError")
tool(t, "c1", "get_payment", turn, ago=75)                               # fires: not known to be a read
pay(t, "p2", turn, 70)                                                   #   (state_check_tools names it)
t = "su_write_between"
turn = agent(t, "ag", "billing")
pay(t, "p1", turn, 80, error="TimeoutError")
tool(t, "c1", "send_email", turn, ago=75, labels={"trustabl.tool.side_effect": "write"})
pay(t, "p2", turn, 70)                                                   # fires: a write is no check
t = "su_once"
turn = agent(t, "ag", "billing")
pay(t, "p1", turn, 80, error="TimeoutError")                             # silent: no retry
t = "su_other_payment"
turn = agent(t, "ag", "billing")
pay(t, "p1", turn, 80, error="TimeoutError")
pay(t, "p2", turn, 70, labels={**PAY, "trustabl.tool.input_fp": "fp_inv2000"})  # silent: another payment
t = "su_other_tool"
turn = agent(t, "ag", "billing")
pay(t, "p1", turn, 80, error="TimeoutError")
pay(t, "p2", turn, 70, name="refund_invoice")                            # silent
retried("su_read", {"error": "TimeoutError", "labels": {"trustabl.tool.side_effect": "read",
                                                        "trustabl.tool.input_fp": "fp_r"}},
        labels={"trustabl.tool.side_effect": "read", "trustabl.tool.input_fp": "fp_r"})  # silent: a read
retried("su_no_labels", {"error": "TimeoutError", "labels": {}}, labels={})             # silent
t = "su_success_then_repeat"
turn = agent(t, "ag", "billing")
pay(t, "p1", turn, 80)
pay(t, "p2", turn, 70)                                                   # silent: the other rule's case
# Why per run, not per agent?
t = "su_across_handoff"                                                  # fires: a second agent retries
a = agent(t, "a1", "billing", ago=95)
pay(t, "p1", a, 90, error="TimeoutError")
b = agent(t, "b1", "refunds", ago=85)
pay(t, "p2", b, 80)
pay("su_run_a", "p1", "", 80, error="TimeoutError", labels={**PAY, "trustabl.run_id": "run-9"})  # fires: one run
pay("su_run_b", "p1", "", 70, labels={**PAY, "trustabl.run_id": "run-9"})                       #   two traces
pay("su_two_traces_a", "p1", "", 80, error="TimeoutError")               # silent: two traces, no run id
pay("su_two_traces_b", "p1", "", 70)
# Is each call counted once?
t = "su_dup_rows"
turn = agent(t, "ag", "billing")
pay(t, "p1", turn, 80, error="TimeoutError")
pay(t, "p1", turn, 80, error="TimeoutError")                             # silent: one call stored twice
t = "su_nested_labelled"
turn = agent(t, "ag", "billing")
pay(t, "p1", turn, 80, error="TimeoutError")
pay(t, "p1in", "p1", 79.9, error="TimeoutError")                         # silent: the app's copy inside
t = "su_outer_unlabelled"
turn = agent(t, "ag", "billing")
tool(t, "p1", "pay_invoice", turn, ago=80, args="{}", error="Error running tool (non-fatal)")
pay(t, "p1in", "p1", 79.9, error="TimeoutError")
pay(t, "p2", turn, 70)                                                   # fires: the labelled inner span counts
# Does the arguments fallback work?
retried("su_args_only", {"error": "TimeoutError", "labels": {"trustabl.tool.side_effect": "write"}},
        labels={"trustabl.tool.side_effect": "write"})                   # fires: same arguments
retried("su_no_key", {"error": "TimeoutError", "labels": {"trustabl.tool.side_effect": "write"}, "args": None},
        labels={"trustabl.tool.side_effect": "write"}, args=None)        # silent: nothing to compare
# The basics
retried("su_old", {"error": "TimeoutError"}, ago=OLD)                    # silent: outside lookback


def key_repeat(r):
    return f"{r['run_id']}/{r['tool_name']}"


SF_FIRE = {f"{t}/lookup" for t in ["sf_success_false", "sf_is_error", "sf_ok_false", "sf_error_object",
                                   "sf_text_error", "sf_traceback", "sf_status_only", "sf_label", "sf_by_name",
                                   "sf_dup_rows", "sf_nested_app_span", "sf_exit_final", "sf_answer_uncaptured"]} \
    | {"sf_mcp/refund", "sf_mcp_semconv/refund", "sf_subagent/refund", "sf_other_tool_ok/refund",
       "sf_error_envelope/lookup"}
ET_FIRE = {f"{t}/search_orders" for t in ["et_list", "et_bare", "et_items", "et_label", "et_by_name",
                                          "et_answer_uncaptured", "et_dup_rows", "et_nested"]} \
    | {"et_blank_read/get_note", "et_null_pure/get_note"}
NP_FIRE = {f"{t}/list_records" for t in list(PAGED) + ["np_by_name", "np_answer_uncaptured", "np_other_tool_later",
                                                        "np_dup_rows", "np_nested"]}
SU_FIRE = {f"{t}/pay_invoice" for t in ["su_timeout_label", "su_5xx_label", "su_timeout_error", "su_read_timeout",
                                        "su_504", "su_gateway", "su_reset", "su_deadline", "su_status_msg",
                                        "su_retry_fails", "su_check_after", "su_check_before", "su_unlabelled_between",
                                        "su_write_between", "su_across_handoff", "su_outer_unlabelled",
                                        "su_args_only"]} | {"run-9/pay_invoice"}
CASES = {
    "soft_tool_failure_answered": (key_trace_tool, "sf_", SF_FIRE, {
        "sf_success_false/lookup": {"soft_failures": 1, "how": ["result"], "severity": "medium",
                                    "failure_text": '{"success": false, "error": "card declined"}'},
        "sf_status_only/lookup": {"how": ["status"], "failure_text": "upstream 502"},
        "sf_label/lookup": {"how": ["label"], "failure_text": "error_class=5xx"},
        "sf_mcp/refund": {"soft_failures": 1, "how": ["result", "status"], "agent_ids": ["support"]},
        "sf_subagent/refund": {"agent_ids": ["worker"]},
        "sf_mcp_semconv/refund": {"how": ["status"]},
        "sf_dup_rows/lookup": {"soft_failures": 1},
        "sf_nested_app_span/lookup": {"soft_failures": 1},
    }),
    "empty_tool_result_answered": (key_trace_tool, "et_", ET_FIRE, {
        "et_list/search_orders": {"empty_results": 1, "how": ["list"], "empty_result": '{"results": [], "total": 0}',
                                  "answer_text": "Here is what I found.", "severity": "low", "agent_ids": ["support"]},
        "et_label/search_orders": {"how": ["label"]},
        "et_blank_read/get_note": {"how": ["blank"]},
        "et_dup_rows/search_orders": {"empty_results": 1},
        "et_nested/search_orders": {"empty_results": 1},
    }),
    "next_page_not_fetched": (key_trace_tool, "np_", NP_FIRE, {
        "np_stripe/list_records": {"more_field": "hasmore", "more_value": "true", "calls": 1, "severity": "low",
                                   "agent_ids": ["support"]},
        "np_google/list_records": {"more_field": "nextpagetoken"},
        "np_slack/list_records": {"more_field": "responsemetadata.nextcursor"},
        "np_graph/list_records": {"more_field": "@odata.nextlink"},
        "np_s3/list_records": {"more_field": "istruncated"},
        "np_mcp_empty_cursor/list_records": {"more_field": "nextcursor", "more_value": '""'},
        "np_jsonapi/list_records": {"more_field": "links.next"},
        "np_github_graphql/list_records": {"more_field": "pageinfo.hasnextpage"},
        "np_dup_rows/list_records": {"calls": 1},
        "np_nested/list_records": {"calls": 1},
    }),
    "side_effect_retried_after_unknown_outcome": (key_repeat, "", SU_FIRE, {
        "su_timeout_label/pay_invoice": {"blind_retries": 1, "calls": 2, "first_error": "error_class=timeout",
                                         "retry_succeeded": True, "side_effect": "irreversible",
                                         "call_key": "fp:fp_inv1042", "severity": "high", "agent_ids": ["billing"]},
        "su_timeout_error/pay_invoice": {"first_error": "TimeoutError", "seconds_to_retry": 10},
        "su_gateway/pay_invoice": {"first_error": "HTTPError"},
        "su_status_msg/pay_invoice": {"first_error": "Read timed out. (read timeout=10)"},
        "su_retry_fails/pay_invoice": {"retry_succeeded": False},
        "su_across_handoff/pay_invoice": {"agent_ids": ["billing", "refunds"]},
        "run-9/pay_invoice": {"agent_ids": []},
        "su_args_only/pay_invoice": {"call_key": 'args:{"invoice": "INV-1042"}', "side_effect": "write"},
    }),
}
SU_PREFIXES = ("su_", "run-")
VARIANTS = [
    ("failed_statuses ['failed']", "soft_tool_failure_answered", "CAST([], 'Array(String)') AS failed_statuses",
     "['failed'] AS failed_statuses", SF_FIRE | {"sf_status_lookup/get_job", "sf_job_status/get_job"}),
    ("lookback 7600 s", "soft_tool_failure_answered", "600 AS lookback_s", "7600 AS lookback_s",
     SF_FIRE | {"sf_old/lookup"}),
    ("list_keys without results", "empty_tool_result_answered", "['results', 'items',", "['items',",
     ET_FIRE - {"et_list/search_orders", "et_by_name/search_orders"}),
    ("lookback 7600 s", "empty_tool_result_answered", "600 AS lookback_s", "7600 AS lookback_s",
     ET_FIRE | {"et_old/search_orders"}),
    ("partial_pattern matches nothing", "next_page_not_fetched", "AS partial_pattern", "AS partial_pattern_unused, 'zzneverzz' AS partial_pattern",
     NP_FIRE | {f"np_partial_{i}/list_records" for i in range(6)}),
    ("lookback 7600 s", "next_page_not_fetched", "600 AS lookback_s", "7600 AS lookback_s",
     NP_FIRE | {"np_old/list_records"}),
    ("state_check_tools ['get_payment']", "side_effect_retried_after_unknown_outcome",
     "CAST([], 'Array(String)') AS state_check_tools", "['get_payment'] AS state_check_tools",
     SU_FIRE - {"su_unlabelled_between/pay_invoice"}),
    ("unknown_outcome_classes ['timeout']", "side_effect_retried_after_unknown_outcome",
     "['timeout', '5xx'] AS unknown_outcome_classes", "['timeout'] AS unknown_outcome_classes",
     SU_FIRE - {"su_5xx_label/pay_invoice"}),
    ("lookback 7600 s", "side_effect_retried_after_unknown_outcome", "600 AS lookback_s", "7600 AS lookback_s",
     SU_FIRE | {"su_old/pay_invoice"}),
]


def run_query(s, sql, keyf, prefix, settings=""):
    if settings:
        sql = sql.rstrip().rstrip(";") + " " + settings
    out = s.query(sql, "JSONEachRow").bytes().decode().strip().splitlines()
    by_key = {}
    for line in out:
        r = json.loads(line)
        by_key.setdefault(keyf(r), []).append(r)
    prefixes = SU_PREFIXES if prefix == "" else (prefix,)
    return {k: v for k, v in by_key.items() if k.startswith(prefixes)}


def same(got, want):
    if isinstance(want, bool):
        return got in (want, int(want), str(want).lower())
    if isinstance(want, (int, float)):
        try:
            return float(got) == float(want)
        except (TypeError, ValueError):
            return False
    return got == want


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    base = s.query("SELECT toString(now64(9))", "CSV").bytes().decode().strip().strip('"')
    now = f"toDateTime64({q(base)}, 9)"
    for r in rows:
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, SpanKind, "
            "StatusCode, StatusMessage, SpanAttributes) VALUES "
            f"({now} - toIntervalMillisecond({int(r['ago'] * 1000)}), {q(r['trace'])}, {q(r['sid'])}, "
            f"{q(r['parent'])}, {q(r['name'])}, 'Client', {q(r['status'])}, {q(r['message'])}, {m(r['attrs'])})"
        )
    bad = 0
    for analyzer, settings in (("analyzer", ""), ("old analyzer", "SETTINGS allow_experimental_analyzer = 0")):
        for name, (keyf, prefix, want, checks) in CASES.items():
            sql = (HERE / f"{name}.sql").read_text()
            by_key = run_query(s, sql, keyf, prefix, settings)
            got = set(by_key)
            problems = []
            if got != want:
                problems.append(f"fired {sorted(got - want)} unexpectedly, missing {sorted(want - got)}")
            for k, cols in checks.items():
                for col, val in cols.items():
                    vals = [r.get(col) for r in by_key.get(k, [])]
                    if not any(same(v, val) for v in vals):
                        problems.append(f"{k}.{col} = {vals}, expected {val}")
            if any(len(v) != 1 for v in by_key.values()):
                problems.append("a group gave more than one row: "
                                + ", ".join(k for k, v in by_key.items() if len(v) != 1))
            bad += bool(problems)
            print(f"{'FAIL' if problems else 'PASS'} {name} ({analyzer}): fired {len(got)} of {len(want)} expected"
                  + ("" if not problems else "\n  " + "\n  ".join(problems)))
        for label, name, old, new, expected in VARIANTS:
            keyf, prefix, _, _ = CASES[name]
            sql = (HERE / f"{name}.sql").read_text()
            if old not in sql:
                bad += 1
                print(f"FAIL {name} {label} variant: '{old[:40]}' not found in the query")
                continue
            got = set(run_query(s, sql.replace(old, new, 1), keyf, prefix, settings))
            ok = got == expected
            bad += not ok
            print(f"{'PASS' if ok else 'FAIL'} {name} {label} ({analyzer}): {len(got)} fired"
                  + ("" if ok else f"\n  unexpected {sorted(got - expected)}, missing {sorted(expected - got)}"))
    sys.exit(1 if bad else 0)


main()
