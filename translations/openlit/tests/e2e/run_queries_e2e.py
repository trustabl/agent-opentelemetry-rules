"""Run the fourteen OTEL-D/E/F/G OpenLIT queries against the real pipeline's ClickHouse 24.4 server and
compare each query's hits (mapped to scenario = service.name) with the expected set.
The only edit to each query is the table name (OpenLIT's default database is `openlit`)."""
import json
import os
import sys
import urllib.request
from pathlib import Path

Q = Path(__file__).resolve().parents[2]
CH = os.environ.get("E2E_CLICKHOUSE_URL", "http://127.0.0.1:8123/")
DB = os.environ.get("E2E_DATABASE", "openlit")


def ch(sql):
    req = urllib.request.Request(CH, data=sql.encode())
    with urllib.request.urlopen(req) as r:
        return r.read().decode()


svc = {}
for line in ch(f"SELECT DISTINCT TraceId, ResourceAttributes['service.name'] FROM {DB}.otel_traces FORMAT TSV").splitlines():
    t, s = line.split("\t")
    svc[t] = s

EXPECT = {
    "truncation_loop": {"oa_trunc2", "an_trunc2"},
    # OpenLIT 1.45.1 writes no output_tokens for a streamed reply without usage, so an empty
    # streamed reply is silent: the limit the rule header states.
    "empty_model_response": {"oa_empty", "an_empty"},
    # an_bloat2 is two Anthropic calls, each also written by the Anthropic SDK inside OpenLIT's span:
    # silent (two calls, not four).
    "context_bloat": {"ag_bloat", "an_bloat3"},
    # ag_fanout: three sub-agents fail once each (silent, per agent); ag_sub_streak: a sub-agent ends
    # in three failures before its orchestrator's next call succeeds (fires for the sub-agent);
    # ag_host_dup: two failures, each also written by the app's own execute_tool span (silent).
    "cascading_tool_failure": {"ag_cascade", "ag_sub_streak"},
    # OTEL-G's badjson runs: the first tool call fails on its malformed arguments, so this rule fires
    # beside malformed_tool_arguments (ag_badjson_nocap too, which needs no content capture).
    "early_tool_failure": {"ag_early", "ag_recover", "ag_one_tool", "ag_cascade", "ag_sub_streak",
                           "ag_host_dup", "ag_badjson_nocap", "cc_badjson_agent", "cc_rs_badjson"},
    # lb_creds2_dup: two reads, one exported twice (silent).
    "repeated_credential_reads": {"lb_creds3"},
    "skill_digest_unverified": {"acs_false"},
    # OTEL-F. md_dated / md_an_dated: dated snapshots of the model asked for, md_an_alias /
    # md_turbo_alias: claude-opus-4-0 and gpt-4-turbo-preview answered by their snapshots (silent); md_an_sub is
    # one row although the Anthropic SDK's span names the same two models inside OpenLIT's.
    "served_model_mismatch": {"md_router", "md_cheaper", "md_an_sub"},
    # ag_thrash_short: two rounds then another tool (silent).
    # cc_ceiling and cc_rs_turn_limit alternate search and kb until max_turns stops them: the cycle
    # this shadow rule reads, beside step_ceiling.
    "tool_thrashing": {"ag_thrash2", "ag_thrash3", "cc_ceiling", "cc_rs_turn_limit"},
    # handoffs (Agent.handoffs) and agents run as tools (Agent.as_tool), five or six runs; one
    # delegation each in the _once scenarios; ag_fanout delegates forward only. ag_handoff_hub: triage
    # routes to billing, refund and shipping once each and gets control back each time (silent);
    # ag_worker_tree: orchestrator -> worker -> sub-worker three times (silent).
    "delegation_loop": {"ag_handoff_loop", "ag_nested_loop"},
    # OTEL-G. cc_* scenarios run with content capture on, the others off.
    # cc_ghost_chat: a raw chat call offering two tools and getting a third; OpenLIT writes the
    # offered list in a log event, not on the span, so there is nothing to compare with (silent, the
    # limit the rule states). cc_handoff: transfer_to_billing is the handoff's tool (silent).
    # cc_rs_parallel_ghost: the Responses API reply kept only the known call; the SDK's "Tool not
    # found" error fires it. ag_ghost_nocap: capture off, fired by the same error.
    "unknown_tool_requested": {"cc_ghost_agent", "cc_rs_ghost", "cc_rs_parallel_ghost", "cc_ghost_return_error",
                               "ag_ghost_nocap"},
    # ag_badjson_nocap: capture off, nothing to read (silent).
    "malformed_tool_arguments": {"cc_badjson_agent", "cc_badjson_chat", "cc_rs_badjson"},
    "oversized_tool_arguments": {"cc_big_args", "cc_blob_args", "cc_rs_blob"},
    # cc_long_ok: 27 model calls under max_turns 40, finished (silent). ag_host_loop_cap: the app's
    # own loop stops after 12 calls with the model still asking for tools, no error recorded;
    # ag_host_loop_done: the same loop finishing in 11 calls (silent).
    # cc_turn_limit_handled: the app's max_turns error handler returns a fallback answer, so no
    # exception, but the SDK still marks the span.
    "step_ceiling": {"cc_ceiling", "cc_turn_limit", "cc_rs_turn_limit", "ag_turn_limit_nocap", "ag_host_loop_cap",
                     "cc_turn_limit_handled"},
}
bad = 0
for setting in ("", " SETTINGS allow_experimental_analyzer = 0"):
    label = "old analyzer" if setting else "default analyzer"
    for name, want in EXPECT.items():
        sql = (Q / f"{name}.sql").read_text().replace("otel.otel_traces", f"{DB}.otel_traces")
        sql = sql.rstrip().rstrip(";") + setting + " FORMAT JSONEachRow"
        rows = [json.loads(x) for x in ch(sql).splitlines()]
        got = {svc.get(r["trace_id"], "?") for r in rows}
        ok = got == want
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name} ({label}): {sorted(got)}"
              + ("" if ok else f"  expected {sorted(want)}"))
        if not setting and "-v" in sys.argv:
            for r in rows:
                print("   ", json.dumps({k: v for k, v in r.items() if k not in ("rule_id",)})[:300])
print("ClickHouse", ch("SELECT version()").strip())
sys.exit(1 if bad else 0)
