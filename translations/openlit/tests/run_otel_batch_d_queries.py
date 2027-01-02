#!/usr/bin/env python3
"""Run the two OTel batch D OpenLIT queries (truncation_loop, empty_model_response) against
synthetic spans: cases that must fire, cases that must stay silent, and edge cases. Uses chdb
(embedded ClickHouse) with OpenLIT's otel_traces definition (openlit_schema.sql, via
openlit_schema.py).

  python3 translations/openlit/tests/run_otel_batch_d_queries.py   # needs: pip install chdb==4.5.1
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


def call(t, sid, reasons=None, ago=30, op="chat", name=None, raw=None, out=None, extra=None, parent=""):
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
    span(t, sid, name or f"{op or 'chat'} model", parent=parent, attrs=a, ago=ago)


# ======================================================================= truncation_loop
EV = {"gen_ai.request.model": "gpt-5", "gen_ai.request.max_tokens": "512", "gen_ai.agent.id": "agent-1"}
call("tr_two_length", "c1", ["length"], 40, extra=EV)                          # fires: 2
call("tr_two_length", "c2", ["length"], 30, extra=EV)
for i in (1, 2):
    call("tr_anthropic", f"c{i}", ["max_tokens"], 40 - i)                       # fires: Anthropic spelling
    call("tr_gemini_upper", f"c{i}", ["MAX_TOKENS"], 40 - i, op="generate_content")  # fires: upper case
    call("tr_bare", f"c{i}", raw="length", ago=40 - i)                          # fires: bare value
    call("tr_comma", f"c{i}", raw="stop, length", ago=40 - i)                   # fires: comma list
    call("tr_by_name", f"c{i}", ["length"], 40 - i, op=None, name="chat claude-x")  # fires: SpanName
    call("tr_spaces", f"c{i}", [" length "], 40 - i)                            # fires: trimmed
call("tr_mixed", "c1", ["length"], 40, extra={"gen_ai.request.model": "gpt-5"})  # fires: two providers
call("tr_mixed", "c2", ["max_tokens"], 30, extra={"gen_ai.request.model": "claude-x"})
call("tr_three", "c1", ["length"], 50); call("tr_three", "c2", ["length"], 40)   # fires: 3
call("tr_three", "c3", ["length"], 30)
call("tr_ops", "c1", ["length"], 40, op="text_completion")                      # fires: two operations
call("tr_ops", "c2", ["length"], 30, op="generate_content")
call("tr_between_ok", "c1", ["length"], 50); call("tr_between_ok", "c2", ["stop"], 40)  # fires: 2 of 3
call("tr_between_ok", "c3", ["length"], 30)
call("tr_other_spellings", "c1", ["model_length"], 40)                          # fires: Mistral + Responses API
call("tr_other_spellings", "c2", ["max_output_tokens"], 30)

call("tr_one", "c1", ["length"], 30)                                            # silent: one truncation
call("tr_one_span_two_choices", "c1", ["length", "length"], 30)                 # silent: one span counts once
for i in (1, 2):
    call("tr_content_filter", f"c{i}", ["content_filter"], 40 - i)              # silent: not an output limit
    call("tr_interrupted", f"c{i}", ["interrupted"], 40 - i)                    # silent
    call("tr_error", f"c{i}", ["error"], 40 - i)                                # silent
    call("tr_stop", f"c{i}", ["stop"], 40 - i)                                  # silent
    call("tr_no_reasons", f"c{i}", None, 40 - i)                                # silent: nothing written
    call("tr_empty_array", f"c{i}", [], 40 - i)                                 # silent: []
    call("tr_embeddings", f"c{i}", ["length"], 40 - i, op="embeddings")         # silent: not inference
    call("tr_tool_span", f"c{i}", ["length"], 40 - i, op="execute_tool")        # silent: not inference
    call("tr_old", f"c{i}", ["length"], OLD + i)                                # silent: outside lookback
    call("tr_op_wins", f"c{i}", ["length"], 40 - i, op="execute_tool", name="chat wrapper")  # silent: the operation, not the name, decides
call("tr_split_a", "c1", ["length"], 30); call("tr_split_b", "c1", ["length"], 30)  # silent: two traces
call("tr_one_old", "c1", ["length"], OLD); call("tr_one_old", "c2", ["length"], 30)  # silent: one is too old
# One call counted once (review of PR #25).
call("tr_nested_dup", "c1", ["length"], 40)                                     # silent: one call, written by two
call("tr_nested_dup", "c1sdk", ["length"], 39.9, parent="c1")                   #   instrumentations (inner skipped)
call("tr_dup_rows", "c1", ["length"], 40); call("tr_dup_rows", "c1", ["length"], 40)  # silent: one span stored twice
span("tr_agent_inherit", "ag", "invoke_agent support", attrs={"gen_ai.operation.name": "invoke_agent",
     "gen_ai.agent.id": "support"}, ago=60)                                     # fires: agent id from the ancestor
span("tr_agent_inherit", "turn", "invoke_agent", parent="ag", attrs={"gen_ai.operation.name": "invoke_agent"}, ago=55)
call("tr_agent_inherit", "c1", ["length"], 40, parent="turn"); call("tr_agent_inherit", "c2", ["length"], 30, parent="turn")

# ======================================================================= empty_model_response
call("em_stop", "c1", ["stop"], out=0, extra={"gen_ai.request.model": "gpt-5", "gen_ai.usage.input_tokens": "900"})
call("em_end_turn", "c1", ["end_turn"], out=0)                                  # fires: Anthropic
call("em_stop_sequence", "c1", ["stop_sequence"], out=0)                        # fires: Anthropic
call("em_gemini_upper", "c1", ["STOP"], out=0, op="generate_content")           # fires: Gemini, upper case
call("em_cohere", "c1", ["COMPLETE"], out=0)                                    # fires: Cohere
call("em_float_zero", "c1", ["stop"], out="0.0")                                # fires: 0.0 is 0
call("em_bare", "c1", raw="stop", out=0)                                        # fires: bare value
call("em_by_name", "c1", ["stop"], out=0, op=None, name="chat gpt-5")           # fires: SpanName
call("em_completion", "c1", ["stop"], out=0, op="text_completion")              # fires
call("em_choices", "c1", ["stop", "length"], out=0)                             # fires: every choice empty
call("em_two", "c1", ["stop"], 40, out=0); call("em_two", "c2", ["stop"], 30, out=0)  # fires: two rows
call("em_mixed_run", "c1", ["stop"], 40, out=25); call("em_mixed_run", "c2", ["stop"], 30, out=0)  # fires: c2 only

call("em_has_output", "c1", ["stop"], out=12)                                   # silent
call("em_no_usage", "c1", ["stop"])                                             # silent: streamed, no usage
call("em_blank_usage", "c1", ["stop"], out="")                                  # silent: empty text is not 0
call("em_non_numeric", "c1", ["stop"], out="n/a")                               # silent
call("em_tool_calls", "c1", ["tool_calls"], out=0)                              # silent: not a normal stop
call("em_tool_use", "c1", ["tool_use"], out=0)                                  # silent
call("em_length", "c1", ["length"], out=0)                                      # silent
call("em_content_filter", "c1", ["content_filter"], out=0)                      # silent
call("em_no_reasons", "c1", None, out=0)                                        # silent: unread is not a stop
call("em_empty_array", "c1", [], out=0)                                         # silent
call("em_gemini_function_call", "c1", ["STOP"], out=7)                          # silent: a tool call is output
call("em_embeddings", "c1", ["stop"], out=0, op="embeddings")                   # silent: not inference
call("em_tool_span", "c1", ["stop"], out=0, op="execute_tool")                  # silent
call("em_old", "c1", ["stop"], OLD, out=0)                                      # silent: outside lookback
call("em_op_wins", "c1", ["stop"], out=0, op="embeddings", name="chat wrapper")  # silent: the operation, not the name, decides


# query -> (key function, prefix, must fire, {key: {column: value}} extra checks)
def key_trace(r):
    return r["trace_id"]


def key_span(r):
    return f"{r['trace_id']}/{r['span_id']}"


TR_FIRE = {"tr_two_length", "tr_anthropic", "tr_gemini_upper", "tr_bare", "tr_comma", "tr_by_name",
           "tr_spaces", "tr_mixed", "tr_three", "tr_ops", "tr_between_ok", "tr_other_spellings",
           "tr_agent_inherit"}
EM_FIRE = {"em_stop/c1", "em_end_turn/c1", "em_stop_sequence/c1", "em_gemini_upper/c1", "em_cohere/c1",
           "em_float_zero/c1", "em_bare/c1", "em_by_name/c1", "em_completion/c1", "em_choices/c1",
           "em_two/c1", "em_two/c2", "em_mixed_run/c2"}
CASES = {
    "truncation_loop": (key_trace, "tr_", TR_FIRE, {
        "tr_two_length": {"truncations": 2, "models": ["gpt-5"], "max_tokens_requested": ["512"],
                          "agent_ids": ["agent-1"], "truncation_reasons_seen": ["length"]},
        "tr_three": {"truncations": 3},
        "tr_agent_inherit": {"truncations": 2, "agent_ids": ["support"]},
        "tr_between_ok": {"truncations": 2},
        "tr_gemini_upper": {"truncation_reasons_seen": ["max_tokens"]},
        "tr_mixed": {"truncation_reasons_seen": ["length", "max_tokens"], "models": ["claude-x", "gpt-5"]},
        "tr_other_spellings": {"truncation_reasons_seen": ["max_output_tokens", "model_length"]},
        "tr_comma": {"truncation_reasons_seen": ["length"]},
    }),
    "empty_model_response": (key_span, "em_", EM_FIRE, {
        "em_stop/c1": {"output_tokens": 0, "model": "gpt-5", "input_tokens": "900", "operation": "chat",
                       "finish_reasons": ["stop"], "severity": "high"},
        "em_gemini_upper/c1": {"finish_reasons": ["stop"], "operation": "generate_content"},
        "em_by_name/c1": {"operation": "chat"},
        "em_choices/c1": {"finish_reasons": ["stop", "length"]},
    }),
}
# label, query, text to replace in the query, replacement, expected set of keys after the change
VARIANTS = [
    ("min_truncations 1", "truncation_loop", "2 AS min_truncations", "1 AS min_truncations",
     TR_FIRE | {"tr_one", "tr_one_span_two_choices", "tr_split_a", "tr_split_b", "tr_one_old",
                "tr_nested_dup", "tr_dup_rows"}),
    ("min_truncations 3", "truncation_loop", "2 AS min_truncations", "3 AS min_truncations",
     {"tr_three"}),
    ("OpenAI spelling only", "truncation_loop",
     "['length', 'max_tokens', 'model_length', 'max_output_tokens'] AS truncation_reasons",
     "['length'] AS truncation_reasons",
     TR_FIRE - {"tr_anthropic", "tr_gemini_upper", "tr_mixed", "tr_other_spellings"}),
    ("lookback 7300 s", "truncation_loop", "600 AS lookback_s", "7300 AS lookback_s",
     TR_FIRE | {"tr_old", "tr_one_old"}),
    ("OpenAI spelling only", "empty_model_response",
     "['stop', 'end_turn', 'stop_sequence', 'complete'] AS stop_reasons", "['stop'] AS stop_reasons",
     EM_FIRE - {"em_end_turn/c1", "em_stop_sequence/c1", "em_cohere/c1"}),
    ("lookback 7300 s", "empty_model_response", "600 AS lookback_s", "7300 AS lookback_s",
     EM_FIRE | {"em_old/c1"}),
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
            if name == "truncation_loop" and any(len(v) != 1 for v in by_key.values()):
                problems.append("a run gave more than one row")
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
