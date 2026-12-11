#!/usr/bin/env python3
"""Run the two OTel batch C OpenLIT queries (credential_in_span_attributes,
cost_currency_inconsistent) against synthetic spans: cases that must fire, cases that must stay
silent, and edge cases. Uses chdb (embedded ClickHouse) with OpenLIT's otel_traces definition
(openlit_schema.sql, via openlit_schema.py), including the Events.* columns.

  python3 translations/openlit/tests/run_otel_batch_c_queries.py   # needs: pip install chdb==4.5.1
Exit 0 when every case behaves, 1 otherwise.

Each case has its own trace id (prefix per query), so one table holds all cases and each query is
judged only on the traces written for it. A parameter variant replaces text in the query's WITH
line and runs it again. The credential strings are built at run time from a prefix and filler, so
no token-shaped literal sits in this file.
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


def span(trace, sid, name="work", parent="", kind="Internal", attrs=None, events=None, ago=60.0):
    rows.append(dict(trace=trace, sid=sid, parent=parent, name=name, kind=kind,
                     attrs=attrs or {}, events=events or [], ago=ago))


OLD = 7200  # seconds: outside every query's lookback (the longest is 3600)

# ======================================================================= credential_in_span_attributes
A = "ca_"
ALNUM = "aB3dE5gH7jK9mN1pQ3sT5vW7yZ2bC4dE6fG8hJ0k"          # 40 chars, mixed case and digits
UP = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"                   # upper case and digits


def fill(n, pool=ALNUM):
    return (pool * (n // len(pool) + 1))[:n]


ANT = "sk-ant-" + "api03-" + fill(30)
PROJ = "sk-proj-" + fill(40, ALNUM + "_-")
LEGACY = "sk-" + fill(48)
AKIA = "AKIA" + fill(16, UP)
ASIA = "ASIA" + fill(16, UP)
GHP = "ghp_" + fill(36)
GHPAT = "github_pat_" + fill(30, ALNUM + "_")
XOXB = "xoxb-" + "1234567890-" + fill(24)
XOXP = "xoxp-" + "1234567890-" + fill(24)
JWT = "eyJhbGciOiJIUzI1NiJ9." + fill(30) + "." + fill(20)
AIZA = "AIza" + fill(35, ALNUM + "_-")
SECRETS = [ANT, PROJ, LEGACY, AKIA, ASIA, GHP, GHPAT, XOXB, XOXP, JWT, AIZA]


def ca(t, attrs=None, events=None, name="chat gpt", ago=30):
    span(t, "s1", name, attrs=attrs, events=events, ago=ago)


FIRE = {  # trace -> (attribute key, value, expected kind)
    "ca_anthropic": ("metadata.apiKey", ANT, "anthropic"),
    "ca_openai_proj": ("gen_ai.request.api_key", PROJ, "openai"),
    "ca_openai_legacy": ("call.kwargs.api_key", LEGACY, "openai"),
    "ca_akia": ("aws.access_key", AKIA, "aws"),
    "ca_asia": ("aws.session_key", ASIA, "aws"),
    "ca_ghp": ("repo.token", GHP, "github"),
    "ca_github_pat": ("repo.token", GHPAT, "github"),
    "ca_xoxb": ("slack.token", XOXB, "slack"),
    "ca_xoxp": ("slack.token", XOXP, "slack"),
    "ca_bearer": ("http.request.header.authorization", "Bearer " + JWT, "bearer"),
    "ca_bearer_lower": ("headers", "authorization: bearer " + JWT, "bearer"),
    "ca_google": ("maps.key", AIZA, "google"),
    # inside a larger value, the way Braintrust span metadata holds it
    "ca_json": ("braintrust.metadata", json.dumps({"model": "claude", "apiKey": ANT}), "anthropic"),
    "ca_litellm_repr": ("metadata.extra_headers", "{'Authorization': 'Bearer " + JWT + "'}", "bearer"),
    "ca_in_prompt": ("gen_ai.input.messages", "use this key " + AKIA + " for the deploy", "aws"),
}
for t, (k, v, _kind) in FIRE.items():
    ca(t, {k: v})
ca("ca_edge_openai_32", {"k": "sk-" + fill(32)})            # edge: exactly 32, fires
ca("ca_edge_bearer_20", {"k": "Bearer " + fill(20)})        # edge: exactly 20, fires
# event attribute: reported with the event's name as location
ca("ca_event", events=[("exception", {"exception.message": "call failed, key " + AKIA})])
ca("ca_event_second", events=[("log", {"a": "fine"}), ("gen_ai.client.inference.operation.details",
                                                        {"gen_ai.system_instructions": GHP})])
ca("ca_span_and_event", attrs={"metadata.k": XOXB}, events=[("e", {"x": XOXP})])   # two rows
ca("ca_two_attrs", {"one": ANT, "two": GHP, "plain": "nothing here"})              # two rows
ca("ca_two_events", events=[("e1", {"v": AKIA}), ("e2", {"v": AKIA})])             # two rows
ca("ca_url_other_key", {"http.url": "https://example.com/?x=" + ANT})              # not skipped: another key

SILENT = {
    "ca_url_full": {"url.full": "https://example.com/v1?key=" + ANT},          # batch B's attribute
    "ca_server_address": {"server.address": ANT + "@example.com"},             # batch B's attribute
    "ca_clean": {"gen_ai.operation.name": "chat", "gen_ai.request.model": "claude-x",
                 "trustabl.tool.input_fp": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"},
}
for t, a in SILENT.items():
    ca(t, a)
ca("ca_span_name", name="GET /mcp/" + ANT, attrs={"gen_ai.operation.name": "chat"})  # span name is not read
ca("ca_event_url_full", events=[("e", {"url.full": "https://h/?t=" + GHP})])         # skip applies to events
ca("ca_old", {"k": ANT}, ago=OLD)                                                    # outside the lookback
ca("ca_old_event", events=[("e", {"k": ANT})], ago=OLD)

LOOKALIKES = {  # each must stay silent
    "sk_learn": "pip install sk-learn-pipeline-v2-runtime-selector",
    "task_id": "task-" + fill(40),                       # 'sk-' inside a word
    "ask_dash": "ask-" + fill(40),
    "sk_short": "sk-" + fill(31),                        # one under the length
    "sk_dashes": "sk-" + "-".join([fill(8)] * 5),        # hyphens break the run
    "sk_ant_bare": "the sk-ant- prefix is for Anthropic keys",
    "sk_ant_short": "sk-ant-abc",
    "sk_proj_short": "sk-proj-abc",
    "bearer_prose": "Bearer of bad news arrived early",
    "bearer_word": "Bearer token",
    "bearer_redacted": "Authorization: Bearer <redacted>",
    "bearer_stars": "Authorization: Bearer ********************",
    "bearer_19": "Bearer " + fill(19),
    "bearer_glued": "NonBearer " + fill(40),
    "akia_notes": "AKIA-region-notes-for-the-team",
    "akia_short": "AKIA" + fill(15, UP),
    "akia_long": "AKIA" + fill(17, UP),                  # \b after 16 fails: not a key
    "akia_lower": "akia" + fill(16, UP).lower(),
    "asia_word": "ASIAN markets",
    "ghp_short": "ghp_" + fill(10),
    "ghp_long": "ghp_" + fill(37),
    "ghp_bare": "tokens start with ghp_ or github_pat_",
    "xox_bare": "xoxb-",
    "xox_short": "xoxb-123",
    "xox_other": "xoxa-" + fill(30),
    "aiza_short": "AIza" + fill(10),
    "aiza_prose": "AIza is the prefix",
    "git_sha": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b",
    "uuid": "123e4567-e89b-12d3-a456-426614174000",
    "long_b64": fill(64) + "==",
    "empty": "",
}
for name, v in LOOKALIKES.items():
    ca(f"ca_look_{name}", {"some.attribute": v})

CA_WANT = set()
CA_CHECKS = {}
for t, (k, v, kind) in FIRE.items():
    CA_WANT.add(f"{t}/span/{k}")
    CA_CHECKS[f"{t}/span/{k}"] = {"kind": kind}
for t, k, kind in (("ca_edge_openai_32", "k", "openai"), ("ca_edge_bearer_20", "k", "bearer"),
                   ("ca_url_other_key", "http.url", "anthropic")):
    CA_WANT.add(f"{t}/span/{k}")
    CA_CHECKS[f"{t}/span/{k}"] = {"kind": kind}
for key, kind in (("ca_event/exception/exception.message", "aws"),
                  ("ca_event_second/gen_ai.client.inference.operation.details/gen_ai.system_instructions", "github"),
                  ("ca_span_and_event/span/metadata.k", "slack"), ("ca_span_and_event/e/x", "slack"),
                  ("ca_two_attrs/span/one", "anthropic"), ("ca_two_attrs/span/two", "github"),
                  ("ca_two_events/e1/v", "aws"), ("ca_two_events/e2/v", "aws")):
    CA_WANT.add(key)
    CA_CHECKS[key] = {"kind": kind}
CA_SKIPPED = {"ca_url_full/span/url.full", "ca_server_address/span/server.address",
              "ca_event_url_full/e/url.full"}      # what skip_fields = [] would add

# ======================================================================= cost_currency_inconsistent
C = "cc_"


def cc_meter(t, meter="money", sid="m"):
    span(t, sid, "invoke_agent", attrs={"trustabl.budget.meter": meter, "trustabl.run_id": t,
                                        "gen_ai.agent.id": "agent-1"})


def cc_cost(t, sid, cost="0.012", cur=None, ago=30):
    a = {"gen_ai.operation.name": "chat"}
    if cost is not None:
        a["gen_ai.usage.cost"] = cost
    if cur is not None:
        a["gen_ai.usage.cost.currency"] = cur
    span(t, sid, "chat gpt", parent="m", attrs=a, ago=ago)


cc_meter("cc_missing"); cc_cost("cc_missing", "c1")                                  # fires
cc_meter("cc_missing_empty"); cc_cost("cc_missing_empty", "c1", cur="")              # fires: empty is absent
cc_meter("cc_missing_blank"); cc_cost("cc_missing_blank", "c1", cur="  ")            # fires: blank is absent
cc_meter("cc_zero_cost"); cc_cost("cc_zero_cost", "c1", cost="0")                    # fires: unit still unstated
cc_meter("cc_missing_one_of_two"); cc_cost("cc_missing_one_of_two", "c1", cur="USD")
cc_cost("cc_missing_one_of_two", "c2")                                               # fires (one span lacks it)
cc_meter("cc_missing_many")
for i in range(3):
    cc_cost("cc_missing_many", f"c{i}")                                              # fires, count 3
cc_cost("cc_missing_many", "ok", cur="USD")
cc_meter("cc_mixed"); cc_cost("cc_mixed", "c1", cur="USD"); cc_cost("cc_mixed", "c2", cur="EUR")   # fires
cc_meter("cc_mixed_ws"); cc_cost("cc_mixed_ws", "c1", cur="USD"); cc_cost("cc_mixed_ws", "c2", cur=" eur ")
cc_meter("cc_mixed_no_cost_on_second"); cc_cost("cc_mixed_no_cost_on_second", "c1", cur="USD")
span("cc_mixed_no_cost_on_second", "c2", "x", attrs={"gen_ai.usage.cost.currency": "EUR"})        # fires
cc_meter("cc_both"); cc_cost("cc_both", "c1"); cc_cost("cc_both", "c2", cur="USD"); cc_cost("cc_both", "c3", cur="EUR")
cc_meter("cc_three"); [cc_cost("cc_three", f"c{i}", cur=c) for i, c in enumerate(("USD", "EUR", "JPY"))]
# the meter label sits on a span that carries no cost
span("cc_meter_elsewhere", "other", "invoke_agent", attrs={"trustabl.budget.meter": "money"})
cc_cost("cc_meter_elsewhere", "c1")                                                  # fires
cc_meter("cc_meter_changed", "tokens", sid="m1")                                     # the closest ceiling
span("cc_meter_changed", "m2", "invoke_agent", attrs={"trustabl.budget.meter": "money"})  # was money once
cc_cost("cc_meter_changed", "c1")                                                    # fires

cc_meter("cc_ok"); cc_cost("cc_ok", "c1", cur="USD"); cc_cost("cc_ok", "c2", cur="USD")        # silent
cc_meter("cc_ok_case"); [cc_cost("cc_ok_case", f"c{i}", cur=c) for i, c in enumerate(("USD", "usd", " USD "))]
cc_meter("cc_ok_one"); cc_cost("cc_ok_one", "c1", cur="EUR")                                    # silent
cc_meter("cc_tokens", "tokens"); cc_cost("cc_tokens", "c1")                                     # silent: not money
cc_meter("cc_tool_calls", "tool_calls"); cc_cost("cc_tool_calls", "c1", cur="USD"); cc_cost("cc_tool_calls", "c2", cur="EUR")
span("cc_no_meter", "c1", "chat gpt", attrs={"gen_ai.usage.cost": "0.5"})                       # silent: no meter
span("cc_no_meter", "c2", "chat gpt", attrs={"gen_ai.usage.cost": "0.5", "gen_ai.usage.cost.currency": "EUR"})
cc_meter("cc_no_cost"); span("cc_no_cost", "c1", "chat gpt", attrs={"gen_ai.usage.input_tokens": "10"})  # silent
cc_meter("cc_empty_cost"); cc_cost("cc_empty_cost", "c1", cost="")                              # silent: empty cost
cc_meter("cc_currency_only"); span("cc_currency_only", "c1", "x", attrs={"gen_ai.usage.cost.currency": "USD"})
cc_meter("cc_old"); cc_cost("cc_old", "c1", ago=OLD)
rows[-2]["ago"] = OLD                                                                           # meter span old too
cc_meter("cc_money_here"); cc_cost("cc_money_here", "c1", cur="USD")                            # trace A: money, consistent
cc_meter("cc_tokens_here", "tokens")                                                            # trace B: tokens ...
cc_cost("cc_tokens_here", "c1")                                                                 # ... cost with no currency: silent

CC_WANT = {"cc_missing/missing_currency", "cc_missing_empty/missing_currency",
           "cc_missing_blank/missing_currency", "cc_zero_cost/missing_currency",
           "cc_missing_one_of_two/missing_currency", "cc_missing_many/missing_currency",
           "cc_mixed/mixed_currency", "cc_mixed_ws/mixed_currency",
           "cc_mixed_no_cost_on_second/mixed_currency",
           "cc_both/missing_currency", "cc_both/mixed_currency", "cc_three/mixed_currency",
           "cc_meter_elsewhere/missing_currency", "cc_meter_changed/missing_currency"}
CC_CHECKS = {
    "cc_missing_many/missing_currency": {"spans_without_currency": 3, "currencies": ["USD"]},
    "cc_missing/missing_currency": {"spans_without_currency": 1, "currencies": []},
    "cc_mixed_ws/mixed_currency": {"currencies": ["EUR", "USD"]},
    "cc_three/mixed_currency": {"currencies": ["EUR", "JPY", "USD"]},
    "cc_both/missing_currency": {"spans_without_currency": 1},
    "cc_missing/missing_currency#run": {"run_id": "cc_missing", "agent_ids": ["agent-1"]},
}

CASES = {
    "credential_in_span_attributes": (
        lambda r: f"{r['TraceId']}/{r['location']}/{r['attribute_key']}", A, CA_WANT, CA_CHECKS),
    "cost_currency_inconsistent": (
        lambda r: f"{r['TraceId']}/{r['kind']}", C, CC_WANT, CC_CHECKS),
}

# name, query, text to replace in the query, replacement, expected keys to disappear / appear
VARIANTS = [
    ("credential_in_span_attributes", "600 AS lookback_s", "1 AS lookback_s", "ALL", set()),
    ("credential_in_span_attributes", "['url.full', 'server.address'] AS skip_fields",
     "CAST([], 'Array(String)') AS skip_fields", set(), CA_SKIPPED),
    ("credential_in_span_attributes", "['url.full', 'server.address'] AS skip_fields",
     "['url.full', 'server.address', 'metadata.apiKey', 'http.url'] AS skip_fields",
     {"ca_anthropic/span/metadata.apiKey", "ca_url_other_key/span/http.url"}, set()),
    ("cost_currency_inconsistent", "3600 AS lookback_s", "1 AS lookback_s", "ALL", set()),
]


def run_query(s, sql, keyf, prefix):
    out = s.query(sql, "JSONEachRow").bytes().decode().strip().splitlines()
    by_key = {}
    for line in out:
        r = json.loads(line)
        by_key.setdefault(keyf(r), []).append(r)
    return {k: v for k, v in by_key.items() if k.startswith(prefix)}


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    base = s.query("SELECT toString(now64(9))", "CSV").bytes().decode().strip().strip('"')
    now = f"toDateTime64({q(base)}, 9)"
    for r in rows:
        ev = r["events"]
        ev_ts = "[" + ",".join(f"{now} - toIntervalMillisecond({int(r['ago'] * 1000)})" for _ in ev) + "]"
        ev_nm = "[" + ",".join(q(e[0]) for e in ev) + "]"
        ev_at = "[" + ",".join(m(e[1]) for e in ev) + "]"
        if not ev:
            ev_ts, ev_nm, ev_at = ("CAST([], 'Array(DateTime64(9))')",
                                   "CAST([], 'Array(LowCardinality(String))')",
                                   "CAST([], 'Array(Map(LowCardinality(String), String))')")
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, SpanKind, "
            "SpanAttributes, `Events.Timestamp`, `Events.Name`, `Events.Attributes`) VALUES "
            f"({now} - toIntervalMillisecond({int(r['ago'] * 1000)}), {q(r['trace'])}, {q(r['sid'])}, "
            f"{q(r['parent'])}, {q(r['name'])}, {q(r['kind'])}, {m(r['attrs'])}, {ev_ts}, {ev_nm}, {ev_at})"
        )
    bad = 0
    for name, (keyf, prefix, want, checks) in CASES.items():
        sql = (HERE / f"{name}.sql").read_text()
        by_key = run_query(s, sql, keyf, prefix)
        got = set(by_key)
        problems = []
        if got != want:
            problems.append(f"fired {sorted(got - want)} unexpectedly, missing {sorted(want - got)}")
        for k, cols in checks.items():
            for col, val in cols.items():
                vals = [r.get(col) for r in by_key.get(k.split("#")[0], [])]
                if not any(v == val for v in vals):
                    problems.append(f"{k}.{col} = {vals}, expected {val}")
        if name == "credential_in_span_attributes":
            raw = s.query(sql, "JSONEachRow").bytes().decode()
            for secret in SECRETS + [fill(24), "eyJhbGci"]:
                if secret in raw:
                    problems.append("a row copied part of a credential value")
                    break
            if set(json.loads(next(iter(raw.splitlines()))).keys()) != {
                    "TraceId", "SpanId", "location", "attribute_key", "kind", "rule_id", "severity"}:
                problems.append("unexpected output columns (a value column would leak the credential)")
        bad += bool(problems)
        print(f"{'FAIL' if problems else 'PASS'} {name}: fired {len(got)} of {len(want)} expected"
              + ("" if not problems else "\n  " + "\n  ".join(problems)))
    for name, old, new, gone, added in VARIANTS:
        keyf, prefix, want, _ = CASES[name]
        sql = (HERE / f"{name}.sql").read_text()
        if old not in sql:
            bad += 1
            print(f"FAIL {name} variant: '{old[:40]}' not found in the query")
            continue
        got = set(run_query(s, sql.replace(old, new), keyf, prefix))
        expected = set() if gone == "ALL" else (want - gone) | added
        ok = got == expected
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name} with {new.strip()[:50]!r}: {len(got)} fired"
              + ("" if ok else f"\n  unexpected {sorted(got - expected)}, missing {sorted(expected - got)}"))
    sys.exit(1 if bad else 0)


main()
