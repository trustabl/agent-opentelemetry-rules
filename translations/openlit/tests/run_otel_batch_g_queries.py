#!/usr/bin/env python3
"""Run the four OTel batch G OpenLIT queries (unknown_tool_requested, malformed_tool_arguments,
oversized_tool_arguments, step_ceiling) against synthetic spans: cases that must fire, cases that
must stay silent, and edge cases. Uses chdb (embedded ClickHouse) with OpenLIT's otel_traces
definition (openlit_schema.sql, via openlit_schema.py).

  python3 translations/openlit/tests/run_otel_batch_g_queries.py   # needs: pip install chdb==4.5.1
Exit 0 when every case behaves, 1 otherwise.

Within each query the cases are grouped by the reviewer questions that apply to that rule: the ones
asked of earlier rules in PRs #25 and #27 (is a run judged per agent; is a call counted once; should
it be shadow; does correct behaviour that looks like the failure stay silent) and the ones these
rules raise (providers' and frameworks' spellings; content capture off). A question that does not
apply to a rule is not asked of it.

Each case has its own trace id (prefix per query), so one table holds all cases and each query is
judged only on the traces written for it. A parameter variant replaces text in the query's WITH
line and runs it again. Every case is run twice: with the current analyzer and with the old one
(allow_experimental_analyzer = 0).
"""
import base64
import json
import sys
from pathlib import Path

from chdb import session

sys.path.insert(0, str(Path(__file__).resolve().parent))
from openlit_schema import DDL  # noqa: E402

HERE = Path(__file__).resolve().parent.parent

rows = []  # dicts
OLD = 7200  # seconds: outside the queries' lookback (600)


def q(s):
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


def m(d):
    return "map(" + ",".join(f"{q(k)},{q(v)}" for k, v in (d or {}).items()) + ")"


def span(trace, sid, name, parent="", attrs=None, ago=60.0, status="", message=""):
    rows.append(dict(trace=trace, sid=sid, parent=parent, name=name, attrs=attrs or {}, ago=ago,
                     status=status or "STATUS_CODE_UNSET", message=message))


def tool_defs(names, provider_format=False):
    if provider_format:   # the OpenAI request format, as some instrumentations copy it
        return json.dumps([{"type": "function", "function": {"name": n, "parameters": {}}} for n in names])
    return json.dumps([{"type": "function", "name": n} for n in names])   # OpenLIT 1.45.1


def agent(t, sid, agent_id, parent="", ago=90, name=None, tools=None, handoffs=None, root=False,
          status="", message="", error_type=None):
    """An agent run as OpenLIT 1.45.1 writes it: the run's invoke_agent span carries gen_ai.agent.id,
    the name, and with content capture its tools and handoffs; each turn is an unnamed invoke_agent
    child under which chat and tool spans sit. Returns the turn's span id."""
    a = {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.id": agent_id,
         "gen_ai.agent.name": name or agent_id}
    if tools is not None:
        a["gen_ai.tool.definitions"] = tool_defs(tools)
    if handoffs is not None:
        a["gen_ai.agent.handoffs"] = json.dumps(handoffs)
    if error_type:
        a["error.type"] = error_type
    if root:
        span(t, "wf", "invoke_workflow Agent workflow", attrs={"gen_ai.operation.name": "invoke_workflow"},
             ago=ago + 1)
        parent = "wf"
    span(t, sid, f"invoke_agent {name or agent_id}", parent=parent, attrs=a, ago=ago, status=status,
         message=message)
    span(t, sid + "_turn", "invoke_agent", parent=sid, attrs={"gen_ai.operation.name": "invoke_agent"},
         ago=ago - 0.1)
    return sid + "_turn"


def chat(t, sid, calls=(), parent="", ago=60, mode="object", finish="tool_calls", op="chat", name=None,
         tools=None, model="gpt-4o", capture=True, tool_name_attr=True, raw_out=None, extra=None):
    """An inference span. calls: (tool name, arguments text) pairs. mode says how the arguments sit
    in gen_ai.output.messages: object (parsed; {"raw": text} when the text does not parse, as
    OpenLIT 1.45.1 keeps it), string (the text as written), or raw (always {"raw": text})."""
    parts = []
    for i, (n, text) in enumerate(calls):
        if mode == "string":
            args = text
        elif mode == "raw":
            args = {"raw": text}
        else:
            try:
                args = json.loads(text) if text else {}
            except json.JSONDecodeError:
                args = {"raw": text}
        parts.append({"type": "tool_call", "id": f"call_{sid}_{i}", "name": n, "arguments": args})
    a = {"gen_ai.request.model": model, "gen_ai.response.finish_reasons": json.dumps([finish])}
    if op:
        a["gen_ai.operation.name"] = op
    if calls and tool_name_attr:
        a["gen_ai.tool.name"] = ", ".join(n for n, _ in calls)
    if capture:
        a["gen_ai.output.messages"] = raw_out if raw_out is not None else json.dumps(
            [{"role": "assistant", "parts": parts or [{"type": "text", "content": "Done."}],
              "finish_reason": finish}])
    if tools is not None:
        a["gen_ai.tool.definitions"] = tools if isinstance(tools, str) else tool_defs(tools)
    a.update(extra or {})
    span(t, sid, name or f"{op or 'chat'} {model}", parent=parent, attrs=a, ago=ago)


