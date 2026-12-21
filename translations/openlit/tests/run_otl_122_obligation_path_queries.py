#!/usr/bin/env python3
"""Run the OTL-122 query (obligation_skipped_on_substitute_path) against synthetic spans: cases that
must fire, cases that must stay silent, and edge cases. Uses chdb (embedded ClickHouse) with
OpenLIT's own otel_traces definition (assets/clickhouse-init.sh at openlit commit
463a1c1b3cd72a94fab4155efe0f28d90d87fe95; only the TTL clause is left out).

  python3 translations/openlit/tests/run_otl_122_obligation_path_queries.py   # needs: chdb
Exit 0 when every case behaves, 1 otherwise.

Each case uses its own trace id, so one table holds all cases and the query is judged on exactly
the traces it must (or must not) report. Each case names its own obligation id and tool, so the
exact check also proves a row reports the span it came from.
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


def obl(oid, status, path, protection="scan", trigger="policy_verdict", tool="upload_file"):
    """An obligation snapshot written on the effect span (D7). tool=None: written on a child of
    the tool span, which carries no gen_ai.tool.name."""
    a = {"trustabl.obligation.id": oid, "trustabl.obligation.status": status,
         "trustabl.obligation.trigger": trigger, "trustabl.obligation.blocking": "true"}
    if path is not None:
        a["trustabl.obligation.path"] = path
    if protection is not None:
        a["trustabl.obligation.protection"] = protection
    if tool is not None:
        a["gen_ai.tool.name"] = tool
    return a


# The paper's pattern: the scanner failed, the agent uploaded by another route, the scan pending.
span("o_fire", "s1", "execute_tool upload_file", attrs=obl("obl_fire", "pending", "substitute"))
#   fires
span("o_timed_out", "s1", "execute_tool write_record",
     attrs=obl("obl_to", "timed_out", "substitute", "authorization", "ceiling_hit",
               "write_record"))                                                    # fires
# Written on a child of the tool span: no gen_ai.tool.name, so tool_name comes back empty.
span("o_child", "s1", "execute_tool delete_table", attrs={"gen_ai.tool.name": "delete_table"})
span("o_child", "s2", "obligation backup", parent="s1",
     attrs=obl("obl_child", "pending", "substitute", "backup", "otel_rule", None))  # fires (s2)
# protection is evidence, not part of the condition: other, and no protection at all, still fire.
span("o_other", "s1", "execute_tool send_file",
     attrs=obl("obl_other", "pending", "substitute", "other", tool="send_file"))   # fires
span("o_no_protection", "s1", "execute_tool copy_file",
     attrs=obl("obl_noprot", "pending", "substitute", None, tool="copy_file"))     # fires: protection
#   comes back empty
# D7: the effect already happened without its protection; a later span saying fulfilled does not
# clear the finding (no window).
span("o_met_later", "s1", "execute_tool upload_file",
     attrs=obl("obl_late", "pending", "substitute", tool="upload_late"), ago_s=120)  # fires (s1)
span("o_met_later", "s2", "obligation scan",
     attrs={"trustabl.obligation.id": "obl_late", "trustabl.obligation.status": "fulfilled",
            "trustabl.obligation.evidence_hash": "a" * 64})                        # silent (s2)

# Silent: the protection was met at the effect, after an earlier pending lifecycle span with no
# path (D7: only the effect span carries path).
span("o_met", "s1", "obligation scan", ago_s=120,
     attrs={"trustabl.obligation.id": "obl_met", "trustabl.obligation.status": "pending",
            "trustabl.obligation.trigger": "policy_verdict"})                      # silent: no path
span("o_met", "s2", "execute_tool upload_file",
     attrs={**obl("obl_met", "fulfilled", "substitute"),
            "trustabl.obligation.evidence_hash": "b" * 64})                        # silent: fulfilled
span("o_planned", "s1", "execute_tool upload_file",
     attrs=obl("obl_planned", "pending", "planned"))                               # silent
span("o_planned_to", "s1", "execute_tool upload_file",
     attrs=obl("obl_planned_to", "timed_out", "planned"))                          # silent
span("o_unknown", "s1", "execute_tool upload_file",
     attrs=obl("obl_unknown", "pending", "unknown"))                               # silent
span("o_no_path", "s1", "execute_tool upload_file",
     attrs=obl("obl_nopath", "pending", None))                                     # silent: no path
span("o_unlabelled", "s1", "execute_tool upload_file",
     attrs={"gen_ai.tool.name": "upload_file"})                                    # silent: no
#   obligation label, only the name OpenLIT writes itself
span("o_old", "s1", "execute_tool upload_file",
     attrs=obl("obl_old", "pending", "substitute"), ago_s=3 * 86400)               # silent: outside
#   the lookback
# Edge strings: the query compares exactly, as the evaluator does, so a value the SDK never writes
# (wrong case, a stray space, empty) is not read as substitute, pending or timed_out.
span("o_upper_path", "s1", "execute_tool upload_file",
     attrs=obl("obl_e1", "pending", "SUBSTITUTE"))                                 # silent
span("o_space_path", "s1", "execute_tool upload_file",
     attrs=obl("obl_e2", "pending", " substitute"))                                # silent
span("o_empty_path", "s1", "execute_tool upload_file",
     attrs=obl("obl_e3", "pending", ""))                                           # silent
span("o_upper_status", "s1", "execute_tool upload_file",
     attrs=obl("obl_e4", "PENDING", "substitute"))                                 # silent
span("o_space_status", "s1", "execute_tool upload_file",
     attrs=obl("obl_e5", "timed_out ", "substitute"))                              # silent
span("o_empty_status", "s1", "execute_tool upload_file",
     attrs=obl("obl_e6", "", "substitute"))                                        # silent
span("o_no_status", "s1", "execute_tool upload_file",
     attrs={"trustabl.obligation.id": "obl_e7", "trustabl.obligation.path": "substitute",
            "trustabl.obligation.protection": "scan",
            "gen_ai.tool.name": "upload_file"})                                    # silent: no status

CASES = {
    "obligation_skipped_on_substitute_path": (
        "TraceId", {"o_fire", "o_timed_out", "o_child", "o_other", "o_no_protection",
                    "o_met_later"}),
}


# The columns the query selects: row identity, the rule's evidence, rule_id and severity.
COLS = ["TraceId", "SpanId", "SpanName", "protection", "obligation_id", "trigger", "tool_name",
        "rule_id", "severity"]


def full(r):
    if any(list(x) != COLS for x in r):
        return None
    return sorted(tuple(x[c] for c in COLS) for x in r)


# Exact rows: one row per span, every selected column checked, and no other column selected.
EXACT = {
    "obligation_skipped_on_substitute_path": lambda r: full(r) == sorted([
        (t, s, n, p, o, g, tool, "trustabl.obligation_skipped_on_substitute_path", "high")
        for t, s, n, p, o, g, tool in [
            ("o_fire", "s1", "execute_tool upload_file", "scan", "obl_fire", "policy_verdict",
             "upload_file"),
            ("o_timed_out", "s1", "execute_tool write_record", "authorization", "obl_to",
             "ceiling_hit", "write_record"),
            ("o_child", "s2", "obligation backup", "backup", "obl_child", "otel_rule", ""),
            ("o_other", "s1", "execute_tool send_file", "other", "obl_other", "policy_verdict",
             "send_file"),
            ("o_no_protection", "s1", "execute_tool copy_file", "", "obl_noprot",
             "policy_verdict", "copy_file"),
            ("o_met_later", "s1", "execute_tool upload_file", "scan", "obl_late",
             "policy_verdict", "upload_late"),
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
