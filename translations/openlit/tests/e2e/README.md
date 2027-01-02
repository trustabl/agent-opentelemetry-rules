# End-to-end test against a real OpenLIT ingest path

The chdb runners in `..` insert synthetic rows straight into the `otel_traces` table. This directory
instead sends real spans through OpenLIT's own ingest and then runs the OTEL-D to OTEL-K queries on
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
run_queries_e2e.py: the twenty-eight queries, table name changed to openlit.otel_traces, default and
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
| `soft_tool_failure_answered` | a function tool returning `{"success": false, ...}`; one returning "Error: customer 42 not found"; an MCP tool that raises, called through the MCP Python SDK's `ClientSession` (the result has `is_error`; OpenLIT 1.45.1 sets no status on its span) | the same soft failure retried successfully; a job lookup reporting the job's own error; an MCP call that works |
| `empty_tool_result_answered` (shadow) | a search returning `{"results": [], "total": 0}` and an answer that does not say so | the same search answered "I couldn't find any matching orders."; an empty list through an MCP span (not read) |
| `next_page_not_fetched` (shadow) | a list returning `has_more: true`, then an answer | page 2 fetched; an answer saying "the first 20 records; more are available"; `has_more: false` |
| `repeated_filtered_responses` | two OpenAI replies finishing `content_filter`; two Claude replies with `stop_reason` `refusal` (each also written by the Anthropic SDK's span: counted once) | one filtered reply |
| `repeated_model_call_failures` | two 429 rate limits (and the same with a third call that works); two 429s for an exhausted quota (class quota); two Anthropic 529s (OverloadedError) | one failure; 429s that the OpenAI SDK's own retry recovers (the call succeeds) |
| `run_usage_over_limit` | 1.2M tokens of gpt-4o in one run (token limit); 700,000 tokens of Claude Opus 4 at OpenLIT's price, over 10 USD (cost limit; each call also written by the Anthropic SDK's span: counted once, so the token limit is not reached) | 800,000 tokens; 600,000 Anthropic tokens that would pass the limit if the SDK's inner spans were added |
| `slow_tool_or_run` (limits lowered to 1.5 s a call and 5 s a run) | a 2 s tool call, alone and also written by the app's own tool span (one finding); a run of eight 0.8 s calls (the run, not the calls) | a 2 s tool given its own 5 s limit; every other scenario |
| `tool_call_volume_high` | 32 different tool calls in one agent run, with content capture on and off (off: no arguments recorded, each call distinct) | 32 identical calls; 26 calls; 30 calls stopped by `max_turns` |
| `side_effect_retried_after_unknown_outcome` | a labelled payment that times out once and is retried, with the timeout labelled (`trustabl.tool.error_class`) or recorded by the app's own tool span (`error.type` TimeoutError) | a read-labelled payment lookup between; a retry with an idempotency key; a payment whose failure OpenLIT records only as "Error running tool (non-fatal)" |

`cc_*` scenarios run with OpenLIT's content capture on (its default), the others with it off. The
badjson runs also fire `early_tool_failure` (their first tool call fails), and the max-turns runs
fire the shadow `tool_thrashing` (they alternate two tools). In OTEL-H, a handoff target that replies
with nothing also fires `empty_model_response`, and the payment that fails once fires
`early_tool_failure`; in OTEL-I so do the payments that time out once. The expected sets include
them. `run_queries_e2e.py` lowers `slow_tool_or_run`'s limits on its WITH line (OVERRIDE) so the
slow scenarios take seconds, and checks which limit or kind each OTEL-K hit names (DETAIL).
`mcp_server.py` is the MCP server the MCP scenarios start (MCP Python SDK 2.x).

Tool spans for the three tool rules come from OpenLIT's OpenAI Agents instrumentation (failed tools
carry `error.type = "Error running tool (non-fatal)"`). The credential and skill spans are made by
the host with the OpenTelemetry SDK, as an app would.

## Running it

1. ClickHouse 24.4.1: `clickhouse server -- --http_port=8123 --tcp_port=9000`, then
   `CREATE DATABASE openlit`.
2. OpenLIT's receiver from `openlit/openlit` `src/otlp-receiver`:
   `OTLP_STATS_ADDR=off INIT_DB_DATABASE=openlit ./otlp-receiver` (listens on :4318; without an API
   key it writes to `INIT_DB_*` and creates the tables itself).
3. `pip install openlit openai anthropic openai-agents mcp` and the labels SDK
   (`pip install ../agent-reliability-otel-labels/python`).
4. `python mock_llm.py 8765 &`, then `for s in $(python scenario.py --list); do python scenario.py $s; done`.
   The queries read the last 10 minutes, so every scenario must run within that: running them three
   at a time (`python scenario.py --list | tr ' ' '\n' | xargs -P 3 -I{} python scenario.py {}`)
   takes about 4 minutes.
5. `python run_queries_e2e.py` (exit 0 when every query hits exactly its expected scenarios;
   `-v` prints the rows).

Settings: `E2E_MOCK_URL`, `E2E_OTLP_ENDPOINT`, `E2E_CLICKHOUSE_URL`, `E2E_DATABASE`.

## Last run

1 Jan 2027, with OTEL-K: the same versions, 123 scenarios, run three at a time. All twenty-eight
queries hit exactly their expected scenarios with both analyzers. What the stored data showed:
OpenLIT writes token counts and its cost estimate on its chat span only (agent spans carry none);
the Anthropic SDK's own span inside it repeats the tokens without a cost; the cost is OpenLIT's price
for the requested model (Claude Opus 4 at 15 USD a million input tokens; the mock's made-up model
names cost 0). With content capture off, execute_tool spans carry no arguments. The OpenAI Agents
SDK's run root is an `invoke_workflow` span, and its duration covers the whole run.

1 Jan 2027, with OTEL-J: the same versions, 112 scenarios. All twenty-five queries hit exactly their
expected scenarios with both analyzers. What the stored data showed: OpenLIT writes the provider's
finish reason as it comes (`["content_filter"]`, Claude's `["refusal"]`), and a failed call's
error.type is the SDK's exception class (RateLimitError for a rate limit and for an exhausted quota
alike, OverloadedError for Anthropic's 529), with the provider's message in the status message. The
Anthropic SDK's own span inside OpenLIT's carries the provider's error type (overloaded_error). A 429
the OpenAI SDK retries successfully leaves one successful chat span and no trace of the failure.

1 Jan 2027, with OTEL-I: the same versions plus mcp 2.4.1 (the MCP Python SDK), 103 scenarios. All
twenty-three queries hit exactly their expected scenarios with both analyzers. What the stored data
showed: with the MCP Python SDK 2.x, OpenLIT's MCP span ("mcp tools/call") sets no error status when
a tool fails, because OpenLIT checks the result's isError and the SDK now calls it is_error; the
failure is only in mcp.response.payload. OpenLIT writes a second "mcp tools/call" span inside the
first with a placeholder payload, and the SDK's own span ("MCP send tools/call <tool>", deeper down)
is ERROR with error.type tool_error; none of them is an execute_tool span. Through the OpenAI Agents
SDK an MCP tool error raises, and the execute_tool span carries the SDK's generic error.type. That
generic text ("Error running tool (non-fatal)") is all OpenLIT records for any Agents SDK tool failure,
timeouts included; the result reads "An error occurred while running the tool."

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