def tool_span(t, sid, name, parent, ago, args="{}", error=None):
    a = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name, "gen_ai.tool.call.arguments": args}
    if error:
        a["error.type"] = error
    span(t, sid, f"execute_tool {name}", parent=parent, attrs=a, ago=ago,
         status="STATUS_CODE_ERROR" if error else "STATUS_CODE_OK")


# ======================================================================= unknown_tool_requested
OK = '{"q": "x"}'
# Is each agent judged against its own tool list? (a sub-agent's list, not its orchestrator's)
turn = agent("ut_basic", "ag", "support", tools=["search", "kb"])
chat("ut_basic", "c1", [("ghost_lookup", OK)], parent=turn)                 # fires: not offered
turn = agent("ut_known", "ag", "support", tools=["search", "kb"])
chat("ut_known", "c1", [("search", OK), ("kb", OK)], parent=turn)           # silent: both offered
a1 = agent("ut_two_agents", "a1", "alpha", tools=["search"], ago=90)       # fires for beta only
b1 = agent("ut_two_agents", "b1", "beta", tools=["kb"], ago=80)
chat("ut_two_agents", "c1", [("search", OK)], parent=a1, ago=85)
chat("ut_two_agents", "c2", [("search", OK)], parent=b1, ago=75)            #   beta has no search
orc = agent("ut_subagent", "orc", "orchestrator", tools=["ask_worker", "search"], ago=90)
tool_span("ut_subagent", "t1", "ask_worker", orc, 88)                       # a sub-agent run as a tool:
wk = agent("ut_subagent", "wk", "worker", parent="t1", tools=["kb"], ago=87)
chat("ut_subagent", "c1", [("ask_worker", OK)], parent=orc, ago=89)         #   orchestrator: offered
chat("ut_subagent", "c2", [("search", OK)], parent=wk, ago=86)              #   worker: search is the
#                                                                             orchestrator's, not its own: fires (worker)
# Is one request counted once? (a span stored twice; the Anthropic SDK's own span inside OpenLIT's)
turn = agent("ut_dup_rows", "ag", "support", tools=["search"])
chat("ut_dup_rows", "c1", [("ghost", OK)], parent=turn)                     # fires, unknown_requests 1
chat("ut_dup_rows", "c1", [("ghost", OK)], parent=turn)                     #   (stored twice)
turn = agent("ut_nested_dup", "ag", "support", tools=["search"])
chat("ut_nested_dup", "c1", [("ghost", OK)], parent=turn, ago=60)           # fires once: the SDK's own
chat("ut_nested_dup", "c1in", [("ghost", OK)], parent="c1", ago=59.9,       #   chat span inside is skipped
     name="anthropic.messages.create")
