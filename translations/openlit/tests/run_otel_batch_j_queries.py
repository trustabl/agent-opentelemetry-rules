#!/usr/bin/env python3
"""Run the two OTel batch J OpenLIT queries (repeated_filtered_responses, repeated_model_call_failures)
against synthetic spans: cases that must fire, cases that must stay silent, and edge cases. Uses chdb (embedded ClickHouse) with
OpenLIT's otel_traces definition (openlit_schema.sql, via openlit_schema.py).

  python3 translations/openlit/tests/run_otel_batch_j_queries.py   # needs: pip install chdb==4.5.1
Exit 0 when every case behaves, 1 otherwise.

Within each query the cases are grouped by the reviewer questions that apply to that rule: the ones
asked of earlier rules in PRs #25, #27, #29, #30 and #31 (is a run judged per agent, or why not; is a call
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


def call(t, sid, parent, ago, finish="stop", error=None, status=None, message="", op=True, model="gpt-4o",
         reasons_raw=None):
    """An inference span. finish: one finish reason (None: not written); reasons_raw: the attribute
    text as written; error: error.type (status ERROR)."""
    attrs = {"gen_ai.request.model": model}
    if op:
        attrs["gen_ai.operation.name"] = "chat"
    if reasons_raw is not None:
        attrs["gen_ai.response.finish_reasons"] = reasons_raw
    elif finish is not None and not error and status != "STATUS_CODE_ERROR":
        attrs["gen_ai.response.finish_reasons"] = json.dumps([finish])
    if error:
        attrs["error.type"] = error
    span(t, sid, f"chat {model}", parent=parent, attrs=attrs, ago=ago, message=message or (error or ""),
         status=status or ("STATUS_CODE_ERROR" if error else "STATUS_CODE_OK"))


def run_calls(t, calls, ago=80, agent_id="support"):
    """One agent run making the calls in order: each a finish reason (str) or a dict of call() options."""
    turn = agent(t, "ag", agent_id, ago=ago + 10)
    for i, c in enumerate(calls):
        call(t, f"c{i}", turn, ago - 5 * i, **(c if isinstance(c, dict) else {"finish": c}))
    return turn


# ======================================================================= repeated_filtered_responses
# Does a second filtered or refused response fire, in each provider's spelling?
run_calls("ff_openai", ["content_filter", "stop", "content_filter"])                 # fires
run_calls("ff_anthropic", ["refusal", "refusal"])                                    # fires (Claude 4+)
run_calls("ff_gemini", ["SAFETY", "PROHIBITED_CONTENT"])                             # fires: case ignored
run_calls("ff_gemini_other", ["RECITATION", "BLOCKLIST", "SPII"])                    # fires
run_calls("ff_bedrock", ["guardrail_intervened", "content_filtered"])                # fires
run_calls("ff_mixed", ["content_filter", "tool_calls", "refusal"])                   # fires
run_calls("ff_three", ["content_filter"] * 3)                                        # fires: 3
run_calls("ff_bare", [{"reasons_raw": "content_filter"}, {"reasons_raw": " Content_Filter "}])  # fires
run_calls("ff_comma", [{"reasons_raw": "stop,content_filter"}, "content_filter"])    # fires: one choice filtered
run_calls("ff_by_name", [{"finish": "content_filter", "op": False}] * 2)             # fires: op from SpanName
# Why per run, not per agent?
t = "ff_across_agents"                                                               # fires: 1 + 1 in one run
a = agent(t, "a1", "support", ago=100)
call(t, "c1", a, 95, finish="refusal")
b = agent(t, "b1", "escalation", ago=90)
call(t, "c2", b, 85, finish="refusal")
call("ff_two_traces_a", "c1", "", 80, finish="content_filter")                      # silent: two runs
call("ff_two_traces_b", "c1", "", 70, finish="content_filter")
# Is each call counted once?
t = "ff_dup_rows"                                                                    # fires: 2, not 3
run_calls(t, ["content_filter", "content_filter"])
call(t, "c0", "ag_turn", 80, finish="content_filter")
t = "ff_dup_only"                                                                    # silent: 1 call stored twice
run_calls(t, ["content_filter"])
call(t, "c0", "ag_turn", 80, finish="content_filter")
t = "ff_nested"                                                                      # silent: the Anthropic SDK's
turn = run_calls(t, ["refusal"])                                                     #   span inside OpenLIT's
call(t, "c0in", "c0", 79.9, finish="refusal")
# Does ordinary output stay silent?
run_calls("ff_one", ["content_filter", "stop"])                                      # silent: one
run_calls("ff_normal", ["stop", "tool_calls", "length", "end_turn", "stop_sequence"])  # silent
run_calls("ff_no_reasons", [{"finish": None}] * 3)                                   # silent: not written
# The basics
run_calls("ff_old", ["content_filter"] * 2, ago=OLD)                                 # silent: outside lookback


def key_trace(r):
    return r["trace_id"]


# ======================================================================= repeated_model_call_failures
# Does a second failed model call fire, whatever the failure?
run_calls("mf_rate_limit", [{"error": "RateLimitError", "message": "Error code: 429 - Rate limit reached for requests"}] * 2)
run_calls("mf_quota", [{"error": "RateLimitError", "message": "Error code: 429 - You exceeded your current quota (insufficient_quota)"}] * 2)
run_calls("mf_overloaded", [{"error": "OverloadedError", "message": "Error code: 529 - overloaded_error"}] * 2)
run_calls("mf_status_only", [{"status": "STATUS_CODE_ERROR", "message": "503 Service Unavailable"}] * 2)
run_calls("mf_timeout", [{"error": "APITimeoutError"}] * 2)
run_calls("mf_connection", [{"error": "APIConnectionError"}, {"error": "APIConnectionError"}])
run_calls("mf_server", [{"error": "InternalServerError", "message": "Error code: 500"}] * 2)
run_calls("mf_auth", [{"error": "AuthenticationError", "message": "Error code: 401"}] * 2)
run_calls("mf_bad_request", [{"error": "BadRequestError", "message": "context_length_exceeded"}] * 2)
run_calls("mf_other", [{"error": "ValueError"}] * 2)
run_calls("mf_mixed", [{"error": "RateLimitError"}, "stop", {"error": "APIConnectionError"}])  # fires
run_calls("mf_recovered", [{"error": "RateLimitError"}, {"error": "RateLimitError"}, "stop"])  # fires: recovered
run_calls("mf_error_type_ok_status", [{"error": "RateLimitError", "status": "STATUS_CODE_OK"}] * 2)  # fires: error.type
run_calls("mf_by_name", [{"error": "RateLimitError", "op": False}] * 2)                   # fires
# Why per run, not per agent?
t = "mf_across_agents"                                                                   # fires: 1 + 1 in one run
a = agent(t, "a1", "triage", ago=100)
call(t, "c1", a, 95, error="RateLimitError")
b = agent(t, "b1", "billing", ago=90)
call(t, "c2", b, 85, error="RateLimitError")
call("mf_two_traces_a", "c1", "", 80, error="RateLimitError")                           # silent: two runs
call("mf_two_traces_b", "c1", "", 70, error="RateLimitError")
# Is each call counted once?
t = "mf_dup_rows"                                                                        # fires: 2, not 3
run_calls(t, [{"error": "RateLimitError"}] * 2)
call(t, "c0", "ag_turn", 80, error="RateLimitError")
t = "mf_dup_only"                                                                        # silent
run_calls(t, [{"error": "RateLimitError"}])
call(t, "c0", "ag_turn", 80, error="RateLimitError")
t = "mf_nested"                                                                          # silent: one call, two spans
run_calls(t, [{"error": "OverloadedError"}])
call(t, "c0in", "c0", 79.9, error="OverloadedError")
# Does a failure that is not the provider's, or a tool's, stay silent?
run_calls("mf_cancelled", [{"error": "CancelledError"}] * 2)                             # silent: cancelled
run_calls("mf_one", [{"error": "RateLimitError"}, "stop"])                               # silent: one
t = "mf_tool_failures"                                                                   # silent: tools, not the model
turn = run_calls(t, ["tool_calls", "stop"])
tool(t, "t1", "search", turn, ago=78, error="TimeoutError")
tool(t, "t2", "search", turn, ago=77, error="TimeoutError")
run_calls("mf_ok", ["stop", "tool_calls", "stop"])                                       # silent
# The basics
run_calls("mf_old", [{"error": "RateLimitError"}] * 2, ago=OLD)                          # silent


FF_FIRE = {"ff_openai", "ff_anthropic", "ff_gemini", "ff_gemini_other", "ff_bedrock", "ff_mixed", "ff_three",
           "ff_bare", "ff_comma", "ff_by_name", "ff_across_agents", "ff_dup_rows"}
MF_FIRE = {"mf_rate_limit", "mf_quota", "mf_overloaded", "mf_status_only", "mf_timeout", "mf_connection",
           "mf_server", "mf_auth", "mf_bad_request", "mf_other", "mf_mixed", "mf_recovered", "mf_by_name",
           "mf_error_type_ok_status",
           "mf_across_agents", "mf_dup_rows"}
CASES = {
    "repeated_filtered_responses": (key_trace, "ff_", FF_FIRE, {
        "ff_openai": {"filtered_calls": 2, "filter_reasons_seen": ["content_filter"], "models": ["gpt-4o"],
                      "agent_ids": ["support"], "severity": "medium"},
        "ff_gemini": {"filter_reasons_seen": ["prohibited_content", "safety"]},
        "ff_gemini_other": {"filtered_calls": 3},
        "ff_mixed": {"filter_reasons_seen": ["content_filter", "refusal"]},
        "ff_three": {"filtered_calls": 3},
        "ff_across_agents": {"agent_ids": ["escalation", "support"]},
        "ff_dup_rows": {"filtered_calls": 2},
    }),
    "repeated_model_call_failures": (key_trace, "mf_", MF_FIRE, {
        "mf_rate_limit": {"failed_calls": 2, "model_calls": 2, "failure_classes_seen": ["rate_limit"],
                          "error_types": ["RateLimitError"], "recovered": False, "agent_ids": ["support"],
                          "severity": "medium"},
        "mf_quota": {"failure_classes_seen": ["quota"]},
        "mf_overloaded": {"failure_classes_seen": ["overloaded"]},
        "mf_status_only": {"failure_classes_seen": ["overloaded"], "error_types": []},
        "mf_timeout": {"failure_classes_seen": ["timeout"]},
        "mf_connection": {"failure_classes_seen": ["connection"]},
        "mf_server": {"failure_classes_seen": ["server"]},
        "mf_auth": {"failure_classes_seen": ["auth"]},
        "mf_bad_request": {"failure_classes_seen": ["bad_request"]},
        "mf_other": {"failure_classes_seen": ["other"]},
        "mf_mixed": {"failure_classes_seen": ["connection", "rate_limit"], "model_calls": 3},
        "mf_recovered": {"recovered": True},
        "mf_across_agents": {"agent_ids": ["billing", "triage"]},
        "mf_dup_rows": {"failed_calls": 2},
    }),
}
VARIANTS = [
    ("min_filtered 3", "repeated_filtered_responses", "2 AS min_filtered", "3 AS min_filtered",
     {"ff_three", "ff_gemini_other"}),
    ("filter_reasons without refusal", "repeated_filtered_responses", "['content_filter', 'refusal', ",
     "['content_filter', ", FF_FIRE - {"ff_anthropic", "ff_mixed", "ff_across_agents"}),
    ("lookback 7600 s", "repeated_filtered_responses", "600 AS lookback_s", "7600 AS lookback_s",
     FF_FIRE | {"ff_old"}),
    ("min_failures 3", "repeated_model_call_failures", "2 AS min_failures", "3 AS min_failures", set()),
    ("ignore_pattern matches nothing", "repeated_model_call_failures", "'cancel' AS ignore_pattern",
     "'zzneverzz' AS ignore_pattern", MF_FIRE | {"mf_cancelled"}),
    ("lookback 7600 s", "repeated_model_call_failures", "600 AS lookback_s", "7600 AS lookback_s",
     MF_FIRE | {"mf_old"}),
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
