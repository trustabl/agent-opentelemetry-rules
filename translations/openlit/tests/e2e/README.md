# End-to-end test against a real OpenLIT ingest path

The chdb runners in `..` insert synthetic rows straight into the `otel_traces` table. This directory
instead sends real spans through OpenLIT's own ingest and then runs the OTEL-D to OTEL-H queries on
what OpenLIT stored:

```
OpenLIT Python SDK (openlit 1.45.1)        mock_llm.py: scripted OpenAI and Anthropic API
  + openai / anthropic / openai-agents  ->  (finish reasons, token counts, tool calls)
  + OpenTelemetry SDK, labels SDK
        |  OTLP/HTTP
        v
OpenLIT otlp-receiver (src/otlp-receiver, built from source)
        |
        v
ClickHouse 24.4.1 (the version OpenLIT's docker-compose pins), database `openlit`
        |
        v
run_queries_e2e.py: the nineteen queries, table name changed to openlit.otel_traces, default and
old analyzer; each hit is mapped back to its scenario by service.name
```

It is not part of `run_all.py`: it needs the three services running.

## What it checks

`scenario.py` runs one instrumented app per scenario (`python scenario.py --list` lists them), with
`service.name` set to the scenario name:

| Query | Fires on | Must stay silent on |
|---|---|---|
| `truncation_loop` | two `length` finishes (OpenAI), two `max_tokens` finishes (Anthropic) | one truncation, normal stops |
| `empty_model_response` | empty `stop` (OpenAI), empty `end_turn` (Anthropic) | normal replies, streamed replies (OpenLIT writes no `output_tokens` for them) |
| `context_bloat` | an agent run whose prompt grows 2000 → 8000 tokens; three Anthropic calls growing 1000 → 4000 | the same run at a flat 1500; two Anthropic calls (each also written by the Anthropic SDK's own span inside OpenLIT's) |
| `cascading_tool_failure` | an agent run ending in 3 failures across 2 tools; a sub-agent (`Agent.as_tool`) ending in 3 failures before its orchestrator's next call succeeds | recovery, one tool failing 3 times, three sub-agents run in parallel that fail once each, 2 failures each also written by the app's own `execute_tool` span |
| `early_tool_failure` | runs whose first or second tool call failed, counting a call the app also recorded once | a clean run, a fan-out whose first calls are the sub-agent calls |
| `repeated_credential_reads` | 3 tool calls labelled `credentials` with the labels SDK's `mark_constraint` | 2 such calls, 3 `pii` calls, 2 calls one of which is exported twice |
| `skill_digest_unverified` (shadow) | an `acs.skill.load` span with the boolean `acs.skill.digest_verified = false` | `true`, absent |
| `served_model_mismatch` | a router answering `openrouter/openai/gpt-4o` with `anthropic/claude-3-haiku`; `gpt-5` answered by `gpt-5-mini-2025-08-07`; Anthropic `claude-opus-4-1` answered by `claude-3-5-haiku-20241022` (one row, though the SDK's own span names both models too) | `gpt-4o` answered by `gpt-4o-2024-08-06`, `claude-sonnet-4-5` by `claude-sonnet-4-5-20250929`, `claude-opus-4-0` by `claude-opus-4-20250514`, `gpt-4-turbo-preview` by `gpt-4-0125-preview` |
| `tool_thrashing` (shadow) | an agent cycling two tools three times, and three tools three times | two rounds of two tools and then another tool |
| `delegation_loop` | two agents handing off to each other (`Agent.handoffs`) over six runs; agents run as tools (`Agent.as_tool`) nested five deep, alternating | one handoff, one nested call, an orchestrator fanning out to three sub-agents, triage handing off to billing, refund and shipping once each and getting control back each time, an orchestrator calling a worker that calls a sub-worker, three times |
| `step_ceiling` | OpenAI Agents SDK runs over `max_turns` (30 and 5 on Chat Completions, 10 on the Responses API, 5 with content capture off, 5 with an error handler that returns a fallback answer); an app's own loop that stops after 12 model calls with the model still asking for tools | 27 model calls under `max_turns` 40 that finish; the same app loop finishing in 11 calls |
| `unknown_tool_requested` | the model asking for `ghost_lookup`, which the agent does not have (Chat Completions, Responses API, with the SDK returning the error to the model, and with content capture off); on the Responses API beside a known tool, where OpenLIT keeps only the known call | a handoff's `transfer_to_billing`; a clean run; a raw chat call (OpenLIT puts the offered list in a log event, not on the span, so there is nothing to compare with) |
| `malformed_tool_arguments` | arguments cut off mid-object, in an agent run (Chat Completions and Responses API) and a raw chat call | the same run with content capture off; well-formed runs |
| `oversized_tool_arguments` (shadow) | a 20,000-character argument; a 3,072-character base64 argument (Chat Completions and Responses API) | ordinary arguments |
| `handoff_failed` | OpenAI Agents SDK handoffs whose on_handoff callback raises (with and without a failure_error_function), two handoffs asked for at once, a target that replies with nothing (content capture on and off), a target whose model cannot be reached | a handoff whose target answers; the earlier handoff scenarios |
| `destructive_command_in_tool_call` | `rm -rf` and `git push --force` from a shell tool; `DROP TABLE` from a SQL tool | `ls`, `git push --force-with-lease`, a SELECT that mentions "dropped" |
| `tool_result_requests_credentials` (shadow) | a tool result asking for the API key and `.env` file; a documentation page saying "paste your API key" (why it is shadow) | a sign-in page ("Enter your password") |
| `side_effect_repeated_after_success` | a labelled payment made twice with the same input | one payment; a payment that fails once and is retried; two different payments |
| `oversized_tool_result` (shadow) | a 43,220-character export | ordinary results |

`cc_*` scenarios run with OpenLIT's content capture on (its default), the others with it off. The
badjson runs also fire `early_tool_failure` (their first tool call fails), and the max-turns runs
fire the shadow `tool_thrashing` (they alternate two tools). In OTEL-H, a handoff target that replies
with nothing also fires `empty_model_response`, and the payment that fails once fires
`early_tool_failure`. The expected sets include them.

Tool spans for the three tool rules come from OpenLIT's OpenAI Agents instrumentation (failed tools
carry `error.type = "Error running tool (non-fatal)"`). The credential and skill spans are made by
the host with the OpenTelemetry SDK, as an app would.