# Do tools that are legitimately absent from the definitions list stay silent? (handoffs, MCP, a list cut at 20)
turn = agent("ut_handoff", "ag", "triage", handoffs=["billing"])            # silent: a handoff's tool
chat("ut_handoff", "c1", [("transfer_to_billing", "{}")], parent=turn)
turn = agent("ut_handoff_name", "ag", "triage", tools=["search"], handoffs=["Billing Agent"])
chat("ut_handoff_name", "c1", [("transfer_to_billing_agent", "{}")], parent=turn)  # silent: name made safe
turn = agent("ut_handoff_other", "ag", "triage", handoffs=["billing"])      # fires: no such handoff
chat("ut_handoff_other", "c1", [("transfer_to_refunds", "{}")], parent=turn)
turn = agent("ut_mcp", "ag", "support", tools=["search", "github__create_issue"])
chat("ut_mcp", "c1", [("github__create_issue", OK)], parent=turn)           # silent: an MCP tool listed
turn = agent("ut_twenty", "ag", "support", tools=[f"t{i}" for i in range(20)])
chat("ut_twenty", "c1", [("t25", OK)], parent=turn)                         # silent: list may be cut short
turn = agent("ut_nineteen", "ag", "support", tools=[f"t{i}" for i in range(19)])
chat("ut_nineteen", "c1", [("t25", OK)], parent=turn)                       # fires: 19 is a full list
turn = agent("ut_text_reply", "ag", "support", tools=["search"])
chat("ut_text_reply", "c1", [], parent=turn, finish="stop")                 # silent: no tool asked for
turn = agent("ut_case", "ag", "support", tools=["Search"])
chat("ut_case", "c1", [("search", OK)], parent=turn)                        # fires: names are exact
# Is the provider's own definitions format read? Does the span's own list come first?
chat("ut_own_list", "c1", [("ghost", OK)], tools=tool_defs(["search"], provider_format=True))  # fires: the
#                                                                             span's own list, provider format
chat("ut_own_list_ok", "c1", [("search", OK)], tools=tool_defs(["search"], provider_format=True))  # silent
turn = agent("ut_own_wins", "ag", "support", tools=["search"])              # silent: the span's own list
chat("ut_own_wins", "c1", [("kb", OK)], parent=turn, tools=["kb"])          #   is the one offered
# With content capture off, or no list at all: silent, or fired by the SDK's "Tool not found" error
turn = agent("ut_no_capture", "ag", "support")                              # silent: no list, no reply
chat("ut_no_capture", "c1", [("ghost", OK)], parent=turn, capture=False)
turn = agent("ut_name_only", "ag", "support", tools=["search"])             # fires: names from
chat("ut_name_only", "c1", [("search", OK), ("ghost", OK)], parent=turn, capture=False)  # gen_ai.tool.name
chat("ut_raw_chat", "c1", [("ghost", OK)])                                  # silent: no agent, no list
turn = agent("ut_no_tools", "ag", "support")                                # silent: agent has no list
chat("ut_no_tools", "c1", [("ghost", OK)], parent=turn)
agent("ut_err_only", "ag", "support")                                       # fires: capture off, but the
span("ut_err_only", "ag_turn2", "invoke_agent", parent="ag", ago=80,        #   OpenAI Agents SDK marks
     attrs={"gen_ai.operation.name": "invoke_agent", "error.type": "Tool not found"},  # the turn
     status="STATUS_CODE_ERROR", message="Tool not found")
turn = agent("ut_err_and_name", "ag", "support", tools=["search"])          # fires: counted once, not
chat("ut_err_and_name", "c1", [("ghost", OK)], parent=turn, ago=60)         #   twice, from the name
span("ut_err_and_name", "ag_turn2", "invoke_agent", parent="ag", ago=59,    #   and the error
     attrs={"gen_ai.operation.name": "invoke_agent"}, status="STATUS_CODE_ERROR",
     message="Tool ghost not found in agent support")
turn = agent("ut_err_parallel", "ag", "support", tools=["search"])          # fires: the reply kept one
chat("ut_err_parallel", "c1", [("search", OK)], parent=turn, ago=60)        #   of two calls (Responses
span("ut_err_parallel", "ag_turn2", "invoke_agent", parent="ag", ago=59,    #   API path); the error
     attrs={"gen_ai.operation.name": "invoke_agent", "error.type": "Tool not found"},  # shows the other
     status="STATUS_CODE_ERROR", message="Tool not found")
turn = agent("ut_err_in_tool", "ag", "support")                             # silent: a tool's own error
tool_span("ut_err_in_tool", "t1", "router", turn, 60, error="Tool not found")
turn = agent("ut_err_other", "ag", "support")                               # silent: another error
span("ut_err_other", "x", "invoke_agent", parent="ag", ago=59, attrs={"gen_ai.operation.name": "invoke_agent"},
     status="STATUS_CODE_ERROR", message="File not found: report.txt")
# SpanName fallback, lookback, evidence
turn = agent("ut_by_name", "ag", "support", tools=["search"])
chat("ut_by_name", "c1", [("ghost", OK)], parent=turn, op=None, name="chat gpt-4o")  # fires: SpanName
turn = agent("ut_op_wins", "ag", "support", tools=["search"])
chat("ut_op_wins", "c1", [("ghost", OK)], parent=turn, op="execute_tool", name="chat x")  # silent
turn = agent("ut_old", "ag", "support", tools=["search"], ago=OLD + 5)
chat("ut_old", "c1", [("ghost", OK)], parent=turn, ago=OLD)                 # silent: outside lookback
turn = agent("ut_two_unknown", "ag", "support", tools=["search"])
chat("ut_two_unknown", "c1", [("ghost", OK)], parent=turn, ago=60)          # fires: 2 requests,
chat("ut_two_unknown", "c2", [("ghost", OK), ("phantom", OK)], parent=turn, ago=50)  # 3 in all

