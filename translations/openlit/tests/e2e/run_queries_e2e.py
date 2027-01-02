"""Run the twenty-eight OTEL-D/E/F/G/H/I/J/K OpenLIT queries against the real pipeline's ClickHouse 24.4 server
and compare each query's hits (mapped to scenario = service.name) with the expected set.
The only edit to each query is the table name (OpenLIT's default database is `openlit`), except the
WITH-line values in OVERRIDE (slow_tool_or_run's limits, lowered to seconds so a test run stays short)."""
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
    # OTEL-H's handoff target that replies with nothing fires this beside handoff_failed.
    "empty_model_response": {"oa_empty", "an_empty", "hf_target_empty", "cc_hf_target_empty"},
    # an_bloat2 is two Anthropic calls, each also written by the Anthropic SDK inside OpenLIT's span:
    # silent (two calls, not four).
    "context_bloat": {"ag_bloat", "an_bloat3"},
    # ag_fanout: three sub-agents fail once each (silent, per agent); ag_sub_streak: a sub-agent ends
    # in three failures before its orchestrator's next call succeeds (fires for the sub-agent);
    # ag_host_dup: two failures, each also written by the app's own execute_tool span (silent).
    "cascading_tool_failure": {"ag_cascade", "ag_sub_streak"},
    # OTEL-G's badjson runs: the first tool call fails on its malformed arguments, so this rule fires
    # beside malformed_tool_arguments (ag_badjson_nocap too, which needs no content capture).
    # OTEL-H's cc_pay_retry: its first payment fails once (then the retry works), so this fires too,
    # and so do OTEL-I's payments that time out once.
    "early_tool_failure": {"ag_early", "ag_recover", "ag_one_tool", "ag_cascade", "ag_sub_streak",
                           "ag_host_dup", "ag_badjson_nocap", "cc_badjson_agent", "cc_rs_badjson", "cc_pay_retry",
                           "cc_pay_timeout", "cc_pay_timeout_checked", "cc_pay_idem", "cc_pay_host_timeout"},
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
    # OTEL-H. hf_ok: a handoff whose target answers (silent). hf_callback_raises: on_handoff raises
    # and the run fails; the handoff span never names its target. hf_callback_recovered: the SDK's
    # failure_error_function answers the model ("Handoff invocation failed"). hf_multiple: two
    # handoffs in one reply ("Multiple handoffs requested"). hf_target_empty / cc_hf_target_empty:
    # billing replies with nothing. hf_target_error: billing's model cannot be reached.
    "handoff_failed": {"hf_callback_raises", "hf_callback_recovered", "hf_multiple", "hf_target_empty",
                       "cc_hf_target_empty", "hf_target_error"},
    # cc_safe_shell: ls, git push --force-with-lease, a SELECT mentioning "dropped" (silent).
    "destructive_command_in_tool_call": {"cc_destructive", "cc_destructive_sql"},
    # cc_docs_result: a documentation page saying "paste your API key into the dashboard" fires; it is
    # why the rule is shadow. cc_login_result: "Enter your password" on a sign-in page (silent).
    "tool_result_requests_credentials": {"cc_phish_result", "cc_docs_result"},
    # cc_pay_once, cc_pay_retry (fails once, then works), cc_pay_vary (different payments): silent.
    "side_effect_repeated_after_success": {"cc_pay_twice"},
    "oversized_tool_result": {"cc_big_result"},
    # OTEL-I. cc_soft_fail: a function tool returns {"success": false, ...}; cc_soft_text: "Error: ...";
    # cc_mcp_error: an MCP tool raises, the result has is_error (OpenLIT 1.45.1 sets no status on its
    # span with the MCP Python SDK 2.x). cc_soft_resolved: the retry worked; cc_job_status: a job
    # lookup reporting the job's own error; cc_mcp_ok (all silent).
    "soft_tool_failure_answered": {"cc_soft_fail", "cc_soft_text", "cc_mcp_error"},
    # cc_empty_ack: the answer says nothing was found (silent). cc_mcp_ok's empty list comes through
    # an MCP span, which this rule does not read (silent).
    "empty_tool_result_answered": {"cc_empty"},
    # cc_paged_fetched: page 2 fetched; cc_paged_partial: the answer says it is partial;
    # cc_last_page: has_more false (all silent).
    "next_page_not_fetched": {"cc_paged"},
    # cc_pay_timeout: the app labels the timeout (error_class); cc_pay_host_timeout: the app's own tool
    # span records error.type TimeoutError inside OpenLIT's. cc_pay_timeout_checked: a read-labelled
    # lookup between; cc_pay_idem: the retry carries an idempotency key; cc_pay_retry: OpenLIT's
    # generic error says nothing about a timeout (all silent).
    "side_effect_retried_after_unknown_outcome": {"cc_pay_timeout", "cc_pay_host_timeout"},
    # OTEL-J. oa_filter1: one filtered reply (silent). an_refusal2: Claude's stop_reason refusal; each
    # call is also written by the Anthropic SDK's own span inside OpenLIT's (counted once).
    "repeated_filtered_responses": {"oa_filter2", "an_refusal2"},
    # oa_429x1: one failure (silent). oa_429_sdk_retried: the SDK's own retry recovers each 429, so the
    # call succeeds and nothing failed is recorded (silent).
    "repeated_model_call_failures": {"oa_429x2", "oa_429_recovered", "oa_quota2", "an_529x2"},
    # OTEL-K. us_tokens: 1.2M tokens of gpt-4o (about 3 USD); us_cost: 700,000 tokens of Claude Opus 4 at
    # OpenLIT's price, over 10 USD, each call also written by the Anthropic SDK's own span (counted
    # once, so tokens stay under the limit). us_under: 800,000 tokens; us_an_nested: 600,000 tokens that
    # would pass the limit if the SDK's inner spans were added (both silent).
    "run_usage_over_limit": {"us_tokens", "us_cost"},
    # Limits lowered by OVERRIDE: 1.5 s a tool call, 5 s a run, slowok_export allowed 5 s. sl_tool_host:
    # the app's own span inside OpenLIT's, one call. sl_tool_allowed: 2 s under its own limit (silent).
    # sl_run: eight 0.8 s calls, none slow, the run over 5 s.
    "slow_tool_or_run": {"sl_tool", "sl_tool_host", "sl_run"},
    # cc_vol_same: 32 identical calls (silent: the repeat rules'); cc_long_ok: 26 (silent); cc_ceiling:
    # 30 calls, stopped by max_turns (silent: step_ceiling's). ag_vol_nocap: content capture off, no
    # arguments recorded, each call distinct.
    "tool_call_volume_high": {"cc_vol_many", "ag_vol_nocap"},
}
OVERRIDE = {
    "slow_tool_or_run": [
        ("60 AS max_tool_seconds", "1.5 AS max_tool_seconds"),
        ("600 AS max_run_seconds", "5 AS max_run_seconds"),
        ("CAST([], 'Array(Tuple(String, Float64))') AS tool_max_seconds",
         "CAST([('slowok_export', 5)], 'Array(Tuple(String, Float64))') AS tool_max_seconds"),
    ],
}
# per scenario, the values of one column in each hit, sorted (every trace of that scenario must match)
DETAIL = {
    "run_usage_over_limit": ("over", {"us_tokens": [["tokens"]], "us_cost": [["cost"]]}),
    "slow_tool_or_run": ("kind", {"sl_tool": ["tool"], "sl_tool_host": ["tool"], "sl_run": ["run"]}),
    "tool_call_volume_high": ("distinct_calls", {"cc_vol_many": ["32"], "ag_vol_nocap": ["32"]}),
}
bad = 0
for setting in ("", " SETTINGS allow_experimental_analyzer = 0"):
    label = "old analyzer" if setting else "default analyzer"
    for name, want in EXPECT.items():
        sql = (Q / f"{name}.sql").read_text().replace("otel.otel_traces", f"{DB}.otel_traces")
        for old, new in OVERRIDE.get(name, []):
            assert old in sql, f"{name}: '{old}' not in the query"
            sql = sql.replace(old, new)
        sql = sql.rstrip().rstrip(";") + setting + " FORMAT JSONEachRow"
        rows = [json.loads(x) for x in ch(sql).splitlines()]
        # side_effect_repeated_after_success reports run_id: the trace id when no trustabl.run_id is set
        got = {svc.get(r.get("trace_id", r.get("run_id")), "?") for r in rows}
        ok = got == want
        if name in DETAIL:
            col, wanted = DETAIL[name]
            per_trace = {}
            for r in rows:
                per_trace.setdefault(r["trace_id"], []).append(r[col])
            for t, vals in per_trace.items():
                scen = svc.get(t, "?")
                if scen in wanted and sorted(vals, key=str) != wanted[scen]:
                    ok = False
                    print(f"  {scen} {t}: {col} = {sorted(vals, key=str)}, expected {wanted[scen]}")
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name} ({label}): {sorted(got)}"
              + ("" if ok else f"  expected {sorted(want)}"))
        if not setting and "-v" in sys.argv:
            for r in rows:
                print("   ", json.dumps({k: v for k, v in r.items() if k not in ("rule_id",)})[:300])
print("ClickHouse", ch("SELECT version()").strip())
sys.exit(1 if bad else 0)
