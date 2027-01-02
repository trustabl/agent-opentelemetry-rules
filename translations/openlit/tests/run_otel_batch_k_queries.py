#!/usr/bin/env python3
"""Run the three OTel batch K OpenLIT queries (run_usage_over_limit, slow_tool_or_run,
tool_call_volume_high) against synthetic spans: cases that must fire, cases that must stay silent, and
edge cases. Uses chdb (embedded ClickHouse) with OpenLIT's otel_traces definition (openlit_schema.sql,
via openlit_schema.py).

  python3 translations/openlit/tests/run_otel_batch_k_queries.py   # needs: pip install chdb==4.5.1
Exit 0 when every case behaves, 1 otherwise.

Within each query the cases are grouped by the reviewer questions that apply to that rule: the ones
asked of earlier rules in PRs #25, #27, #29, #30, #31 and #32 (is a run judged per agent, or why not;
is a call counted once; does correct behaviour that looks like the failure stay silent; providers'
and frameworks' spellings; content capture off; the lookback), and the ones these rules raise (the
boundary at the limit, turning a limit off, a span that started before the lookback). A question that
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


def span(trace, sid, name, parent="", attrs=None, ago=60.0, dur=0.1, status="", message=""):
    """ago: seconds between the span's start and now; dur: its duration in seconds."""
    rows.append(dict(trace=trace, sid=sid, parent=parent, name=name, attrs=attrs or {}, ago=ago, dur=dur,
                     status=status or "STATUS_CODE_UNSET", message=message))


def agent(t, sid, agent_id, parent="", ago=90, dur=5.0, name=None, status="", message=""):
    """An agent run as OpenLIT 1.45.1 writes it: invoke_agent with gen_ai.agent.id and the name, and
    an unnamed turn span under it. With parent "" it is the trace's root. Returns the turn's id."""
    span(t, sid, f"invoke_agent {name or agent_id}", parent=parent, ago=ago, dur=dur, status=status,
         message=message, attrs={"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.id": agent_id,
                                 "gen_ai.agent.name": name or agent_id})
    span(t, sid + "_turn", "invoke_agent", parent=sid, attrs={"gen_ai.operation.name": "invoke_agent"},
         ago=ago - 0.01, dur=max(dur - 0.02, 0.01))
    return sid + "_turn"