# ======================================================================= malformed_tool_arguments
BAD = '{"q": "step 0", "limit": '
# Is the finding reported for the agent that wrote the bad call?
turn = agent("ma_basic", "ag", "support", tools=["search"])
chat("ma_basic", "c1", [("search", BAD)], parent=turn)                      # fires (kept as {"raw": ...})
a1 = agent("ma_two_agents", "a1", "alpha", ago=90)                          # fires for beta only
b1 = agent("ma_two_agents", "b1", "beta", ago=80)
chat("ma_two_agents", "c1", [("search", OK)], parent=a1, ago=85)
chat("ma_two_agents", "c2", [("search", BAD)], parent=b1, ago=75)
# Is a bad call that shows on the chat span and on the tool span counted once?
turn = agent("ma_both_spans", "ag", "support")                              # fires, malformed_calls 1:
chat("ma_both_spans", "c1", [("search", BAD)], parent=turn, ago=60)         #   the tool span is not read
tool_span("ma_both_spans", "t1", "search", turn, 59, args=BAD, error="Error running tool")
turn = agent("ma_dup_rows", "ag", "support")
chat("ma_dup_rows", "c1", [("search", BAD)], parent=turn)                   # fires, 1 (stored twice)
chat("ma_dup_rows", "c1", [("search", BAD)], parent=turn)
chat("ma_nested_dup", "c1", [("search", BAD)], ago=60)                      # fires once: inner skipped
chat("ma_nested_dup", "c1in", [("search", BAD)], parent="c1", ago=59.9, name="anthropic.messages.create")
# Do arguments that are not JSON by design stay silent? (a tool's own raw parameter, free-form input, a
#   framework's Python-repr tool span, a call with no arguments)
chat("ma_tool_repr", "c1", [("search", OK)])                                # silent: LangChain-style tool
tool_span("ma_tool_repr", "t1", "search", "c1", 59, args="{'q': 'x'}")      #   span args are not read
chat("ma_raw_param", "c1", [("shell", '{"raw": "ls -la"}')])                # silent: a tool's own raw param
chat("ma_raw_two_keys", "c1", [("shell", '{"raw": "{not json", "mode": "x"}')])  # silent: parsed object
chat("ma_raw_param_text", "c1", [("note", "hello world")], mode="raw")     # silent: not JSON-shaped text
chat("ma_empty", "c1", [("ping", "")], mode="string")                      # silent: no arguments
chat("ma_empty_obj", "c1", [("ping", "{}")])                                # silent
chat("ma_freeform", "c1", [("apply_patch", "*** Begin Patch")], mode="string")  # silent: free-form input
chat("ma_valid_string", "c1", [("search", OK)], mode="string")              # silent: valid text
chat("ma_text_reply", "c1", [], finish="stop")                              # silent
# Arguments written as a string, kept as {"raw": ...}, or valid JSON that is not an object
chat("ma_string", "c1", [("search", BAD)], mode="string")                   # fires: raw text as a string
chat("ma_array", "c1", [("search", '["x", 1]')], mode="string")             # fires: JSON, not an object
chat("ma_cut_off", "c1", [("write", '{"path": "a.py", "body": "def f(')], finish="length")  # fires: reply
#                                                                             cut off (finish reason length)
chat("ma_single_quotes", "c1", [("search", "{'q': 'x'}")], mode="string")   # fires: Python repr from a model
# Content capture off, or the attribute cut short: silent, not wrong
chat("ma_no_capture", "c1", [("search", BAD)], capture=False)               # silent: nothing to read
chat("ma_truncated_attr", "c1", raw_out='[{"role": "assistant", "parts": [{"type": "tool_call", "na')  # silent
# SpanName fallback, lookback, evidence
chat("ma_by_name", "c1", [("search", BAD)], op=None, name="chat gpt-4o")    # fires: SpanName
chat("ma_op_wins", "c1", [("search", BAD)], op="execute_tool", name="chat x")  # silent
chat("ma_old", "c1", [("search", BAD)], ago=OLD)                            # silent: outside lookback
turn = agent("ma_mixed", "ag", "support")                                   # fires: 2 of 3 calls
chat("ma_mixed", "c1", [("search", BAD), ("kb", OK)], parent=turn, ago=60)
chat("ma_mixed", "c2", [("kb", "{]")], parent=turn, ago=50, model="gpt-4o-mini")

