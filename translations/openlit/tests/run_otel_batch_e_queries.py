#!/usr/bin/env python3
"""Run the five OTel batch E OpenLIT queries (context_bloat, cascading_tool_failure,
early_tool_failure, repeated_credential_reads, skill_digest_unverified) against
synthetic spans: cases that must fire, cases that must stay silent, and edge cases. Uses chdb
(embedded ClickHouse) with OpenLIT's otel_traces definition (openlit_schema.sql, via
openlit_schema.py).

  python3 translations/openlit/tests/run_otel_batch_e_queries.py   # needs: pip install chdb==4.5.1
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


def call(t, sid, reasons=None, ago=30, op="chat", name=None, raw=None, out=None, extra=None):
    """One inference span. reasons: list written as JSON; raw: written as given; out: output_tokens."""
    a = {}
    if op:
        a["gen_ai.operation.name"] = op
    if raw is not None:
        a["gen_ai.response.finish_reasons"] = raw
    elif reasons is not None:
        a["gen_ai.response.finish_reasons"] = json.dumps(reasons)
    if out is not None:
        a["gen_ai.usage.output_tokens"] = str(out)
    a.update(extra or {})
    span(t, sid, name or f"{op or 'chat'} model", attrs=a, ago=ago)



def tool(t, sid, name, ago, err=None, op="execute_tool", sname=None, parent="root", extra=None):
    a = {"gen_ai.tool.name": name}
    if op:
        a["gen_ai.operation.name"] = op
    if err:
        a["error.type"] = err
    a.update(extra or {})
    span(t, sid, sname or f"execute_tool {name}", parent=parent, attrs=a, ago=ago)


def root(t, ago=100):
    span(t, "root", "invoke_agent support", attrs={"gen_ai.operation.name": "invoke_agent"}, ago=ago)


def chat(t, sid, tokens, ago, agent=None, op="chat", name=None, parent="root"):
    a = {"gen_ai.request.model": "gpt-5"}
    if op:
        a["gen_ai.operation.name"] = op
    if tokens is not None:
        a["gen_ai.usage.input_tokens"] = str(tokens)
    if agent:
        a["gen_ai.agent.id"] = agent
    span(t, sid, name or f"{op or 'chat'} gpt-5", parent=parent, attrs=a, ago=ago)


def agent(t, sid, agent_id, parent="", ago=90):
    """An invoke_agent span as OpenLIT 1.45.1 writes it: the agent's span carries gen_ai.agent.id and
    each turn is an unnamed invoke_agent child, under which the tool and chat spans sit."""
    span(t, sid, f"invoke_agent {agent_id}", parent=parent,
         attrs={"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.id": agent_id}, ago=ago)
    span(t, sid + "_turn", "invoke_agent", parent=sid, attrs={"gen_ai.operation.name": "invoke_agent"}, ago=ago - 1)
    return sid + "_turn"


# ======================================================================= context_bloat
for i, n in enumerate([1000, 2000, 3500]):
    chat("cb_fire", f"c{i}", n, 50 - i)                                  # fires: 3.5x, last 3500
for i, n in enumerate([800, 1500, 2600, 5000]):
    chat("cb_four", f"c{i}", n, 50 - i)                                  # fires: 6.25x
for i, n in enumerate([1000, 2000, 3000]):
    chat("cb_exact", f"c{i}", n, 50 - i)                                 # fires: exactly 3.0
for i, n in enumerate([1000, None, 1800, "", 3200]):
    chat("cb_skip_missing", f"c{i}", n, 50 - i)                          # fires: missing counts skipped
for i, n in enumerate([1000, 2000, 3500]):
    chat("cb_by_name", f"c{i}", n, 50 - i, op=None, name="chat claude")  # fires: SpanName fallback
for i, n in enumerate([1000, 2000, 4000]):
    chat("cb_agents", f"a{i}", n, 50 - i, agent="planner")               # fires for planner only
for i, n in enumerate([100, 150, 200]):
    chat("cb_agents", f"b{i}", n, 49 - i, agent="worker")
for i, n in enumerate([1000, 2000, 2900]):
    chat("cb_below", f"c{i}", n, 50 - i)                                 # silent: 2.9x
for i, n in enumerate([100, 300, 1900]):
    chat("cb_small", f"c{i}", n, 50 - i)                                 # silent: last under 2000
for i, n in enumerate([1000, 5000]):
    chat("cb_two_calls", f"c{i}", n, 50 - i)                             # silent: only 2 calls
for i, n in enumerate([5, 1000, 4000]):
    chat("cb_tiny_first", f"c{i}", n, 50 - i)                            # silent: first under 10
for i, n in enumerate([4000, 2000, 1000]):
    chat("cb_shrinks", f"c{i}", n, 50 - i)                               # silent: shrinking
for i, n in enumerate([1000, 2000, 3500]):
    chat("cb_embeddings", f"c{i}", n, 50 - i, op="embeddings")           # silent: not inference
for i, n in enumerate([1000, 2000, 3500]):
    chat("cb_op_wins", f"c{i}", n, 50 - i, op="execute_tool", name="chat wrapper")  # silent
for i, n in enumerate([1000, 2000, 3500]):
    chat("cb_old", f"c{i}", n, OLD + 10 - i)                             # silent: outside lookback
chat("cb_split_agents", "a0", 1000, 50, agent="x")                       # silent: per agent only 1-2 calls
chat("cb_split_agents", "a1", 2000, 49, agent="y")
chat("cb_split_agents", "a2", 3500, 48, agent="x")
# Review of PR #25: agent id from the ancestor; one call counted once.
pl, wk = agent("cb_inherit", "pl", "planner"), agent("cb_inherit", "wk", "worker", parent="pl_turn")
for i, n in enumerate([1000, 2000, 3500]):
    chat("cb_inherit", f"p{i}", n, 50 - i, parent=pl)                    # fires for planner, id inherited
for i, n in enumerate([3000, 300, 400]):
    chat("cb_inherit", f"w{i}", n, 49.5 - i, parent=wk)                  # worker: shrinks; must not mix
for i, n in enumerate([1000, 3500]):
    chat("cb_nested_dup", f"c{i}", n, 50 - i)                            # silent: 2 calls, each also written
    chat("cb_nested_dup", f"c{i}sdk", n, 49.9 - i, parent=f"c{i}")       #   by the SDK inside OpenLIT's span
chat("cb_dup_rows", "c0", 1000, 50); chat("cb_dup_rows", "c0", 1000, 50)  # silent: 2 calls, one stored twice
chat("cb_dup_rows", "c1", 3500, 49)

# ======================================================================= cascading_tool_failure
for i, (n, e) in enumerate([("search", None), ("db", "Timeout"), ("crm", "ConnectionError"), ("db", "Timeout")]):
    tool("ct_fire", f"t{i}", n, 50 - i, e)                               # fires: ok then 3 failures, 2 tools
for i, (n, e) in enumerate([("db", "500"), ("crm", "500"), ("mail", "500")]):
    tool("ct_all_fail", f"t{i}", n, 50 - i, e)                           # fires: every call failed, 3 tools
for i, (n, e) in enumerate([("db", "X"), ("crm", "X"), ("db", "X"), ("crm", "X"), ("db", "X")]):
    tool("ct_five", f"t{i}", n, 50 - i, e)                               # fires: 5
for i, (n, e) in enumerate([("db", "X"), ("crm", "X"), ("kb", "X")]):
    tool("ct_by_name", f"t{i}", n, 50 - i, e, op=None)                   # fires: SpanName fallback
for i, (n, e) in enumerate([("db", "X"), ("db", "X"), ("db", "X")]):
    tool("ct_one_tool", f"t{i}", n, 50 - i, e)                           # silent: one tool (retry_storm's)
for i, (n, e) in enumerate([("db", "X"), ("crm", "X"), ("kb", "X"), ("kb", None)]):
    tool("ct_recovered", f"t{i}", n, 50 - i, e)                          # silent: ends in a success
for i, (n, e) in enumerate([("db", "X"), ("crm", "X"), ("kb", None), ("db", "X"), ("crm", "X")]):
    tool("ct_broken_streak", f"t{i}", n, 50 - i, e)                      # silent: trailing streak is 2
for i, (n, e) in enumerate([("db", "X"), ("crm", "X")]):
    tool("ct_two", f"t{i}", n, 50 - i, e)                                # silent: only 2 failures
for i, (n, e) in enumerate([("db", "X"), ("crm", "X"), ("kb", "X")]):
    tool("ct_op_wins", f"t{i}", n, 50 - i, e, op="chat", sname="execute_tool wrapper")  # silent
for i, (n, e) in enumerate([("db", "X"), ("crm", "X"), ("kb", "X")]):
    tool("ct_old", f"t{i}", n, OLD + 10 - i, e)                          # silent: outside lookback
tool("ct_tie", "a", "db", 30, "X"); tool("ct_tie", "b", "crm", 30, "X")  # fires: same start, ordered by span id
tool("ct_tie", "c", "kb", 30, "X")
# Review of PR #25: per agent; one call counted once.
orch = agent("ct_subagents", "orch", "orchestrator")                     # silent: 3 sub-agents, 1 failure each
for i, n in enumerate(["db", "crm", "kb"]):
    sub = agent("ct_subagents", f"sub{i}", f"worker{i}", parent=orch, ago=80 - i * 10)
    tool("ct_subagents", f"t{i}", n, 75 - i * 10, "X", parent=sub)
orch = agent("ct_sub_streak", "orch", "orchestrator")                    # fires for worker only: its streak
sub = agent("ct_sub_streak", "sub", "worker", parent=orch, ago=80)       #   ends in 3 failures; the
for i, n in enumerate(["db", "crm", "db"]):                              #   orchestrator's later success
    tool("ct_sub_streak", f"w{i}", n, 70 - i, "X", parent=sub)           #   is not the worker's
tool("ct_sub_streak", "o1", "notify", 40, parent=orch)
deep = agent("ct_deep", "ag", "support")                                 # fires: id found 4 levels up
span("ct_deep", "wf", "invoke_workflow", parent=deep, attrs={"gen_ai.operation.name": "invoke_workflow"}, ago=85)
span("ct_deep", "step", "chain step", parent="wf", ago=84)
for i, n in enumerate(["db", "crm", "kb"]):
    tool("ct_deep", f"t{i}", n, 50 - i, "X", parent="step")
for i, n in enumerate(["db", "crm"]):
    tool("ct_nested_dup", f"t{i}", n, 50 - i, "X")                       # silent: 2 failures, each also
    tool("ct_nested_dup", f"t{i}in", n, 49.9 - i, "X", parent=f"t{i}")   #   written inside by a 2nd instrumentation
tool("ct_dup_rows", "t0", "db", 50, "X"); tool("ct_dup_rows", "t0", "db", 50, "X")  # silent: 2 failures,
tool("ct_dup_rows", "t1", "crm", 49, "X")                                #   one stored twice

# ======================================================================= early_tool_failure
root("ef_first"); tool("ef_first", "t1", "auth", 50, "Unauthorized"); tool("ef_first", "t2", "db", 40)  # fires
root("ef_second"); tool("ef_second", "t1", "db", 50); tool("ef_second", "t2", "crm", 40, "KeyError")   # fires
root("ef_recovered"); tool("ef_recovered", "t1", "auth", 50, "Timeout")                               # fires: recovery
tool("ef_recovered", "t2", "auth", 45); tool("ef_recovered", "t3", "db", 40)
root("ef_by_name"); tool("ef_by_name", "t1", "auth", 50, "X", op=None)                                # fires
root("ef_third"); tool("ef_third", "t1", "a", 50); tool("ef_third", "t2", "b", 45)                    # silent: 3rd failed
tool("ef_third", "t3", "c", 40, "X")
root("ef_clean"); tool("ef_clean", "t1", "a", 50); tool("ef_clean", "t2", "b", 45)                    # silent
tool("ef_no_root", "t1", "auth", 50, "X", parent="missing")                                           # silent: run not finished
root("ef_old", ago=OLD + 50); tool("ef_old", "t1", "auth", OLD + 40, "X")                             # silent: outside lookback
root("ef_old_root", ago=OLD + 50); tool("ef_old_root", "t1", "a", 50); tool("ef_old_root", "t2", "b", 40, "X")  # silent: run started before lookback
root("ef_op_wins"); tool("ef_op_wins", "t1", "auth", 50, "X", op="chat", sname="execute_tool wrapper")  # silent
root("ef_tie"); tool("ef_tie", "b", "x", 50, "X"); tool("ef_tie", "a", "y", 50); tool("ef_tie", "c", "z", 50)  # fires: a, b first
root("ef_nested_dup"); tool("ef_nested_dup", "t1", "auth", 50)                                        # fires: t2 is the
tool("ef_nested_dup", "t1in", "auth", 49.9, parent="t1"); tool("ef_nested_dup", "t2", "db", 40, "X")  #   2nd call
root("ef_dup_rows"); tool("ef_dup_rows", "t1", "auth", 50); tool("ef_dup_rows", "t1", "auth", 50)     # fires: t2 is the
tool("ef_dup_rows", "t2", "db", 40, "X")                                                              #   2nd call
span("ef_agent", "root", "invoke_workflow", attrs={"gen_ai.operation.name": "invoke_workflow"}, ago=100)  # fires;
sub = agent("ef_agent", "ag", "support", parent="root")                                               #   agent id inherited
tool("ef_agent", "t1", "auth", 50, "X", parent=sub)

# ======================================================================= repeated_credential_reads
C = {"trustabl.constraint.data_class": '["credentials"]'}
CP = {"trustabl.constraint.data_class": '["credentials","pii"]', "trustabl.constraint.decision": "deny"}
for i in range(3):
    tool("cr_fire", f"t{i}", ["read_env", "read_ssh", "read_aws"][i], 50 - i, extra=C)  # fires: 3
for i in range(4):
    tool("cr_mixed", f"t{i}", "read_file", 50 - i, extra=CP if i % 2 else C)            # fires: 4, deny counts
for i in range(3):
    tool("cr_bare", f"t{i}", "read", 50 - i, extra={"trustabl.constraint.data_class": "credentials"})  # fires
for i in range(3):
    tool("cr_comma", f"t{i}", "read", 50 - i, extra={"trustabl.constraint.data_class": "pii, credentials"})  # fires
for i in range(3):
    tool("cr_by_name", f"t{i}", "read", 50 - i, op=None, extra=C)                       # fires
for i in range(2):
    tool("cr_two", f"t{i}", "read", 50 - i, extra=C)                                    # silent: 2
for i in range(3):
    tool("cr_pii", f"t{i}", "read", 50 - i, extra={"trustabl.constraint.data_class": '["pii"]'})  # silent
for i in range(3):
    tool("cr_unclassified", f"t{i}", "read", 50 - i)                                    # silent: no label
for i in range(3):
    tool("cr_lookalike", f"t{i}", "read", 50 - i, extra={"trustabl.constraint.data_class": '["credentials_meta"]'})  # silent
for i in range(3):
    tool("cr_op_wins", f"t{i}", "read", 50 - i, op="chat", sname="execute_tool r", extra=C)  # silent
for i in range(3):
    tool("cr_old", f"t{i}", "read", OLD + 10 - i, extra=C)                              # silent
tool("cr_split_a", "t1", "read", 50, extra=C); tool("cr_split_a", "t2", "read", 49, extra=C)  # silent: two traces
tool("cr_split_b", "t1", "read", 50, extra=C)
for i in range(2):
    tool("cr_nested_dup", f"t{i}", "read", 50 - i, extra=C)                            # silent: 2 reads, each
    tool("cr_nested_dup", f"t{i}in", "read", 49.9 - i, parent=f"t{i}", extra=C)        #   written twice, nested
tool("cr_dup_rows", "t0", "read", 50, extra=C); tool("cr_dup_rows", "t0", "read", 50, extra=C)  # silent: 2
tool("cr_dup_rows", "t1", "read", 49, extra=C)
sub = agent("cr_agent", "ag", "support")                                                # fires; agent id inherited
for i in range(3):
    tool("cr_agent", f"t{i}", "read", 50 - i, parent=sub, extra=C)


# ======================================================================= skill_digest_unverified
def skill(t, sid, verified, ago=30, name="acs.skill.load"):
    a = {"acs.skill.id": "pdf-tools", "acs.skill.digest.algorithm": "sha-256", "acs.skill.digest.value": "ab12",
         "acs.skill.load_trigger": "model", "acs.skill.load_path": '["root","pdf-tools"]', "acs.session.id": "s-1"}
    if verified is not None:
        a["acs.skill.digest_verified"] = verified
    span(t, sid, name, attrs=a, ago=ago)


skill("sd_false", "s1", "false")                  # fires
skill("sd_upper", "s1", "False")                  # fires: case
skill("sd_spaces", "s1", " FALSE ")               # fires: trimmed
skill("sd_true", "s1", "true")                    # silent
skill("sd_absent", "s1", None)                    # silent: optional attribute
skill("sd_zero", "s1", "0")                       # silent: only false is false
skill("sd_register", "s1", "false", name="acs.skill.register")  # silent: not a load
skill("sd_old", "s1", "false", ago=OLD)           # silent


def key_trace(r):
    return r["trace_id"]


def key_trace_agent(r):
    return f"{r['trace_id']}/{r['agent_id']}"


def key_span(r):
    return f"{r['trace_id']}/{r['span_id']}"


CB_FIRE = {"cb_fire/", "cb_four/", "cb_exact/", "cb_skip_missing/", "cb_by_name/", "cb_agents/planner",
           "cb_inherit/planner"}
CT_FIRE = {"ct_fire/", "ct_all_fail/", "ct_five/", "ct_by_name/", "ct_tie/", "ct_sub_streak/worker",
           "ct_deep/support"}
EF_FIRE = {"ef_first", "ef_second", "ef_recovered", "ef_by_name", "ef_tie", "ef_nested_dup", "ef_dup_rows",
           "ef_agent"}
CR_FIRE = {"cr_fire", "cr_mixed", "cr_bare", "cr_comma", "cr_by_name", "cr_agent"}
SD_FIRE = {"sd_false/s1", "sd_upper/s1", "sd_spaces/s1"}
CASES = {
    "context_bloat": (key_trace_agent, "cb_", CB_FIRE, {
        "cb_fire/": {"calls_with_tokens": 3, "first_tokens": 1000, "last_tokens": 3500, "growth": 3.5,
                     "token_sequence": [1000, 2000, 3500], "models": ["gpt-5"], "severity": "medium"},
        "cb_skip_missing/": {"calls_with_tokens": 3, "token_sequence": [1000, 1800, 3200]},
        "cb_exact/": {"growth": 3.0},
        "cb_agents/planner": {"first_tokens": 1000, "last_tokens": 4000},
        "cb_inherit/planner": {"calls_with_tokens": 3, "token_sequence": [1000, 2000, 3500]},
    }),
    "cascading_tool_failure": (key_trace_agent, "ct_", CT_FIRE, {
        "ct_fire/": {"consecutive_failures": 3, "tool_calls": 4, "tools": ["crm", "db"],
                     "error_types": ["ConnectionError", "Timeout"], "severity": "high"},
        "ct_all_fail/": {"consecutive_failures": 3, "tools": ["crm", "db", "mail"]},
        "ct_five/": {"consecutive_failures": 5},
        "ct_sub_streak/worker": {"consecutive_failures": 3, "tool_calls": 3},
    }),
    "early_tool_failure": (key_trace, "ef_", EF_FIRE, {
        "ef_first": {"first_failed_position": 1, "first_tools": ["auth", "db"], "error_types": ["Unauthorized"]},
        "ef_second": {"first_failed_position": 2, "error_types": ["KeyError"]},
        "ef_recovered": {"tool_calls": 3},
        "ef_tie": {"first_tools": ["y", "x"], "first_failed_position": 2},
        "ef_nested_dup": {"first_failed_position": 2, "tool_calls": 2},
        "ef_dup_rows": {"first_failed_position": 2, "tool_calls": 2},
        "ef_agent": {"agent_ids": ["support"]},
    }),
    "repeated_credential_reads": (key_trace, "cr_", CR_FIRE, {
        "cr_fire": {"credential_reads": 3, "tools": ["read_aws", "read_env", "read_ssh"]},
        "cr_mixed": {"credential_reads": 4, "decisions": ["deny"]},
        "cr_agent": {"credential_reads": 3, "agent_ids": ["support"]},
    }),
    "skill_digest_unverified": (key_span, "sd_", SD_FIRE, {
        "sd_false/s1": {"skill_id": "pdf-tools", "digest_value": "ab12", "session_id": "s-1",
                        "load_path": '["root","pdf-tools"]', "severity": "high"},
    }),
}
VARIANTS = [
    ("growth_factor 4", "context_bloat", "3.0 AS growth_factor", "4.0 AS growth_factor",
     {"cb_four/", "cb_agents/planner"}),
    ("min_last_tokens 1000", "context_bloat", "2000 AS min_last_tokens", "1000 AS min_last_tokens",
     CB_FIRE | {"cb_small/"}),
    ("min_calls 2", "context_bloat", "3 AS min_calls", "2 AS min_calls",
     CB_FIRE | {"cb_two_calls/", "cb_split_agents/x", "cb_nested_dup/", "cb_dup_rows/"}),
    ("min_distinct_tools 1", "cascading_tool_failure", "2 AS min_distinct_tools", "1 AS min_distinct_tools",
     CT_FIRE | {"ct_one_tool/"}),
    ("min_failures 2", "cascading_tool_failure", "3 AS min_failures", "2 AS min_failures",
     CT_FIRE | {"ct_broken_streak/", "ct_two/", "ct_nested_dup/", "ct_dup_rows/"}),
    ("max_tool_calls 3", "early_tool_failure", "2 AS max_tool_calls", "3 AS max_tool_calls",
     EF_FIRE | {"ef_third"}),
    ("min_reads 2", "repeated_credential_reads", "3 AS min_reads", "2 AS min_reads",
     CR_FIRE | {"cr_two", "cr_split_a", "cr_nested_dup", "cr_dup_rows"}),
    ("data_classes with pii", "repeated_credential_reads", "['credentials'] AS data_classes",
     "['credentials', 'pii'] AS data_classes", CR_FIRE | {"cr_pii"}),
    ("lookback 7300 s", "skill_digest_unverified", "600 AS lookback_s", "7300 AS lookback_s", SD_FIRE | {"sd_old/s1"}),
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
            if keyf is not key_span and any(len(v) != 1 for v in by_key.values()):
                problems.append("a group gave more than one row")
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
