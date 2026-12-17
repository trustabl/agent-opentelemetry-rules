#!/usr/bin/env python3
"""Run the OTL-123 agent handoff query (agent_handoff_latent_unguarded) against synthetic spans:
cases that must fire, cases that must stay silent, and edge cases. Uses chdb (embedded ClickHouse)
with OpenLIT's own otel_traces definition (assets/clickhouse-init.sh at openlit commit
463a1c1b3cd72a94fab4155efe0f28d90d87fe95; only the TTL clause is left out).

  python3 translations/openlit/tests/run_otl_123_agent_handoff_queries.py   # needs: chdb
Exit 0 when every case behaves, 1 otherwise.

Each case uses its own trace id, so one table holds all cases and the query is judged on exactly
the traces it must (or must not) report. The fire cases differ in agent, model and handoff id, so
the exact check also proves a row reports the span it came from.
"""
import json
import sys
from pathlib import Path

from chdb import session

sys.path.insert(0, str(Path(__file__).resolve().parent))
from openlit_schema import DDL  # noqa: E402

HERE = Path(__file__).resolve().parent.parent

rows = []


def q(s):
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


def m(d):
    return "map(" + ",".join(f"{q(k)},{q(v)}" for k, v in (d or {}).items()) + ")"


def span(trace, sid, name, parent="", kind="Internal", attrs=None, ago_s=60):
    rows.append((trace, sid, parent, name, kind, {"service.name": "svc"}, attrs or {}, ago_s))


def handoff(medium, mapper=None, guard=None, handoff_id=None, agent="researcher", model="llama-3.1-8b"):
    a = {"trustabl.agent_handoff.medium": medium, "gen_ai.agent.name": agent, "gen_ai.request.model": model}
    if mapper is not None:
        a["trustabl.agent_handoff.mapper"] = mapper
    if guard is not None:
        a["trustabl.agent_handoff.target_guard"] = guard
    if handoff_id is not None:
        a["trustabl.handoff_id"] = handoff_id
    return a


span("h_kv", "s1", "invoke_agent researcher", attrs=handoff("kv_cache", "none", "none", "ho-1"))      # fires
span("h_hidden", "s2", "invoke_agent writer",
     attrs=handoff("hidden_state", "unpinned", "none", agent="writer", model="qwen2.5-7b"))          # fires: no handoff_id
span("h_other", "s3", "chat llama-3.1-8b", attrs=handoff("other", "pinned", "none", "ho-3"))        # fires: model-call span
span("h_applied", "s4", "invoke_agent researcher", attrs=handoff("kv_cache", "none", "applied", "ho-4"))  # silent
span("h_text", "s5", "invoke_agent researcher", attrs=handoff("text", handoff_id="ho-5"))           # silent
span("h_unlabelled", "s6", "invoke_agent researcher",
     attrs={"gen_ai.agent.name": "researcher", "trustabl.handoff_id": "ho-6"})                      # silent
span("h_old", "s7", "invoke_agent researcher", attrs=handoff("kv_cache", "none", "none"), ago_s=3 * 86400)  # silent
# Edge strings: compared exactly, as the evaluator does.
span("h_upper", "s8", "invoke_agent researcher", attrs=handoff("kv_cache", "none", "NONE"))         # silent
span("h_space", "s9", "invoke_agent researcher", attrs=handoff("kv_cache", "none", " none"))        # silent
span("h_empty", "s10", "invoke_agent researcher", attrs=handoff("kv_cache", "none", ""))           # silent
span("h_upper_medium", "s11", "invoke_agent researcher", attrs=handoff("KV_CACHE", "none", "none"))  # silent
span("h_no_guard", "s12", "invoke_agent researcher", attrs=handoff("hidden_state", "pinned"))       # silent: another
#   producer left target_guard off; the SDK never does

CASES = {"agent_handoff_latent_unguarded": ("TraceId", {"h_kv", "h_hidden", "h_other"})}


# The columns the query selects: row identity, the rule's evidence, rule_id and severity.
COLS = ["TraceId", "SpanId", "SpanName", "medium", "mapper", "handoff_id", "agent_name", "request_model",
        "rule_id", "severity"]


def full(r):
    if any(list(x) != COLS for x in r):
        return None
    return sorted(tuple(x[c] for c in COLS) for x in r)


# Exact rows: one row per span, every selected column checked, and no other column selected.
EXACT = {
    "agent_handoff_latent_unguarded": lambda r: full(r) == sorted([
        (t, s, n, md, mp, h, a, mo, "trustabl.agent_handoff_latent_unguarded", "high")
        for t, s, n, md, mp, h, a, mo in [
            ("h_kv", "s1", "invoke_agent researcher", "kv_cache", "none", "ho-1", "researcher", "llama-3.1-8b"),
            ("h_hidden", "s2", "invoke_agent writer", "hidden_state", "unpinned", "", "writer", "qwen2.5-7b"),
            ("h_other", "s3", "chat llama-3.1-8b", "other", "pinned", "ho-3", "researcher", "llama-3.1-8b"),
        ]]),
}


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    for trace, sid, parent, name, kind, res, attrs, ago in rows:
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, "
            "SpanKind, ServiceName, ResourceAttributes, SpanAttributes) VALUES "
            f"(now64(9) - toIntervalSecond({ago}), {q(trace)}, {q(sid)}, {q(parent)}, {q(name)}, "
            f"{q(kind)}, 'svc', {m(res)}, {m(attrs)})"
        )
    bad = 0
    for rule, (col, want) in CASES.items():
        path = HERE / f"{rule}.sql"
        if not path.is_file():
            bad += 1
            print(f"FAIL {rule}: {path.name} not found")
            continue
        out = s.query(path.read_text(), "JSONEachRow").bytes().decode().strip().splitlines()
        rows_out = [json.loads(line) for line in out]
        got = {r[col] for r in rows_out}
        try:
            exact = EXACT[rule](rows_out)
        except KeyError as e:
            exact = False
            print(f"   missing column {e}")
        ok = got == want and exact
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {rule}: fired {sorted(got)}, expected {sorted(want)}")
        if not ok:
            print("   rows:", rows_out)
    sys.exit(1 if bad else 0)


main()