# ======================================================================= oversized_tool_arguments
B64 = base64.b64encode(bytes(range(256)) * 9).decode()          # 3,072 characters
B64_SHORT = base64.b64encode(bytes(range(256)) * 2).decode()    # 684 characters
B64_WRAPPED = "\n".join(B64[i:i + 76] for i in range(0, len(B64), 76))
HEX = bytes(range(256)).hex() * 4                               # 2,048 hex characters
J = json.dumps
# Is the finding reported for the agent that wrote the large call?
turn = agent("ov_big", "ag", "support")
chat("ov_big", "c1", [("write_file", J({"path": "a.txt", "body": "x" * 20000}))], parent=turn)  # fires: size
a1 = agent("ov_two_agents", "a1", "alpha", ago=90)                          # fires for alpha only
b1 = agent("ov_two_agents", "b1", "beta", ago=80)
chat("ov_two_agents", "c1", [("upload", J({"data": B64}))], parent=a1, ago=85)
chat("ov_two_agents", "c2", [("search", OK)], parent=b1, ago=75)
# Is one large call counted once? (stored twice, nested SDK span; the tool span is not read)
chat("ov_dup_rows", "c1", [("upload", J({"data": B64}))])                   # fires, oversized_calls 1
chat("ov_dup_rows", "c1", [("upload", J({"data": B64}))])
chat("ov_nested_dup", "c1", [("upload", J({"data": B64}))], ago=60)         # fires, 1: inner skipped
chat("ov_nested_dup", "c1in", [("upload", J({"data": B64}))], parent="c1", ago=59.9,
     name="anthropic.messages.create")
chat("ov_tool_span", "c1", [("search", OK)])                                # silent: a big tool span
tool_span("ov_tool_span", "t1", "search", "c1", 59, args=J({"data": B64}))  #   alone is not read
# Shadow: where do the thresholds sit, and what is not a blob? (hex, one repeated character, identifiers)
chat("ov_under", "c1", [("write_file", J({"body": "y" * 15000}))])         # silent: under 16 KiB
chat("ov_exact", "c1", [("w", "{" + " " * 16382 + "}")], mode="string")   # fires: exactly 16,384 bytes
chat("ov_exact_less", "c1", [("w", "{" + " " * 16381 + "}")], mode="string")  # silent: 16,383
chat("ov_short_blob", "c1", [("upload", J({"data": B64_SHORT}))])           # silent: 684-character run
chat("ov_hex", "c1", [("verify", J({"digest": HEX}))])                      # silent: hex is not base64
chat("ov_repeat", "c1", [("pad", J({"s": "A" * 5000}))])                    # silent: one character
chat("ov_ident", "c1", [("lookup", J({"k": "abc_DEF-" * 200}))])            # silent: no digit
chat("ov_url", "c1", [("fetch", J({"u": "https://example.com/" + "a/b1C" * 300}))])  # fires: 1,500-char
#                                                                             path run (a URL can hold one)
# Base64 as it appears: wrapped at 76 characters, in a data: URL, URL-safe, in string or unparsed arguments
chat("ov_wrapped", "c1", [("upload", J({"data": B64_WRAPPED}))])            # fires: MIME line breaks
chat("ov_data_url", "c1", [("upload", J({"img": "data:image/png;base64," + B64}))])  # fires
chat("ov_string_args", "c1", [("upload", J({"data": B64}))], mode="string")  # fires: arguments as a string
chat("ov_raw_kept", "c1", [("upload", '{"data": "' + B64)])                 # fires: unparsed, kept as raw
chat("ov_urlsafe", "c1", [("upload", J({"d": base64.urlsafe_b64encode(bytes(range(256)) * 9).decode()}))])  # fires
# Content capture off: silent
chat("ov_no_capture", "c1", [("upload", J({"data": B64}))], capture=False)  # silent
# SpanName fallback, lookback, both reasons
chat("ov_by_name", "c1", [("upload", J({"data": B64}))], op=None, name="chat gpt-4o")  # fires
chat("ov_old", "c1", [("upload", J({"data": B64}))], ago=OLD)              # silent
chat("ov_both", "c1", [("w", J({"body": "z" * 17000})), ("u", J({"data": B64}))])  # fires: both reasons


# ======================================================================= step_ceiling
def loop_run(t, n, last_finish="tool_calls", root=True, agent_id="support", ago=200, capture=True, **kw):
    """One agent run of n model calls, each followed by a tool call; the last call's finish reason
    is last_finish (followed by a tool call only when it asked for tools)."""
    turn = agent(t, "ag", agent_id, ago=ago, root=root, tools=["search"], **kw)
    for i in range(n):
        fin = last_finish if i == n - 1 else "tool_calls"
        chat(t, f"c{i}", [("search", OK)] if fin == "tool_calls" else [], parent=turn, ago=ago - 1 - 2 * i,
             finish=fin, capture=capture)
        if fin in ("tool_calls", "tool_use"):
            tool_span(t, f"t{i}", "search", turn, ago - 2 - 2 * i)
    return turn