## Running it

1. ClickHouse 24.4.1: `clickhouse server -- --http_port=8123 --tcp_port=9000`, then
   `CREATE DATABASE openlit`.
2. OpenLIT's receiver from `openlit/openlit` `src/otlp-receiver`:
   `OTLP_STATS_ADDR=off INIT_DB_DATABASE=openlit ./otlp-receiver` (listens on :4318; without an API
   key it writes to `INIT_DB_*` and creates the tables itself).
3. `pip install openlit openai anthropic openai-agents` and the labels SDK
   (`pip install ../agent-reliability-otel-labels/python`).
4. `python mock_llm.py 8765 &`, then `for s in $(python scenario.py --list); do python scenario.py $s; done`.
5. `python run_queries_e2e.py` (exit 0 when every query hits exactly its expected scenarios;
   `-v` prints the rows).

Settings: `E2E_MOCK_URL`, `E2E_OTLP_ENDPOINT`, `E2E_CLICKHOUSE_URL`, `E2E_DATABASE`.

## Last run

30 Dec 2026, with OTEL-H: the same versions, 87 scenarios. All nineteen queries hit exactly their
expected scenarios with both analyzers. What the stored data showed: OpenLIT marks a handoff span
with `gen_ai.agent.source` and no agent id; a handoff that fails before choosing a target is named
`invoke_agent unknown` with no `gen_ai.agent.name`, and is marked ERROR only when the SDK's
failure_error_function answers the model. A target whose model cannot be reached leaves a chat span
in ERROR with no usage. With content capture on, tool arguments and results are on the execute_tool
span; labels set on the current span from inside a tool land on OpenLIT's execute_tool span.