# ======================================================================= run_usage_over_limit
def usage(t, sid, parent, ago, inp=None, out=None, cost=None, currency="USD", op="chat", by_name=False,
          deprecated=False, model="gpt-4o"):
    """A model call with token counts (None: not written) and OpenLIT's cost."""
    attrs = {"gen_ai.request.model": model}
    if not by_name:
        attrs["gen_ai.operation.name"] = op
    names = (("gen_ai.usage.prompt_tokens", "gen_ai.usage.completion_tokens") if deprecated
             else ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens"))
    if inp is not None:
        attrs[names[0]] = str(inp)
    if out is not None:
        attrs[names[1]] = str(out)
    if cost is not None:
        attrs["gen_ai.usage.cost"] = str(cost)
        if currency:
            attrs["gen_ai.usage.cost.currency"] = currency
    span(t, sid, f"{op} {model}", parent=parent, attrs=attrs, ago=ago, dur=1.0, status="STATUS_CODE_OK")


def usage_run(t, calls, ago=80, agent_id="support"):
    """One agent run making the calls in order: each a dict of usage() options."""
    turn = agent(t, "ag", agent_id, ago=ago + 10, dur=60)
    for i, c in enumerate(calls):
        usage(t, f"c{i}", turn, ago - 2 * i, **c)
    return turn


BIG = {"inp": 600000, "out": 100}
# Does a run over either limit fire, and which limit does it name?
usage_run("us_tokens", [BIG, BIG])                                              # fires: tokens (1,200,200)
usage_run("us_at_limit", [{"inp": 900000, "out": 100000}])                      # fires: exactly 1,000,000
usage_run("us_just_under", [{"inp": 899999, "out": 100000}])                    # silent: 999,999
usage_run("us_many_calls", [{"inp": 60000, "out": 50}] * 20)                    # fires: a loop of small calls
usage_run("us_cost", [{"inp": 1000, "out": 10, "cost": 6}, {"inp": 1000, "out": 10, "cost": 5}])  # fires: cost 11
usage_run("us_cost_no_currency", [{"inp": 1000, "out": 10, "cost": 11, "currency": ""}])  # fires: no currency = USD
usage_run("us_cost_lower", [{"inp": 1000, "out": 10, "cost": 10, "currency": "usd"}])  # fires: at 10, case ignored
usage_run("us_both", [{**BIG, "cost": 6}, {**BIG, "cost": 6}])                  # fires: tokens and cost
# Providers' and SDKs' spellings
usage_run("us_deprecated", [{**BIG, "deprecated": True}] * 2)                   # fires: prompt/completion_tokens
usage_run("us_by_name", [{**BIG, "by_name": True}] * 2)                         # fires: op from SpanName
usage_run("us_embeddings", [{"inp": 500000, "out": 100}, {"inp": 600000, "op": "embeddings"}])  # fires: embeddings count
usage_run("us_text_completion", [{**BIG, "op": "text_completion"}, {**BIG, "op": "generate_content"}])  # fires
# Why per run, not per agent?
t = "us_across_agents"                                                          # fires: 600k + 600k in one run
a = agent(t, "a1", "triage", ago=100, dur=30)
usage(t, "c1", a, 95, **BIG)
b = agent(t, "b1", "billing", ago=60, dur=30)
usage(t, "c2", b, 55, **BIG)
usage("us_two_traces_a", "c1", "", 80, **BIG)                                   # silent: two runs
usage("us_two_traces_b", "c1", "", 70, **BIG)
# Is each call counted once?
t = "us_nested"                                                                 # silent: the Anthropic SDK's own
usage_run(t, [BIG])                                                             #   span inside OpenLIT's, same tokens
usage(t, "c0in", "c0", 79.9, **BIG, op="chat", model="claude-sonnet-4-5")
t = "us_dup_rows"                                                               # fires: 2 calls, not 3
usage_run(t, [BIG, BIG])
usage(t, "c0", "ag_turn", 80, **BIG)
t = "us_dup_only"                                                               # silent: one call stored twice
usage_run(t, [BIG])
usage(t, "c0", "ag_turn", 80, **BIG)
t = "us_agent_total"                                                            # silent: an agent span's own total
turn = agent(t, "ag", "support", ago=90, dur=60)                                #   is not added to its calls
span(t, "ag", "invoke_agent support", attrs={"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.id": "support",
                                             "gen_ai.usage.input_tokens": "1200000",
                                             "gen_ai.usage.output_tokens": "200"}, ago=90, dur=60)
usage(t, "c0", turn, 80, **BIG)
# Does a run that looks like it stay silent?
usage_run("us_other_currency", [{"inp": 1000, "cost": 12, "currency": "EUR"}])  # silent: not summed with USD
usage_run("us_mixed_currency", [{"inp": 1000, "cost": 11}, {"inp": 1000, "cost": 5, "currency": "EUR"}])  # fires: 11 USD
usage_run("us_no_usage", [{}] * 5)                                              # silent: streamed, no counts
usage_run("us_partial_usage", [BIG, BIG, {}, {}, {}, {"inp": 0, "out": 5}])      # fires: counts calls without usage
usage_run("us_zero_cost", [{"inp": 1000, "cost": 0}] * 3)                       # silent: model not in the price table
usage_run("us_bad_numbers", [{"inp": "n/a", "out": "", "cost": "free"}] * 3)    # silent: not numbers
# The lookback
usage_run("us_old", [BIG, BIG], ago=OLD)                                        # silent: outside lookback


def key_trace(r):
    return r["trace_id"]


US_FIRE = {"us_tokens", "us_at_limit", "us_many_calls", "us_cost", "us_cost_no_currency", "us_cost_lower",
           "us_both", "us_deprecated", "us_by_name", "us_embeddings", "us_text_completion", "us_across_agents",
           "us_dup_rows", "us_mixed_currency", "us_partial_usage"}
US_COST = {"us_cost", "us_cost_no_currency", "us_cost_lower", "us_both", "us_mixed_currency"}


# ======================================================================= slow_tool_or_run
def tool(t, sid, name, parent, ago, dur, error=None, op=True, attrs=None):
    a = {"gen_ai.tool.name": name, **(attrs or {})}
    if op:
        a["gen_ai.operation.name"] = "execute_tool"
    if error:
        a["error.type"] = error
    span(t, sid, f"execute_tool {name}", parent=parent, attrs=a, ago=ago, dur=dur,
         status="STATUS_CODE_ERROR" if error else "STATUS_CODE_OK")


def mcp_call(t, sid, name, parent, ago, dur, args=None, openlit=False):
    """An MCP tools/call span: the MCP semantic conventions' (the MCP SDK's own), or OpenLIT's."""
    if openlit:
        payload = {"params": {"args": [name, args or {}]}}
        span(t, sid, "mcp tools/call", parent=parent, ago=ago, dur=dur, status="STATUS_CODE_OK",
             attrs={"mcp.operation.name": "tools_call", "mcp.request.payload": json.dumps(payload)})
    else:
        payload = {"method": "tools/call", "params": {"name": name, "arguments": args or {}}}
        span(t, sid, f"tools/call {name}", parent=parent, ago=ago, dur=dur, status="STATUS_CODE_OK",
             attrs={"mcp.method.name": "tools/call", "gen_ai.tool.name": name,
                    "mcp.request.payload": json.dumps(payload)})


def slow_run(t, tools, run_dur=90, ago=120, agent_id="support"):
    """One agent run: tools is a list of (name, seconds) or dicts of tool() options, then an answer."""
    turn = agent(t, "ag", agent_id, ago=ago, dur=run_dur)
    at = ago - 1
    for i, x in enumerate(tools):
        kw = x if isinstance(x, dict) else {"name": x[0], "dur": x[1]}
        tool(t, f"t{i}", parent=turn, ago=at, **kw)
        at -= kw["dur"] + 0.5
    usage(t, "c_end", turn, max(at, 0.5), inp=100, out=10)
    return turn


# Does a slow tool call fire, at its limit, on each kind of tool span?
slow_run("sl_tool", [("lookup", 0.2), ("export_report", 75)])                  # fires: tool t1 (75 s)
slow_run("sl_tool_at_limit", [("lookup", 60.0)])                               # fires: exactly 60 s
slow_run("sl_tool_under", [("lookup", 59.9)])                                  # silent
slow_run("sl_tool_failed", [{"name": "pay_invoice", "dur": 61, "error": "TimeoutError"}])  # fires: failed
slow_run("sl_by_name", [{"name": "lookup", "dur": 65, "op": False}])           # fires: op from SpanName
t = "sl_mcp"                                                                   # fires: an MCP call, not execute_tool
turn = agent(t, "ag", "support", ago=120, dur=90)
mcp_call(t, "m1", "refund", turn, 110, 70)
t = "sl_mcp_openlit"                                                           # fires: OpenLIT's MCP span
turn = agent(t, "ag", "support", ago=120, dur=90)
mcp_call(t, "m1", "refund", turn, 110, 70, openlit=True)
# Is each call counted once?
t = "sl_nested"                                                                # fires once: the app's own span
turn = agent(t, "ag", "support", ago=120, dur=100)                             #   inside OpenLIT's, same tool
tool(t, "t1", "export_report", turn, 110, 80)
tool(t, "t1in", "export_report", "t1", 109.9, 79.8)
t = "sl_nested_mcp"                                                            # fires once: execute_tool around
turn = agent(t, "ag", "support", ago=120, dur=100)                             #   the MCP client's span
tool(t, "t1", "refund", turn, 110, 80)
mcp_call(t, "m1", "refund", "t1", 109.9, 79.8)
mcp_call(t, "m1s", "refund", "m1", 109.8, 79.5)                                # and the MCP server's
t = "sl_dup_rows"                                                              # fires once: stored twice
slow_run(t, [("export_report", 75)])
tool(t, "t0", "export_report", "ag_turn", 119, 75)
t = "sl_subagent_tool"                                                         # fires: a sub-agent called as a
turn = agent(t, "ag", "orchestrator", ago=120, dur=100)                        #   tool (Agent.as_tool) is a slow
tool(t, "t1", "w_research", turn, 110, 90)                                     #   call; its own calls are quick
inner = agent(t, "w1", "worker", parent="t1", ago=109, dur=88)
tool(t, "t2", "lookup", inner, 100, 1)
# Does a slow run fire, whatever its root is?
slow_run("sl_run", [("lookup", 1)] * 5, run_dur=700, ago=720)                  # fires: run ag (700 s)
slow_run("sl_run_at_limit", [("lookup", 1)], run_dur=600, ago=650)             # fires: exactly 600 s
slow_run("sl_run_under", [("lookup", 1)], run_dur=599.9, ago=650)              # silent
t = "sl_run_dup"                                                               # fires once: the root stored twice
slow_run(t, [("lookup", 1)], run_dur=700, ago=720)
agent(t, "ag", "support", ago=720, dur=700)
t = "sl_run_ended_before"                                                      # fires for the tool only: the run
turn = agent(t, "ag", "support", ago=1400, dur=700)                            #   ended 700 s ago; a call it left
tool(t, "t0", "lookup", turn, 1300, 1250)                                      #   running ended 50 s ago
t = "sl_run_root_chat"                                                         # fires: a raw SDK call at the root
span(t, "c1", "chat gpt-4o", attrs={"gen_ai.operation.name": "chat"}, ago=660, dur=650)
t = "sl_run_http_root"                                                         # fires: an HTTP request around
span(t, "h1", "POST /ask", attrs={"http.request.method": "POST"}, ago=700, dur=650)  # the agent
usage(t, "c1", "h1", 690, inp=10, out=1)
t = "sl_both"                                                                  # fires twice: tool and run
turn = agent(t, "ag", "support", ago=720, dur=700)
tool(t, "t0", "export_report", turn, 200, 70)
slow_run("sl_tool_ended_earlier", [("export_report", 70)], run_dur=200, ago=720)  # silent: ended 649 s ago
slow_run("sl_started_long_ago", [("export_report", 1130)], run_dur=1180, ago=1200)  # fires twice: ended 20-70 s ago
# Does a slow span that is not a GenAI run, or not judged yet, stay silent?
t = "sl_non_genai_root"                                                        # silent: no GenAI or MCP span
span(t, "h1", "GET /health", ago=700, dur=690)
span(t, "h2", "SELECT", parent="h1", ago=690, dur=1)
slow_run("sl_ended_before", [("export_report", 700)], run_dur=1200, ago=7200)  # silent: ended 6000 s ago
slow_run("sl_too_long_ago", [("lookup", 1)], run_dur=8950, ago=9000)           # silent: began before longest_span_s
slow_run("sl_quick", [("lookup", 0.2), ("kb", 0.3)], run_dur=3)                # silent
slow_run("sl_override_looser", [("bulk_export", 120)])                         # fires by default (a variant allows 300 s)
slow_run("sl_override_tighter", [("quick_lookup", 10)])                        # silent by default (a variant caps at 5 s)


def key_slow(r):
    return f"{r['trace_id']}/{r['kind']}/{r['span_id']}"


SL_TOOL = {"sl_tool/tool/t1", "sl_tool_at_limit/tool/t0", "sl_tool_failed/tool/t0", "sl_by_name/tool/t0",
           "sl_mcp/tool/m1", "sl_mcp_openlit/tool/m1", "sl_nested/tool/t1", "sl_nested_mcp/tool/t1",
           "sl_dup_rows/tool/t0", "sl_subagent_tool/tool/t1", "sl_both/tool/t0",
           "sl_started_long_ago/tool/t0", "sl_override_looser/tool/t0", "sl_run_ended_before/tool/t0"}
SL_RUN = {"sl_run/run/ag", "sl_run_at_limit/run/ag", "sl_run_dup/run/ag", "sl_run_root_chat/run/c1", "sl_run_http_root/run/h1", "sl_both/run/ag",
          "sl_started_long_ago/run/ag"}


# ======================================================================= tool_call_volume_high
def calls(t, n, parent, ago=100, name="search", args=lambda i: json.dumps({"q": f"step {i}"}), op=True,
          prefix="t", nested=False):
    """n tool calls in order; args(i) gives the arguments text (None: not recorded)."""
    for i in range(n):
        a = args(i) if callable(args) else args
        nm = name(i) if callable(name) else name
        attrs = {"gen_ai.tool.name": nm}
        if op:
            attrs["gen_ai.operation.name"] = "execute_tool"
        if a is not None:
            attrs["gen_ai.tool.call.arguments"] = a
        span(t, f"{prefix}{i}", f"execute_tool {nm}", parent=parent, attrs=attrs, ago=ago - i, dur=0.2,
             status="STATUS_CODE_OK")
        if nested:  # the app's own span for the same call, inside OpenLIT's
            span(t, f"{prefix}{i}in", f"execute_tool {nm}", parent=f"{prefix}{i}", ago=ago - i - 0.01, dur=0.1,
                 attrs={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": nm}, status="STATUS_CODE_OK")


def vol_run(t, n, agent_id="support", ago=120, status="", message="", **kw):
    turn = agent(t, "ag", agent_id, ago=ago, dur=60, status=status, message=message)
    calls(t, n, turn, ago=ago - 5, **kw)
    return turn


# Does an agent run with many different calls fire, on each kind of tool span?
vol_run("vo_many", 30)                                                         # fires: 30 distinct
vol_run("vo_mixed_tools", 30, name=lambda i: ["search", "fetch", "read"][0 if i < 12 else 1 if i < 22 else 2])  # fires
vol_run("vo_no_args", 30, args=None)                                           # fires: capture off, each distinct
vol_run("vo_by_name", 30, op=False)                                            # fires: op from SpanName
t = "vo_mcp"                                                                   # fires: MCP calls, distinct arguments
turn = agent(t, "ag", "support", ago=120, dur=60)
for i in range(30):
    mcp_call(t, f"m{i}", "search", turn, 110 - i, 0.2, args={"q": f"step {i}"})
vol_run("vo_same_args", 30, name=lambda i: f"tool_{i}", args=json.dumps({"q": "x"}))  # fires: 30 tools, same args
t = "vo_mcp_repeats"                                                           # silent: 40 MCP calls, 10 distinct
turn = agent(t, "ag", "support", ago=120, dur=60)
for i in range(40):
    mcp_call(t, f"m{i}", "search", turn, 110 - i, 0.2, args={"q": f"step {i % 10}"})
# Is each call counted once?
vol_run("vo_nested", 30, nested=True)                                          # fires: 30 calls, not 60
t = "vo_dup_rows"                                                              # fires: 30 calls, 5 stored twice
turn = vol_run(t, 30)
calls(t, 5, turn, ago=115)
# Why per agent run?
t = "vo_two_agents"                                                            # silent: 20 + 20, two agent runs
a = agent(t, "a1", "triage", ago=120, dur=40)
calls(t, 20, a, ago=118)
b = agent(t, "b1", "billing", ago=70, dur=40)
calls(t, 20, b, ago=68, prefix="u")
vol_run("vo_two_traces_a", 20)                                                 # silent: two runs
vol_run("vo_two_traces_b", 20)
# Does a run that looks like it stay silent?
vol_run("vo_29", 29)                                                           # silent: under the limit
vol_run("vo_repeats", 40, args=lambda i: json.dumps({"q": f"step {i % 10}"}))  # silent: 10 distinct (repeat rules')
vol_run("vo_ceiling", 35, status="STATUS_CODE_ERROR", message="Max turns (30) exceeded")  # silent: step_ceiling's
t = "vo_ceiling_graph"                                                         # silent: LangGraph's limit
turn = vol_run(t, 35)
span(t, "g1", "LangGraph", parent="ag", ago=119, dur=50, status="STATUS_CODE_ERROR",
     attrs={"error.type": "GraphRecursionError"})
vol_run("vo_old", 30, ago=OLD)                                                 # silent: outside lookback


def key_agent(r):
    return f"{r['trace_id']}/{r['agent_id']}"


VO_FIRE = {"vo_many/support", "vo_mixed_tools/support", "vo_no_args/support", "vo_by_name/support",
           "vo_mcp/support", "vo_nested/support", "vo_dup_rows/support", "vo_same_args/support"}

CASES = {
    "run_usage_over_limit": (key_trace, "us_", US_FIRE, {
        "us_tokens": {"total_tokens": 1200200, "input_tokens": 1200000, "output_tokens": 200, "over": ["tokens"],
                      "model_calls": 2, "calls_without_usage": 0, "models": ["gpt-4o"], "agent_ids": ["support"],
                      "cost": 0, "currency": "USD", "severity": "medium"},
        "us_at_limit": {"total_tokens": 1000000},
        "us_many_calls": {"model_calls": 20, "total_tokens": 1201000},
        "us_cost": {"over": ["cost"], "cost": 11},
        "us_cost_no_currency": {"over": ["cost"]},
        "us_both": {"over": ["tokens", "cost"], "cost": 12},
        "us_embeddings": {"total_tokens": 1100100, "model_calls": 2},
        "us_across_agents": {"agent_ids": ["billing", "triage"]},
        "us_dup_rows": {"total_tokens": 1200200, "model_calls": 2},
        "us_mixed_currency": {"cost": 11, "other_currencies": ["EUR"]},
        "us_partial_usage": {"model_calls": 6, "calls_without_usage": 3},
    }),
    "slow_tool_or_run": (key_slow, "sl_", SL_TOOL | SL_RUN, {
        "sl_tool/tool/t1": {"name": "export_report", "duration_s": 75, "limit_s": 60, "failed": False,
                            "agent_ids": ["support"], "severity": "low"},
        "sl_tool_failed/tool/t0": {"failed": True},
        "sl_mcp_openlit/tool/m1": {"name": "refund"},
        "sl_nested/tool/t1": {"duration_s": 80},
        "sl_nested_mcp/tool/t1": {"duration_s": 80},
        "sl_subagent_tool/tool/t1": {"name": "w_research", "agent_ids": ["orchestrator"]},
        "sl_run/run/ag": {"name": "invoke_agent support", "duration_s": 700, "limit_s": 600,
                          "agent_ids": ["support"]},
        "sl_run_http_root/run/h1": {"name": "POST /ask", "agent_ids": []},
        "sl_started_long_ago/run/ag": {"duration_s": 1180},
    }),
    "tool_call_volume_high": (key_agent, "vo_", VO_FIRE, {
        "vo_many/support": {"distinct_calls": 30, "tool_calls": 30, "calls_without_arguments": 0,
                            "top_tools": [["search", 30]], "severity": "low"},
        "vo_mixed_tools/support": {"top_tools": [["search", 12], ["fetch", 10], ["read", 8]]},
        "vo_no_args/support": {"calls_without_arguments": 30},
        "vo_nested/support": {"tool_calls": 30},
        "vo_dup_rows/support": {"tool_calls": 30, "distinct_calls": 30},
    }),
}
VARIANTS = [
    ("token limit off", "run_usage_over_limit", "1000000 AS max_run_tokens", "0 AS max_run_tokens", US_COST),
    ("cost limit off", "run_usage_over_limit", "10 AS max_run_cost", "0 AS max_run_cost",
     US_FIRE - US_COST | {"us_both"}),
    ("max_run_tokens 600000", "run_usage_over_limit", "1000000 AS max_run_tokens", "600000 AS max_run_tokens",
     US_FIRE | {"us_just_under", "us_two_traces_a", "us_two_traces_b", "us_nested", "us_dup_only",
                "us_agent_total"}),
    ("cost_currency EUR", "run_usage_over_limit", "'USD' AS cost_currency", "'EUR' AS cost_currency",
     US_FIRE - US_COST | {"us_both", "us_cost_no_currency", "us_other_currency"}),
    ("lookback 7600 s", "run_usage_over_limit", "600 AS lookback_s", "7600 AS lookback_s", US_FIRE | {"us_old"}),
    ("tool check off", "slow_tool_or_run", "60 AS max_tool_seconds", "0 AS max_tool_seconds", SL_RUN),
    ("run check off", "slow_tool_or_run", "600 AS max_run_seconds", "0 AS max_run_seconds", SL_TOOL),
    ("per-tool limits", "slow_tool_or_run", "CAST([], 'Array(Tuple(String, Float64))') AS tool_max_seconds",
     "CAST([('bulk_export', 300), ('quick_lookup', 5)], 'Array(Tuple(String, Float64))') AS tool_max_seconds",
     SL_TOOL - {"sl_override_looser/tool/t0"} | SL_RUN | {"sl_override_tighter/tool/t0"}),
    ("longest_span_s 10000", "slow_tool_or_run", "7200 AS longest_span_s", "10000 AS longest_span_s",
     SL_TOOL | SL_RUN | {"sl_too_long_ago/run/ag"}),
    ("max_tool_seconds 76", "slow_tool_or_run", "60 AS max_tool_seconds", "76 AS max_tool_seconds",
     {"sl_nested/tool/t1", "sl_nested_mcp/tool/t1", "sl_subagent_tool/tool/t1",
      "sl_started_long_ago/tool/t0", "sl_override_looser/tool/t0", "sl_run_ended_before/tool/t0"} | SL_RUN),
    ("max_tool_calls 20", "tool_call_volume_high", "30 AS max_tool_calls", "20 AS max_tool_calls",
     VO_FIRE | {"vo_two_agents/triage", "vo_two_agents/billing", "vo_two_traces_a/support",
                "vo_two_traces_b/support", "vo_29/support"}),
    ("ceiling pattern matches nothing", "tool_call_volume_high",
     "\n    AS ceiling_error_pattern,", "\n    AS unused_pattern, 'zzneverzz' AS ceiling_error_pattern,", None),
    ("lookback 7600 s", "tool_call_volume_high", "600 AS lookback_s", "7600 AS lookback_s",
     VO_FIRE | {"vo_old/support"}),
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
    if isinstance(want, bool):
        return got in (want, int(want), str(want).lower())
    if isinstance(want, (int, float)):
        try:
            return abs(float(got) - float(want)) < 1e-6
        except (TypeError, ValueError):
            return False
    if isinstance(want, list) and isinstance(got, list):
        return len(got) == len(want) and all(same(g, w) for g, w in zip(got, want))
    return got == want


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    base = s.query("SELECT toString(now64(9))", "CSV").bytes().decode().strip().strip('"')
    now = f"toDateTime64({q(base)}, 9)"
    for r in rows:
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, SpanKind, Duration, "
            "StatusCode, StatusMessage, SpanAttributes) VALUES "
            f"({now} - toIntervalMillisecond({int(r['ago'] * 1000)}), {q(r['trace'])}, {q(r['sid'])}, "
            f"{q(r['parent'])}, {q(r['name'])}, 'Client', {int(r['dur'] * 1e9)}, {q(r['status'])}, "
            f"{q(r['message'])}, {m(r['attrs'])})"
        )
    # the ceiling variant: every case that fires, plus the two runs a step limit stopped
    for i, v in enumerate(VARIANTS):
        if v[4] is None:
            VARIANTS[i] = v[:4] + (VO_FIRE | {"vo_ceiling/support", "vo_ceiling_graph/support"},)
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