# Does the finding land on the agent that hit the limit, not every agent in the trace?
loop_run("sc_max_turns", 30, status="STATUS_CODE_ERROR", message="Max turns exceeded",   # fires (a)
         error_type="Max turns exceeded")
loop_run("sc_cut_off", 12)                                       # fires (b): cut off, no error
turn = agent("sc_two_agents", "a1", "alpha", root=True, ago=200, status="STATUS_CODE_ERROR",
             message="Max turns exceeded")                       # fires for alpha only
b1 = agent("sc_two_agents", "b1", "beta", parent="wf", ago=150)
chat("sc_two_agents", "c1", [], parent=b1, ago=140, finish="stop")
# Are model calls counted once toward min_model_calls? (stored twice, nested SDK span)
loop_run("sc_dup_rows", 10)                                      # fires (b): 10 calls, the 10th stored twice
chat("sc_dup_rows", "c9", [("search", OK)], parent="ag_turn", ago=200 - 1 - 18)
loop_run("sc_nested_9", 9)                                       # silent: 9 calls plus 9 nested SDK
for i in range(9):                                               #   copies are still 9 calls
    chat("sc_nested_9", f"c{i}in", [("search", OK)], parent=f"c{i}", ago=200 - 1 - 2 * i - 0.05,
         name="anthropic.messages.create")
# Do long runs that finished, runs still going, short runs ending on a tool, and other errors stay silent?
loop_run("sc_long_ok", 27, last_finish="stop")                   # silent: long run that finished
loop_run("sc_nine", 9)                                           # silent: under min_model_calls
loop_run("sc_in_progress", 12, root=False, parent="wf")         # silent (b): the root (wf) has not
#                                                                  exported yet, so the run may continue
loop_run("sc_stop_at_tool", 3)                                   # silent: built to end on a tool call
for i, msg in enumerate(["Rate limit exceeded", "maximum context length is 128000 tokens",
                         "max_tokens exceeded", "Max retries exceeded with url", "step function failed"]):
    turn = agent(f"sc_other_error_{i}", "ag", "support", status="STATUS_CODE_ERROR", message=msg,
                 error_type="RateLimitError" if i == 0 else None)   # silent: other errors
# Each framework's wording of its limit; each provider's tool-call finish reason, and the Responses API's "completed"
for i, (msg, et) in enumerate([("Max turns (30) exceeded", None),
                               ("Recursion limit of 25 reached without hitting a stop condition.", None),
                               ("", "GraphRecursionError"),
                               ("Agent stopped due to iteration limit or time limit.", None),
                               ("Reached max steps.", None),
                               ("Maximum iterations reached", None),
                               ("", "MaxTurnsExceeded"),
                               ("Exceeded maximum number of steps", None)]):
    agent(f"sc_spell_{i}", "ag", "support", status="STATUS_CODE_ERROR", message=msg, error_type=et)  # fire
loop_run("sc_tool_use", 11, last_finish="tool_use")              # fires (b): Anthropic's spelling
turn = loop_run("sc_responses", 10)                              # fires (b): the Responses API's
chat("sc_responses", "c10", [("search", OK)], parent=turn, ago=200 - 1 - 20, finish="completed")  # status;
#                                                                  the reply's tool_call part says it asked
turn = loop_run("sc_responses_done", 10)                         # silent: "completed" with a text reply
chat("sc_responses_done", "c10", [], parent=turn, ago=200 - 1 - 20, finish="completed")
loop_run("sc_bare_reason", 10)                                   # fires (b): the 11th, last call
span("sc_bare_reason", "c10", "chat gpt-4o", parent="ag_turn", ago=200 - 1 - 20,
     attrs={"gen_ai.operation.name": "chat", "gen_ai.response.finish_reasons": "tool_calls"})  # bare value
turn = agent("sc_on_chat", "ag", "support")                      # fires (a): the error on a child span
span("sc_on_chat", "c1", "chat gpt-4o", parent=turn, ago=60, status="STATUS_CODE_ERROR",
     message="GraphRecursionError: Recursion limit of 25 reached", attrs={"gen_ai.operation.name": "chat"})
# Does it need content capture? (a) reads errors and (b) finish reasons, both written without it;
#   only the Responses API's "completed" needs the reply's parts
loop_run("sc_cut_off_nocap", 12, capture=False)                  # fires (b)
turn = loop_run("sc_responses_nocap", 10, capture=False)         # silent: "completed" and no reply to read
chat("sc_responses_nocap", "c10", [("search", OK)], parent=turn, ago=200 - 1 - 20, finish="completed",
     capture=False)