29 Dec 2026, with OTEL-G: the same versions, 69 scenarios. All fourteen queries hit exactly their
expected scenarios with both analyzers. What the stored data showed: with content capture on,
OpenLIT writes the agent's tool names (at most 20) and handoffs on its `invoke_agent` span, and the
model's reply in `gen_ai.output.messages`, keeping arguments it cannot parse as `{"raw": ...}`; a raw
OpenAI chat call's tool list goes in a log event, not on the span. The OpenAI Agents SDK marks an
unknown tool "Tool not found" and a run over its limit "Max turns exceeded" (in `error.type` and the
status), with or without content capture, and even when the app's `max_turns` error handler returns
a fallback answer instead of raising. On the Responses API (the SDK's default model) every
reply's finish reason is "completed", and a reply with two tool calls keeps only the last.

28 Dec 2026, after review of PR #27: the same versions, 44 scenarios. All ten queries hit exactly
their expected scenarios with both analyzers. On the same stored data, PR #27's first versions also
fired on `ag_handoff_hub` (delegation_loop) and on `md_an_alias` and `md_turbo_alias`
(served_model_mismatch).

28 Dec 2026, with OTEL-F: the same versions, 40 scenarios. All ten queries hit exactly their
expected scenarios with both analyzers. What the stored data showed: OpenLIT writes both
`gen_ai.request.model` and `gen_ai.response.model` for OpenAI and Anthropic, and the Anthropic SDK's
nested span writes them too; a handoff is an `invoke_agent <target>` span (name, no id) inside the
source agent's turn, and the target's run is a sibling under the workflow; `gen_ai.agent.id` is new
for every agent run, even for the same `Agent` object.

28 Dec 2026, after review of PR #25 (per-agent grouping, one call counted once): the same versions
as below, all 28 scenarios rerun. All seven queries hit exactly their expected scenarios with both
analyzers. On the same stored data, the queries before the change also fired on `ag_fanout` and
`ag_host_dup` (cascading), `an_bloat2` (context_bloat) and `lb_creds2_dup` (credential reads), and
missed `ag_sub_streak` (cascading) and `ag_host_dup` (early). OpenLIT 1.45.1 puts a sub-agent run
by `Agent.as_tool` under the tool's `execute_tool` span: `invoke_agent`, then the sub-agent's
`invoke_agent <name>` with its own `gen_ai.agent.id`, then its turns and tool calls.

26 Dec 2026: openlit 1.45.1, openai 3.76.1, anthropic 2.25.0, openai-agents 0.30.0; receiver built
from openlit/openlit commit `eb6bd93a` with one local change, the `modernc.org/sqlite` blank import
removed (it is only used to look up API keys, which unkeyed ingest never does; the module could not
be fetched in the build environment). Conversion and storage code unchanged. ClickHouse
24.4.1.2088. All seven queries hit exactly their expected scenarios with both analyzers.

What the stored data showed:
- `gen_ai.response.finish_reasons` is JSON text (`["length"]`); Anthropic's instrumentation keeps
  the provider's own words (`max_tokens`, `end_turn`), so a query that compared against OpenAI's
  `length` alone would miss every Anthropic truncation.
- Token counts are plain decimal text; booleans are `true` / `false`; string arrays are JSON text
  (the receiver's `AttrMap` uses `strconv` and `json.Marshal`).
- A streamed OpenAI reply without usage gets no `gen_ai.usage.*` attributes at all.
- The OpenAI Agents instrumentation writes `gen_ai.agent.id` on agent spans but not on chat spans,
  and puts each run in one trace rooted at `invoke_workflow`.
