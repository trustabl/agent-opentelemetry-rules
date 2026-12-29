#!/usr/bin/env python3
"""Run the three OTel batch F OpenLIT queries (served_model_mismatch, tool_thrashing,
delegation_loop) against synthetic spans: cases that must fire, cases that must stay silent, and
edge cases. Uses chdb (embedded ClickHouse) with OpenLIT's otel_traces definition
(openlit_schema.sql, via openlit_schema.py).

  python3 translations/openlit/tests/run_otel_batch_f_queries.py   # needs: pip install chdb==4.5.1
Exit 0 when every case behaves, 1 otherwise.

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

rows = []  # dicts


def q(s):
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


def m(d):
    return "map(" + ",".join(f"{q(k)},{q(v)}" for k, v in (d or {}).items()) + ")"


def span(trace, sid, name, parent="", attrs=None, ago=60.0):
    rows.append(dict(trace=trace, sid=sid, parent=parent, name=name, attrs=attrs or {}, ago=ago))


OLD = 7200  # seconds: outside the queries' lookback (600)


def agent(t, sid, agent_id, parent="", ago=90, name=None):
    """An agent run as OpenLIT 1.45.1 writes it: the run's invoke_agent span carries gen_ai.agent.id
    (and the name), and each turn is an unnamed invoke_agent child under which tool and chat spans
    sit. Returns the turn's span id."""
    a = {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.id": agent_id}
    if name:
        a["gen_ai.agent.name"] = name
    span(t, sid, f"invoke_agent {name or agent_id}", parent=parent, attrs=a, ago=ago)
    span(t, sid + "_turn", "invoke_agent", parent=sid, attrs={"gen_ai.operation.name": "invoke_agent"},
         ago=ago - 0.1)
    return sid + "_turn"


# ======================================================================= served_model_mismatch
def call(t, sid, requested, served, ago=30, op="chat", name=None, parent="", extra=None):
    a = {"gen_ai.provider.name": "openai"}
    if op:
        a["gen_ai.operation.name"] = op
    if requested is not None:
        a["gen_ai.request.model"] = requested
    if served is not None:
        a["gen_ai.response.model"] = served
    a.update(extra or {})
    span(t, sid, name or f"{op or 'chat'} {requested}", parent=parent, attrs=a, ago=ago)


call("sm_router", "c1", "openrouter/openai/gpt-4o", "anthropic/claude-3-haiku")   # fires: a router's fallback
call("sm_cheaper", "c1", "gpt-5", "gpt-5-mini-2025-08-07", 40)                     # fires: a smaller model,
call("sm_cheaper", "c2", "gpt-5", "gpt-5-mini-2025-08-07", 30)                     #   twice (one row, calls 2)
call("sm_upgrade", "c1", "gpt-4o-mini", "gpt-4o-2024-08-06")                       # fires: either way
call("sm_azure", "c1", "my-gpt4-prod", "gpt-4o-2024-08-06")                        # fires: a deployment name
call("sm_by_name", "c1", "gpt-5", "gpt-5-mini", op=None, name="chat gpt-5")        # fires: SpanName fallback
call("sm_two_pairs", "c1", "gpt-5", "gpt-5-mini", 40)                              # fires twice: two pairs
call("sm_two_pairs", "c2", "claude-opus-4-1", "claude-3-5-haiku-20241022", 30)
turn = agent("sm_agent", "ag", "support")                                          # fires; agent id inherited
call("sm_agent", "c1", "gpt-5", "gpt-5-mini", parent=turn)
call("sm_nested_dup", "c1", "claude-opus-4-1", "claude-3-5-haiku-20241022", 30)   # fires once: the SDK's
call("sm_nested_dup", "c1sdk", "claude-opus-4-1", "claude-3-5-haiku-20241022", 29.9, parent="c1",
     name="anthropic.messages.create")                                             #   own span is skipped
call("sm_dup_rows", "c1", "gpt-5", "gpt-5-mini", 30)                               # fires once: stored twice
call("sm_dup_rows", "c1", "gpt-5", "gpt-5-mini", 30)
for i, (rq, sv) in enumerate([("gpt-4o", "gpt-4o-2024-08-06"),                     # silent: the same model
                              ("claude-sonnet-4-5", "claude-sonnet-4-5-20250929"),
                              ("gpt-4", "gpt-4-0613"),
                              ("gemini-1.5-flash", "gemini-1.5-flash-002"),
                              ("mistral-large-latest", "mistral-large-2411"),
                              ("claude-3-5-sonnet-latest", "claude-3-5-sonnet-20241022"),
                              ("us.anthropic.claude-3-5-sonnet-20240620-v1:0",
                               "anthropic.claude-3-5-sonnet-20240620-v1:0"),
                              ("models/gemini-2.5-flash", "gemini-2.5-flash"),
                              ("GPT-4o ", "gpt-4o-2024-08-06"),
                              ("o1", "o1-2024-12-17"),
                              ("anthropic.claude-3-haiku-20240307-v1:0", "anthropic.claude-3-haiku-20240307-v1:0"),
                              ("claude-3-5-haiku@20241022", "claude-3-5-haiku-20241022"),
                              ("claude-opus-4-0", "claude-opus-4-20250514"),       # review of PR #27:
                              ("claude-sonnet-4-0", "claude-sonnet-4-20250514"),   #   Anthropic -0 aliases
                              ("gpt-4-turbo-preview", "gpt-4-0125-preview")]):     #   a default alias
    call(f"sm_same_{i}", "c1", rq, sv)
call("sm_alias_other", "c1", "claude-opus-4-0", "claude-sonnet-4-20250514")  # fires: another model
call("sm_turbo_other", "c1", "gpt-4-turbo-preview", "gpt-4o-2024-08-06")       # fires: not the alias's
call("sm_no_served", "c1", "gpt-5", None)                                          # silent: nothing to compare
call("sm_no_requested", "c1", None, "gpt-5-mini")                                  # silent
call("sm_blank_served", "c1", "gpt-5", "")                                         # silent
call("sm_tool_span", "c1", "gpt-5", "gpt-5-mini", op="execute_tool")               # silent: not inference
call("sm_op_wins", "c1", "gpt-5", "gpt-5-mini", op="execute_tool", name="chat x")  # silent
call("sm_embeddings", "c1", "gpt-5", "gpt-5-mini", op="embeddings")                # silent
call("sm_old", "c1", "gpt-5", "gpt-5-mini", ago=OLD)                               # silent: outside lookback


# ======================================================================= tool_thrashing
def tool(t, sid, name, ago, op="execute_tool", sname=None, parent="root"):
    a = {"gen_ai.tool.name": name}
    if op:
        a["gen_ai.operation.name"] = op
    span(t, sid, sname or f"execute_tool {name}", parent=parent, attrs=a, ago=ago)


def tools(t, names, start=60, parent="root", **kw):
    for i, n in enumerate(names):
        tool(t, f"t{i}", n, start - i, parent=parent, **kw)


tools("tt_pair6", ["a", "b"] * 3)                                 # fires: two tools, three rounds
tools("tt_triple", ["a", "b", "c"] * 3)                           # fires: three-tool cycle
tools("tt_quad", ["a", "b", "c", "d"] * 3)                        # fires: four-tool cycle
tools("tt_earlier", ["a", "b"] * 3 + ["c", "d", "e"])             # fires: broken out of later
tools("tt_long", ["x"] + ["a", "b"] * 5)                          # fires: latest window
tools("tt_by_name", ["a", "b"] * 3, op=None)                      # fires: SpanName fallback
tools("tt_aaba", ["a", "a", "b"] * 3)                             # fires: a cycle may repeat a tool inside
tools("tt_two_cycles", ["a", "b"] * 3 + ["c", "d"] * 3)           # fires: the latest cycle is reported
tools("tt_pair5", ["a", "b", "a", "b", "a"])                      # silent: two and a half rounds
tools("tt_triple_short", ["a", "b", "c"] * 2)                     # silent: two rounds
tools("tt_five", ["a", "b", "c", "d", "e"] * 3)                   # silent: longer than max_cycle_length
tools("tt_same", ["a"] * 6)                                       # silent: one tool (tool_loop's)
tools("tt_broken", ["a", "b", "a", "b", "c", "a", "b"])           # silent: broken by c
tools("tt_op_wins", ["a", "b"] * 3, op="chat", sname="execute_tool w")  # silent
tools("tt_old", ["a", "b"] * 3, start=OLD + 10)                   # silent: outside lookback
x, y = agent("tt_agents", "ax", "x"), agent("tt_agents", "ay", "y")
for i in range(6):                                                # silent: x calls a, y calls b, interleaved
    tool("tt_agents", f"t{i}", "a" if i % 2 == 0 else "b", 60 - i, parent=x if i % 2 == 0 else y)
w = agent("tt_agent_one", "ag", "worker")                         # fires for worker (id inherited)
tools("tt_agent_one", ["a", "b"] * 3, parent=w)
tools("tt_nested_dup", ["a", "b"] * 3)                            # fires: the inner copy of the 3rd call
tool("tt_nested_dup", "t2in", "a", 57.9, parent="t2")             #   is skipped
tools("tt_dup_rows", ["a", "b"] * 3)                              # fires: the 3rd call stored twice
tool("tt_dup_rows", "t2", "a", 58)


# ======================================================================= delegation_loop
def run(t, sid, name, parent="", ago=90, with_id=True, aid=None):
    """An agent run: its invoke_agent span, named, with an id unless with_id is False; returns its
    turn span id."""
    a = {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": name}
    if with_id:
        a["gen_ai.agent.id"] = aid or f"{sid}-oid"          # OpenLIT: a new id per run
    span(t, sid, f"invoke_agent {name}", parent=parent, attrs=a, ago=ago)
    span(t, sid + "_turn", "invoke_agent", parent=sid, attrs={"gen_ai.operation.name": "invoke_agent"},
         ago=ago - 0.05)
    return sid + "_turn"


def nested(t, names, ago=90, **kw):
    """Agent i runs agent i+1 as a tool: execute_tool, then an unnamed invoke_agent, then the run."""
    parent = "wf"
    span(t, "wf", "invoke_workflow", attrs={"gen_ai.operation.name": "invoke_workflow"}, ago=ago + 1)
    for i, n in enumerate(names):
        turn = run(t, f"r{i}", n, parent=parent, ago=ago - i, **kw)
        if i < len(names) - 1:
            span(t, f"tool{i}", f"execute_tool w_l{i + 1}", parent=turn,
                 attrs={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": f"w_l{i + 1}"},
                 ago=ago - i - 0.5)
            span(t, f"wrap{i}", "invoke_agent", parent=f"tool{i}", attrs={"gen_ai.operation.name": "invoke_agent"},
                 ago=ago - i - 0.6)
            parent = f"wrap{i}"


def handoffs(t, names, ago=90):
    """OpenLIT's handoff shape: each agent run is a sibling under the workflow's invoke_agent, and a
    handoff is an 'invoke_agent <target>' span, with the name and no id, inside the source's turn."""
    span(t, "wf", "invoke_workflow", attrs={"gen_ai.operation.name": "invoke_workflow"}, ago=ago + 2)
    span(t, "top", "invoke_agent", parent="wf", attrs={"gen_ai.operation.name": "invoke_agent"}, ago=ago + 1)
    for i, n in enumerate(names):
        turn = run(t, f"r{i}", n, parent="top", ago=ago - i)
        if i < len(names) - 1:
            span(t, f"h{i}", f"invoke_agent {names[i + 1]}", parent=turn,
                 attrs={"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": names[i + 1]},
                 ago=ago - i - 0.5)


TB = ["triage", "billing"]
nested("dl_nested5", TB * 2 + ["triage"])                 # fires: 4 delegations, 3 back
nested("dl_nested4", TB * 2)                              # silent: 2 back (Dunetrace's 4 runs)
handoffs("dl_handoff6", TB * 3)                           # fires: 5 handoffs, 4 back
handoffs("dl_handoff2", TB)                               # silent: one handoff
nested("dl_three", ["a", "b", "c", "a", "b", "c"])        # fires: a three-agent cycle, 2 repeated
# Review of PR #27: a hub routing to different agents once each is not a loop.
handoffs("dl_hub", ["triage", "billing", "triage", "refund", "triage", "shipping", "triage"])  # silent
nested("dl_hub_nested", ["triage", "billing", "triage", "refund", "triage", "shipping", "triage"])  # silent
handoffs("dl_hub_revisit", ["triage", "billing", "triage", "refund", "triage", "billing", "triage"])  # fires
span("dl_tree3", "wf", "invoke_workflow", attrs={"gen_ai.operation.name": "invoke_workflow"}, ago=95)
oturn = run("dl_tree3", "o", "orchestrator", parent="wf", ago=94)
for i in range(3):                                        # silent: orchestrator -> worker -> sub-worker,
    span("dl_tree3", f"tool{i}", "execute_tool w", parent=oturn,   # three times (called again from above)
         attrs={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "w"}, ago=90 - i * 2)
    wturn = run("dl_tree3", f"w{i}", "worker", parent=f"tool{i}", ago=89.9 - i * 2)
    span("dl_tree3", f"wtool{i}", "execute_tool x", parent=wturn,
         attrs={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "x"}, ago=89.5 - i * 2)
    run("dl_tree3", f"x{i}", "sub_worker", parent=f"wtool{i}", ago=89.4 - i * 2)
nested("dl_self_in_loop", TB * 2 + ["triage"])            # fires: delegations 4; triage nested in itself
span("dl_self_in_loop", "self", "invoke_agent triage", parent="r4_turn",   # is not a delegation
     attrs={"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "triage"}, ago=85)
nested("dl_new_ids", ["x", "y", "x", "y", "x"])            # fires: one name, a new id per run (OpenLIT)
span("dl_orch", "wf", "invoke_workflow", attrs={"gen_ai.operation.name": "invoke_workflow"}, ago=95)
oturn = run("dl_orch", "o", "orchestrator", parent="wf", ago=94)
for i in range(5):                                        # silent: forward delegations only
    span("dl_orch", f"tool{i}", "execute_tool w", parent=oturn,
         attrs={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "w"}, ago=90 - i)
    run("dl_orch", f"w{i}", "worker", parent=f"tool{i}", ago=89.9 - i)


def id_only(t, sid, aid, parent, ago):
    span(t, sid, "invoke_agent", parent=parent,
         attrs={"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.id": aid}, ago=ago)


parent = ""
for i, aid in enumerate(["p", "q", "p", "q", "p"]):     # fires: no names, the id decides
    id_only("dl_id_fallback", f"r{i}", aid, parent, 90 - i)
    parent = f"r{i}"
nested("dl_dup_rows", TB * 2 + ["triage"])                # fires: delegations 4, not 5 (r3 stored twice)
run("dl_dup_rows", "r3", "billing", parent="wrap2", ago=87)
parent = ""
for i in range(5):                                        # silent: an agent nested in itself
    span("dl_self", f"r{i}", "invoke_agent triage", parent=parent,
         attrs={"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "triage"}, ago=90 - i)
    parent = f"r{i}"
parent = ""
for i, n in enumerate(TB * 2 + ["triage"]):               # fires: SpanName fallback
    span("dl_by_name", f"r{i}", f"invoke_agent {n}", parent=parent, attrs={"gen_ai.agent.name": n}, ago=90 - i)
    parent = f"r{i}"
parent = ""
for i, n in enumerate(TB * 2 + ["triage"]):               # silent: not invoke_agent
    span("dl_chat_names", f"r{i}", f"chat {n}", parent=parent,
         attrs={"gen_ai.operation.name": "chat", "gen_ai.agent.name": n}, ago=90 - i)
    parent = f"r{i}"
nested("dl_old", TB * 2 + ["triage"], ago=OLD + 10)       # silent: outside lookback


def key_trace(r):
    return r["trace_id"]


def key_trace_agent(r):
    return f"{r['trace_id']}/{r['agent_id']}"


def key_model(r):
    return f"{r['trace_id']}/{r['requested_model']}>{r['served_model']}"


SM_FIRE = {"sm_router/openrouter/openai/gpt-4o>anthropic/claude-3-haiku", "sm_cheaper/gpt-5>gpt-5-mini-2025-08-07",
           "sm_upgrade/gpt-4o-mini>gpt-4o-2024-08-06", "sm_azure/my-gpt4-prod>gpt-4o-2024-08-06",
           "sm_by_name/gpt-5>gpt-5-mini", "sm_two_pairs/gpt-5>gpt-5-mini",
           "sm_two_pairs/claude-opus-4-1>claude-3-5-haiku-20241022", "sm_agent/gpt-5>gpt-5-mini",
           "sm_nested_dup/claude-opus-4-1>claude-3-5-haiku-20241022", "sm_dup_rows/gpt-5>gpt-5-mini",
           "sm_alias_other/claude-opus-4-0>claude-sonnet-4-20250514",
           "sm_turbo_other/gpt-4-turbo-preview>gpt-4o-2024-08-06"}
TT_FIRE = {"tt_pair6/", "tt_triple/", "tt_quad/", "tt_earlier/", "tt_long/", "tt_by_name/", "tt_aaba/",
           "tt_agent_one/worker", "tt_nested_dup/", "tt_dup_rows/", "tt_two_cycles/"}
DL_FIRE = {"dl_nested5", "dl_handoff6", "dl_three", "dl_new_ids", "dl_id_fallback", "dl_by_name",
           "dl_hub_revisit", "dl_dup_rows", "dl_self_in_loop"}
CASES = {
    "served_model_mismatch": (key_model, "sm_", SM_FIRE, {
        "sm_router/openrouter/openai/gpt-4o>anthropic/claude-3-haiku": {
            "requested_family": "gpt-4o", "served_family": "claude-3-haiku", "calls": 1,
            "providers": ["openai"], "severity": "medium"},
        "sm_cheaper/gpt-5>gpt-5-mini-2025-08-07": {"calls": 2, "served_family": "gpt-5-mini"},
        "sm_agent/gpt-5>gpt-5-mini": {"agent_id": "support"},
        "sm_nested_dup/claude-opus-4-1>claude-3-5-haiku-20241022": {"calls": 1},
        "sm_dup_rows/gpt-5>gpt-5-mini": {"calls": 1},
    }),
    "tool_thrashing": (key_trace_agent, "tt_", TT_FIRE, {
        "tt_pair6/": {"cycle_length": 2, "cycle": ["a", "b"], "window_calls": 6, "tool_calls": 6,
                      "severity": "medium"},
        "tt_triple/": {"cycle_length": 3, "cycle": ["a", "b", "c"], "window_calls": 9},
        "tt_quad/": {"cycle_length": 4, "window_calls": 12},
        "tt_earlier/": {"cycle": ["a", "b"], "tool_calls": 9},
        "tt_long/": {"cycle": ["a", "b"], "tool_calls": 11},
        "tt_aaba/": {"cycle": ["a", "a", "b"]},
        "tt_two_cycles/": {"cycle": ["c", "d"], "tool_calls": 12},
        "tt_nested_dup/": {"tool_calls": 6},
        "tt_dup_rows/": {"tool_calls": 6},
    }),
    "delegation_loop": (key_trace, "dl_", DL_FIRE, {
        "dl_nested5": {"repeated_delegations": 2, "delegations": 4, "loop_agents": ["billing", "triage"],
                       "delegation_sequence": ["triage -> billing", "billing -> triage", "triage -> billing",
                                               "billing -> triage"], "severity": "high"},
        "dl_handoff6": {"repeated_delegations": 3, "delegations": 5},
        "dl_three": {"repeated_delegations": 2, "loop_agents": ["a", "b", "c"]},
        "dl_hub_revisit": {"repeated_delegations": 2, "delegations": 6, "loop_agents": ["billing", "triage"]},
        "dl_dup_rows": {"delegations": 4, "repeated_delegations": 2},
        "dl_self_in_loop": {"delegations": 4},
        "dl_id_fallback": {"loop_agents": ["p", "q"]},
    }),
}
VARIANTS = [
    ("aliases plus the Azure deployment", "served_model_mismatch",
     "CAST([('gpt-4-turbo-preview', 'gpt-4-0125-preview')], 'Array(Tuple(String, String))') AS aliases",
     "CAST([('gpt-4-turbo-preview', 'gpt-4-0125-preview'), ('my-gpt4-prod', 'gpt-4o')], "
     "'Array(Tuple(String, String))') AS aliases",
     SM_FIRE - {"sm_azure/my-gpt4-prod>gpt-4o-2024-08-06"}),
    ("no default aliases", "served_model_mismatch",
     "CAST([('gpt-4-turbo-preview', 'gpt-4-0125-preview')], 'Array(Tuple(String, String))') AS aliases",
     "CAST([], 'Array(Tuple(String, String))') AS aliases",
     SM_FIRE | {"sm_same_14/gpt-4-turbo-preview>gpt-4-0125-preview"}),
    ("lookback 7300 s", "served_model_mismatch", "600 AS lookback_s", "7300 AS lookback_s",
     SM_FIRE | {"sm_old/gpt-5>gpt-5-mini"}),
    ("min_repetitions 2", "tool_thrashing", "3 AS min_repetitions", "2 AS min_repetitions",
     TT_FIRE | {"tt_pair5/", "tt_triple_short/", "tt_broken/"}),
    ("max_cycle_length 5", "tool_thrashing", "4 AS max_cycle_length", "5 AS max_cycle_length",
     TT_FIRE | {"tt_five/"}),
    ("min_cycle_length 3", "tool_thrashing", "2 AS min_cycle_length", "3 AS min_cycle_length",
     {"tt_triple/", "tt_quad/", "tt_aaba/"}),
    ("min_repeated_delegations 1", "delegation_loop", "2 AS min_repeated_delegations",
     "1 AS min_repeated_delegations", DL_FIRE | {"dl_nested4"}),
    ("min_repeated_delegations 3", "delegation_loop", "2 AS min_repeated_delegations",
     "3 AS min_repeated_delegations", {"dl_handoff6"}),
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
            "SpanAttributes) VALUES "
            f"({now} - toIntervalMillisecond({int(r['ago'] * 1000)}), {q(r['trace'])}, {q(r['sid'])}, "
            f"{q(r['parent'])}, {q(r['name'])}, 'Client', {m(r['attrs'])})"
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