# No agent span (one group per trace), lookback
span("sc_no_agent", "root", "workflow", ago=100)                 # fires (a): no agent, one group per trace
span("sc_no_agent", "x", "graph", parent="root", ago=99, status="STATUS_CODE_ERROR",
     message="Recursion limit of 25 reached")
agent("sc_old", "ag", "support", ago=OLD, status="STATUS_CODE_ERROR", message="Max turns exceeded")  # silent


def key_trace_agent(r):
    return f"{r['trace_id']}/{r['agent_id']}"


UT_FIRE = {"ut_basic/support", "ut_two_agents/beta", "ut_subagent/worker", "ut_dup_rows/support",
           "ut_nested_dup/support", "ut_handoff_other/triage", "ut_nineteen/support", "ut_case/support",
           "ut_own_list/", "ut_name_only/support", "ut_by_name/support", "ut_two_unknown/support",
           "ut_err_only/support", "ut_err_and_name/support", "ut_err_parallel/support"}
MA_FIRE = {"ma_basic/support", "ma_two_agents/beta", "ma_both_spans/support", "ma_dup_rows/support",
           "ma_nested_dup/", "ma_string/", "ma_array/", "ma_cut_off/", "ma_single_quotes/", "ma_by_name/",
           "ma_mixed/support"}
OV_FIRE = {"ov_big/support", "ov_exact/", "ov_two_agents/alpha", "ov_dup_rows/", "ov_nested_dup/", "ov_url/", "ov_wrapped/",
           "ov_data_url/", "ov_string_args/", "ov_raw_kept/", "ov_urlsafe/", "ov_by_name/", "ov_both/"}
SC_FIRE = ({"sc_max_turns/support", "sc_cut_off/support", "sc_two_agents/alpha", "sc_dup_rows/support",
            "sc_tool_use/support", "sc_bare_reason/support", "sc_on_chat/support", "sc_no_agent/",
            "sc_responses/support", "sc_cut_off_nocap/support"}
           | {f"sc_spell_{i}/support" for i in range(8)})
