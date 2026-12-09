#!/usr/bin/env python3
"""Run the three research-rule OpenLIT queries (2026-12-04) against synthetic spans: cases that
must fire and cases that must stay silent. Uses chdb (embedded ClickHouse) with the table layout of
the OpenTelemetry ClickHouse Exporter (the one OpenLIT writes to).

  python3 translations/openlit/tests/run_research_rules_queries.py   # needs: pip install chdb
Exit 0 when every case behaves, 1 otherwise.

Every group of spans uses its own trace id, so one table holds all cases. Offsets are seconds
before now (a smaller number is a later span).
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from chdb import session

HERE = Path(__file__).resolve().parent.parent

DDL = """
CREATE TABLE otel.otel_traces (
  Timestamp DateTime64(9) CODEC(Delta, ZSTD(1)),
  TraceId String, SpanId String, ParentSpanId String, TraceState String,
  SpanName LowCardinality(String), SpanKind LowCardinality(String),
  ServiceName LowCardinality(String),
  ResourceAttributes Map(LowCardinality(String), String),
  ScopeName String, ScopeVersion String,
  SpanAttributes Map(LowCardinality(String), String),
  Duration Int64, StatusCode LowCardinality(String), StatusMessage String
) ENGINE = MergeTree ORDER BY (ServiceName, SpanName, toDateTime(Timestamp))
"""

rows = []  # (span name, seconds ago, trace id, attributes)
T = "trustabl"


def span(name, ago_s, trace, attrs):
    rows.append((name, ago_s, trace, attrs))


def root(trace, ago=10, reason="final_answer"):
    span("invoke_agent", ago, trace, {f"{T}.run_id": "run_" + trace, f"{T}.exit_reason": reason})


def tool(trace, ago, name, err=None, effect=None):
    a = {"gen_ai.tool.name": name}
    if err:
        a["error.type"] = err
    if effect:
        a[f"{T}.tool.side_effect"] = effect
    span("execute_tool", ago, trace, a)


def chat(trace, req=None, resp=None, ago=60):
    a = {"gen_ai.request.model": "m1", "gen_ai.provider.name": "p1"}
    if req is not None:
        a["gen_ai.request.service_tier"] = req
    if resp is not None:
        a["gen_ai.response.service_tier"] = resp
    span("chat", ago, trace, a)


# ---- tool_error_result_answered: key is the trace id
tool("te_fire", 100, "search", err="_OTHER"); root("te_fire")                     # fires
tool("te_retry_ok", 100, "search", err="_OTHER"); tool("te_retry_ok", 50, "search"); root("te_retry_ok")  # silent: resolved
tool("te_other_ok", 100, "search", err="_OTHER"); tool("te_other_ok", 50, "lookup"); root("te_other_ok")  # fires: other tool's success
tool("te_ok_first", 100, "search"); tool("te_ok_first", 50, "search", err="timeout"); root("te_ok_first")  # fires: success was before
tool("te_retry_fail", 100, "search", err="_OTHER"); tool("te_retry_fail", 50, "search", err="_OTHER"); root("te_retry_fail")  # fires, 2 failures
tool("te_tie", 100, "search", err="_OTHER"); tool("te_tie", 100, "search"); root("te_tie")  # fires: equal start is not later
tool("te_clean", 100, "search"); root("te_clean")                                  # silent: no error
tool("te_maxsteps", 100, "search", err="_OTHER"); root("te_maxsteps", reason="max_steps")  # silent: not final_answer
tool("te_noroot", 100, "search", err="_OTHER")                                     # silent: run has no root yet
tool("te_old", 90000, "search", err="_OTHER"); root("te_old", ago=90000)           # silent: outside lookback
tool("te_two_a", 100, "a", err="_OTHER"); tool("te_two_a", 90, "b", err="500"); tool("te_two_a", 50, "b"); root("te_two_a")  # fires for a only
root("te_notools")                                                                 # silent: no tool spans

# ---- read_named_tool_with_side_effect: key is the trace id
tool("rn_get_w", 100, "get_and_send_email", effect="write")                        # fires
tool("rn_list_irr", 100, "list_and_delete", effect="irreversible")                 # fires
tool("rn_read_ok", 100, "get_user", effect="read")                                 # silent
tool("rn_pure_ok", 100, "describe_table", effect="pure")                           # silent
tool("rn_write_name", 100, "send_email", effect="write")                           # silent: not read-named
tool("rn_midname", 100, "do_get_and_write", effect="write")                        # silent: verb not at the start
tool("rn_upper", 100, "Get_user", effect="write")                                  # silent: case sensitive
tool("rn_noverb", 100, "getaway", effect="write")                                  # silent: no underscore
tool("rn_nolabel", 100, "get_x")                                                   # silent: no label
tool("rn_fetch", 100, "fetch_and_post", effect="write")                            # fires
tool("rn_search", 100, "search_x", effect="irreversible")                          # fires
tool("rn_read_prefix", 100, "read_secrets", effect="write")                        # fires
tool("rn_describe", 100, "describe_x", effect="write")                             # fires
tool("rn_old", 90000, "get_x", effect="write")                                     # silent: outside lookback

# ---- service_tier_mismatch: key is the trace id
chat("st_fire", "priority", "default")                                             # fires
chat("st_flex", "flex", "default")                                                 # fires
chat("st_same", "priority", "priority")                                            # silent
chat("st_auto", "auto", "default")                                                 # silent: request auto
chat("st_noresp", "priority")                                                      # silent: no response tier
chat("st_noreq", None, "default")                                                  # silent: no request tier
chat("st_none")                                                                    # silent: neither
chat("st_case", "priority", "PRIORITY")                                            # fires: compared as sent
chat("st_std_only", "standard_only", "standard")                                   # fires (see Limits)
chat("st_old", "priority", "default", ago=90000)                                   # silent: outside lookback

CASES = {
    "tool_error_result_answered": ("trace_id", {"te_fire", "te_other_ok", "te_ok_first",
                                                "te_retry_fail", "te_tie", "te_two_a"}),
    "read_named_tool_with_side_effect": ("trace_id", {"rn_get_w", "rn_list_irr", "rn_fetch",
                                                      "rn_search", "rn_read_prefix", "rn_describe"}),
    "service_tier_mismatch": ("trace_id", {"st_fire", "st_flex", "st_case", "st_std_only"}),
}
EXACT = {
    "tool_error_result_answered": lambda r: (
        {x["trace_id"]: (x["failed_tools"], x["failures"]) for x in r}["te_two_a"] == (["a"], 1)
        and {x["trace_id"]: x["failures"] for x in r}["te_retry_fail"] == 2
        and {x["trace_id"]: x["run_id"] for x in r}["te_fire"] == "run_te_fire"),
    "read_named_tool_with_side_effect": lambda r: {
        x["tool_name"]: x["side_effect"] for x in r}["list_and_delete"] == "irreversible",
    "service_tier_mismatch": lambda r: {
        x["trace_id"]: (x["request_tier"], x["response_tier"]) for x in r}["st_fire"]
        == ("priority", "default"),
}


def run(s, name, sql=None):
    sql = sql or (HERE / f"{name}.sql").read_text()
    out = s.query(sql, "JSONEachRow").bytes().decode().strip().splitlines()
    return [json.loads(line) for line in out]


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    # One fixed base time, so two spans with the same offset have exactly equal timestamps.
    base = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    for i, (name, ago, trace, a) in enumerate(rows):
        m = "map(" + ",".join(f"'{k}','{v}'" for k, v in a.items()) + ")"
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, "
            f"SpanAttributes) VALUES (toDateTime64('{base}', 9, 'UTC') - toIntervalSecond({ago}), '{trace}', 's{i:03d}', '', "
            f"'{name}', {m})"
        )
    bad = 0
    for rule, (col, want) in CASES.items():
        out = run(s, rule)
        got = {r[col] for r in out}
        ok = got == want and EXACT[rule](out)
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {rule}: fired {sorted(got)}")
        if not ok:
            print("   expected", sorted(want), "\n   rows:", out)

    def variant(name, old, new, want):
        nonlocal bad
        sql = (HERE / f"{name}.sql").read_text()
        assert old in sql, f"{name}: {old!r} not in the WITH line"
        got = {r["trace_id"] for r in run(s, name, sql.replace(old, new, 1))}
        ok = got == want
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name} with {new.strip()}: {sorted(got)}")

    variant("service_tier_mismatch", "['auto'] AS skip_request_tiers",
            "['auto', 'standard_only'] AS skip_request_tiers",
            {"st_fire", "st_flex", "st_case"})
    variant("service_tier_mismatch", "['auto'] AS skip_request_tiers",
            "CAST([], 'Array(String)') AS skip_request_tiers",
            {"st_fire", "st_flex", "st_case", "st_std_only", "st_auto"})
    variant("read_named_tool_with_side_effect",
            "['get_', 'list_', 'read_', 'search_', 'fetch_', 'describe_'] AS read_prefixes",
            "['get_'] AS read_prefixes", {"rn_get_w"})
    variant("read_named_tool_with_side_effect",
            "['get_', 'list_', 'read_', 'search_', 'fetch_', 'describe_'] AS read_prefixes",
            "['get_', 'send_'] AS read_prefixes", {"rn_get_w", "rn_write_name"})
    sys.exit(1 if bad else 0)


main()
