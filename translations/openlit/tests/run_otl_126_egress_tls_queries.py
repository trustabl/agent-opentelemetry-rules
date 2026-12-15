#!/usr/bin/env python3
"""Run the two OTL-126 egress TLS queries (egress_tls_retry_unverified and egress_tls_unverified)
against synthetic spans: cases that must fire, cases that must stay silent, and edge cases. Uses
chdb (embedded ClickHouse) with OpenLIT's own otel_traces definition (assets/clickhouse-init.sh at
openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95; only the TTL clause is left out).

  python3 translations/openlit/tests/run_otl_126_egress_tls_queries.py   # needs: chdb
Exit 0 when every case behaves, 1 otherwise.

Each case uses its own trace id, so one table holds all cases and each query is judged on exactly
the traces it must (or must not) report. Each case names its own host and provider, so the exact
checks also prove a row reports the span it came from.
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


def client(host, provider):
    """The standard names an OpenLIT instrumentation writes on a model client span."""
    return {"server.address": host, "gen_ai.provider.name": provider}


def tls(verify, downgrade="none", host="api.example.com", provider="openai"):
    return {"trustabl.egress.tls_verify": verify, "trustabl.egress.tls_downgrade": downgrade,
            **(client(host, provider) if host else {})}


# The nanobot pattern: a verified call failed, the retry turned verification off.
span("d_fire", "s1", "chat gpt-4o", kind="Client",
     attrs=tls("off", "retry_unverified", host="api.openai.com"))                  # A fires, B fires
# The caller marked a plain-HTTP fallback as a retry (a later not_tls is a different URL and is
# not detected by the helper; D3).
span("d_plain_retry", "s2", "chat llama3", kind="Client",
     attrs=tls("not_tls", "retry_unverified", host="fallback.example.com",
               provider="ollama"))                                                  # A fires, B fires
span("d_none_off", "s3", "chat claude", kind="Client",
     attrs=tls("off", host="llm.internal.example", provider="anthropic"))           # B fires, A silent
span("d_plain", "s4", "chat llama3", kind="Client",
     attrs=tls("not_tls", host="localhost", provider="ollama"))                     # B fires, A silent
span("d_off_no_host", "s5", "execute_tool fetch", kind="Client",
     attrs=tls("off", host=None))                                                   # B fires: no host
#   or provider written, so both come back empty
span("d_full", "s6", "chat gpt-4o", kind="Client", attrs=tls("full"))              # both silent
span("d_custom", "s7", "chat gpt-4o", kind="Client",
     attrs=tls("custom_ca", host="gateway.corp.example"))                           # both silent
span("d_unlabelled", "s8", "chat gpt-4o", kind="Client",
     attrs=client("api.openai.com", "openai"))                                      # both silent: no
#   egress TLS label, only the names OpenLIT writes itself
span("d_old_retry", "s9", "chat gpt-4o", kind="Client",
     attrs=tls("off", "retry_unverified"), ago_s=3 * 86400)                         # both silent:
span("d_old_plain", "s10", "chat llama3", kind="Client",
     attrs=tls("not_tls", provider="ollama"), ago_s=3 * 86400)                      # outside lookback
# Edge strings: both queries compare exactly, as the evaluator does, so a value the SDK never
# writes (wrong case, a stray space, empty) is not read as off or retry_unverified.
span("d_upper_off", "s11", "chat gpt-4o", kind="Client",
     attrs=tls("OFF", host="upper.example.com"))                                    # both silent
span("d_space_off", "s12", "chat gpt-4o", kind="Client",
     attrs=tls(" off", host="space.example.com"))                                   # both silent
span("d_empty_verify", "s13", "chat gpt-4o", kind="Client",
     attrs=tls("", host="empty.example.com"))                                       # both silent
span("d_upper_downgrade", "s14", "chat gpt-4o", kind="Client",
     attrs=tls("full", "RETRY_UNVERIFIED", host="upperdg.example.com"))             # both silent
# Written by a producer other than the SDK (the SDK rejects a verified call marked
# retry_unverified): A reads only tls_downgrade, B only tls_verify.
span("d_full_retry", "s15", "chat gpt-4o", kind="Client",
     attrs=tls("full", "retry_unverified", host="fullretry.example.com"))  # A fires, B silent
span("d_retry_no_verify", "s16", "chat gpt-4o", kind="Client",
     attrs={"trustabl.egress.tls_downgrade": "retry_unverified",
            **client("noverify.example.com", "openai")})   # A fires, B silent:
#   no tls_verify written, so A's tls_verify comes back empty

CASES = {
    "egress_tls_retry_unverified": ("TraceId", {"d_fire", "d_plain_retry", "d_full_retry",
                                                "d_retry_no_verify"}),
    "egress_tls_unverified": ("TraceId", {"d_fire", "d_plain_retry", "d_none_off", "d_plain",
                                          "d_off_no_host"}),
}


# The columns each query selects: row identity, the rule's evidence, rule_id and severity.
COLS = ["TraceId", "SpanId", "SpanName", "tls_verify", "server_address", "provider", "rule_id",
        "severity"]


def full(r):
    if any(list(x) != COLS for x in r):
        return None
    return sorted(tuple(x[c] for c in COLS) for x in r)


# Exact rows: one row per span, every selected column checked, and no other column selected.
EXACT = {
    "egress_tls_retry_unverified": lambda r: full(r) == sorted([
        (t, s, n, v, h, p, "trustabl.egress_tls_retry_unverified", "high") for t, s, n, v, h, p in [
            ("d_fire", "s1", "chat gpt-4o", "off", "api.openai.com", "openai"),
            ("d_plain_retry", "s2", "chat llama3", "not_tls", "fallback.example.com", "ollama"),
            ("d_full_retry", "s15", "chat gpt-4o", "full", "fullretry.example.com", "openai"),
            ("d_retry_no_verify", "s16", "chat gpt-4o", "", "noverify.example.com", "openai"),
        ]]),
    "egress_tls_unverified": lambda r: full(r) == sorted([
        (t, s, n, v, h, p, "trustabl.egress_tls_unverified", "medium") for t, s, n, v, h, p in [
            ("d_fire", "s1", "chat gpt-4o", "off", "api.openai.com", "openai"),
            ("d_plain_retry", "s2", "chat llama3", "not_tls", "fallback.example.com", "ollama"),
            ("d_none_off", "s3", "chat claude", "off", "llm.internal.example", "anthropic"),
            ("d_plain", "s4", "chat llama3", "not_tls", "localhost", "ollama"),
            ("d_off_no_host", "s5", "execute_tool fetch", "off", "", ""),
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