CASES = {
    "unknown_tool_requested": (key_trace_agent, "ut_", UT_FIRE, {
        "ut_err_only/support": {"unknown_requests": 1, "unknown_by_name": 0, "not_found_errors": 1,
                                "unknown_tools": []},
        "ut_err_and_name/support": {"unknown_requests": 1, "unknown_by_name": 1, "not_found_errors": 1},
        "ut_err_parallel/support": {"unknown_requests": 1, "unknown_by_name": 0, "offered_tools": ["search"]},
        "ut_basic/support": {"unknown_requests": 1, "unknown_tools": ["ghost_lookup"], "not_found_errors": 0,
                             "offered_tools": ["kb", "search"], "severity": "high", "models": ["gpt-4o"]},
        "ut_two_agents/beta": {"unknown_tools": ["search"], "offered_tools": ["kb"]},
        "ut_subagent/worker": {"unknown_tools": ["search"], "offered_tools": ["kb"]},
        "ut_dup_rows/support": {"unknown_requests": 1, "inference_calls": 1},
        "ut_nested_dup/support": {"unknown_requests": 1, "inference_calls": 1},
        "ut_handoff_other/triage": {"unknown_tools": ["transfer_to_refunds"],
                                    "offered_tools": ["billing", "transfer_to_billing"]},
        "ut_name_only/support": {"unknown_tools": ["ghost"]},
        "ut_two_unknown/support": {"unknown_requests": 3, "unknown_tools": ["ghost", "phantom"],
                                   "inference_calls": 2},
    }),
    "malformed_tool_arguments": (key_trace_agent, "ma_", MA_FIRE, {
        "ma_basic/support": {"malformed_calls": 1, "tool_calls": 1, "tools": ["search"],
                             "first_malformed_arguments": BAD, "finish_reasons": ["tool_calls"],
                             "severity": "medium"},
        "ma_both_spans/support": {"malformed_calls": 1, "tool_calls": 1},
        "ma_dup_rows/support": {"malformed_calls": 1},
        "ma_nested_dup/": {"malformed_calls": 1},
        "ma_cut_off/": {"finish_reasons": ["length"]},
        "ma_mixed/support": {"malformed_calls": 2, "tool_calls": 3, "tools": ["kb", "search"],
                             "first_malformed_arguments": BAD, "models": ["gpt-4o", "gpt-4o-mini"]},
    }),
    "oversized_tool_arguments": (key_trace_agent, "ov_", OV_FIRE, {
        "ov_big/support": {"oversized_calls": 1, "reasons": ["size"], "tools": ["write_file"],
                           "longest_blob_chars": 0, "severity": "low"},
        "ov_two_agents/alpha": {"reasons": ["base64"], "longest_blob_chars": 3072},
        "ov_dup_rows/": {"oversized_calls": 1, "tool_calls": 1},
        "ov_nested_dup/": {"oversized_calls": 1, "tool_calls": 1},
        "ov_wrapped/": {"reasons": ["base64"], "longest_blob_chars": 3072},
        "ov_exact/": {"max_argument_bytes_seen": 16384, "reasons": ["size"]},
        "ov_both/": {"oversized_calls": 2, "reasons": ["base64", "size"], "tools": ["u", "w"]},
    }),
    "step_ceiling": (key_trace_agent, "sc_", SC_FIRE, {
        "sc_max_turns/support": {"how": "limit_error", "ceiling_error": "Max turns exceeded",
                                 "model_calls": 30, "tool_calls": 30, "last_finish_reasons": ["tool_calls"],
                                 "severity": "high"},
        "sc_cut_off/support": {"how": "cut_off_mid_loop", "ceiling_error": "", "model_calls": 12},
        "sc_dup_rows/support": {"model_calls": 10, "how": "cut_off_mid_loop"},
        "sc_spell_2/support": {"ceiling_error": "GraphRecursionError"},
        "sc_tool_use/support": {"last_finish_reasons": ["tool_use"]},
        "sc_bare_reason/support": {"model_calls": 11},
        "sc_responses/support": {"last_finish_reasons": ["completed"], "model_calls": 11},
    }),
}
VARIANTS = [
    ("min_unknown_requests 2", "unknown_tool_requested", "1 AS min_unknown_requests", "2 AS min_unknown_requests",
     {"ut_two_unknown/support"}),
    ("max_listed_tools 30", "unknown_tool_requested", "20 AS max_listed_tools", "30 AS max_listed_tools",
     UT_FIRE | {"ut_twenty/support"}),
    ("lookback 7600 s", "unknown_tool_requested", "600 AS lookback_s", "7600 AS lookback_s",
     UT_FIRE | {"ut_old/support"}),
    ("min_malformed_calls 2", "malformed_tool_arguments", "1 AS min_malformed_calls", "2 AS min_malformed_calls",
     {"ma_mixed/support"}),
    ("max_argument_bytes 10000", "oversized_tool_arguments", "16384 AS max_argument_bytes",
     "10000 AS max_argument_bytes", OV_FIRE | {"ov_under/", "ov_exact_less/"}),
    ("min_blob_chars 600", "oversized_tool_arguments", "1024 AS min_blob_chars", "600 AS min_blob_chars",
     OV_FIRE | {"ov_short_blob/"}),
    ("min_blob_chars 4000", "oversized_tool_arguments", "1024 AS min_blob_chars", "4000 AS min_blob_chars",
     {"ov_big/support", "ov_both/", "ov_exact/"}),
    ("min_model_calls 3", "step_ceiling", "10 AS min_model_calls", "3 AS min_model_calls",
     SC_FIRE | {"sc_nine/support", "sc_stop_at_tool/support", "sc_nested_9/support"}),
    ("min_model_calls 13", "step_ceiling", "10 AS min_model_calls", "13 AS min_model_calls",
     SC_FIRE - {"sc_cut_off/support", "sc_dup_rows/support", "sc_tool_use/support", "sc_bare_reason/support",
                "sc_responses/support", "sc_cut_off_nocap/support"}),
]


def run_query(s, sql, keyf, prefix, settings=""):
    if settings:
        sql = sql.rstrip().rstrip(";") + " " + settings
    out = s.query(sql, "JSONEachRow").bytes().decode().strip().splitlines()
    by_key = {}
    for line in out:
        r = json.loads(line)
        by_key.setdefault(keyf(r), []).append(r)
    return {k: v for k, v in by_key.items() if k.startswith(prefix)}


def same(got, want):
    if isinstance(want, (int, float)) and not isinstance(want, bool):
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
            got = set(run_query(s, sql.replace(old, new), keyf, prefix, settings))
            ok = got == expected
            bad += not ok
            print(f"{'PASS' if ok else 'FAIL'} {name} {label} ({analyzer}): {len(got)} fired"
                  + ("" if ok else f"\n  unexpected {sorted(got - expected)}, missing {sorted(expected - got)}"))
    sys.exit(1 if bad else 0)


main()
