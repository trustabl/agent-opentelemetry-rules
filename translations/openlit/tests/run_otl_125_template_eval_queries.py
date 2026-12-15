#!/usr/bin/env python3
"""Run the two OTL-125 template evaluation queries (template_eval_second_pass and
template_eval_untrusted_template) against synthetic spans: cases that must fire, cases that must
stay silent, and edge cases. Uses chdb (embedded ClickHouse) with OpenLIT's own otel_traces
definition (assets/clickhouse-init.sh at openlit commit 463a1c1b3cd72a94fab4155efe0f28d90d87fe95;
only the TTL clause is left out).

  python3 translations/openlit/tests/run_otl_125_template_eval_queries.py   # needs: chdb
Exit 0 when every case behaves, 1 otherwise.

Each case uses its own trace id, so one table holds all cases and each query is judged on exactly
the traces it must (or must not) report. OpenLIT stores span attributes as strings in
SpanAttributes (Map(String, String)), so render_passes is written here as a string, as OpenLIT
would store the integer the labels SDK writes.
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


def tpl(origin, passes, renderer="task_runner", secrets="false"):
    return {"trustabl.template_eval.input_origin": origin,
            "trustabl.template_eval.render_passes": str(passes),
            "trustabl.template_eval.renderer": renderer,
            "trustabl.template_eval.context_secrets": secrets}


# ---------------- template_eval_second_pass
span("p_fire", "s1", "execute_task", attrs=tpl("operator", 2, renderer="decorator",
                                                secrets="true"))                  # fires
span("p_three", "s1", "execute_task", attrs=tpl("mixed", 3))                      # fires (and rule B)
span("p_ten", "s1", "execute_task", attrs=tpl("operator", 10))                    # fires: compared as a
#   number, not as text ('10' < '2' as strings)
span("p_once", "s1", "execute_task", attrs=tpl("operator", 1))                    # silent
span("p_none", "s1", "execute_task")                                              # silent: unlabelled
span("p_old", "s1", "execute_task", attrs=tpl("operator", 2), ago_s=3 * 86400)    # silent: outside lookback
# render_passes read as the evaluator reads a number: trim spaces, parse as a float, finite only.
span("p_float", "s1", "execute_task", attrs=tpl("operator", "2.0"))               # fires
span("p_space", "s1", "execute_task", attrs=tpl("operator", " 2"))                # fires: trimmed
span("p_lead0", "s1", "execute_task", attrs=tpl("operator", "02"))                # fires
span("p_exp", "s1", "execute_task", attrs=tpl("operator", "2e0"))                 # fires
span("p_tab", "s1", "execute_task", attrs=tpl("operator", "\t2\n"))              # fires: tab and newline trimmed
span("p_neg", "s1", "execute_task", attrs=tpl("operator", "-1"))                  # silent: below 2
span("p_empty", "s1", "execute_task", attrs=tpl("operator", ""))                  # silent: not a number
span("p_word", "s1", "execute_task", attrs=tpl("operator", "two"))                # silent: not a number
span("p_inf", "s1", "execute_task", attrs=tpl("operator", "inf"))                 # silent: not finite
span("p_nan", "s1", "execute_task", attrs=tpl("operator", "nan"))                 # silent: not finite

# ---------------- template_eval_untrusted_template
span("u_model", "s1", "execute_tool", attrs=tpl("model_output", 1, renderer="tool"))  # fires
span("u_runconf", "s1", "execute_task", attrs=tpl("run_conf", 1))                     # fires
span("u_external", "s1", "execute_task", attrs=tpl("external_content", 1,
                                                    secrets="true"))                 # fires
span("u_tool", "s1", "execute_task", attrs=tpl("tool_output", 1, renderer="harness"))  # fires
span("u_mixed", "s1", "execute_task", attrs=tpl("mixed", 3, renderer="decorator"))    # fires (and rule A)
span("u_operator", "s1", "execute_task", attrs=tpl("operator", 2))                    # silent here (fires rule A)
span("u_old", "s1", "execute_task", attrs=tpl("model_output", 1), ago_s=3 * 86400)    # silent: outside lookback

CASES = {
    "template_eval_second_pass": ("TraceId", {"p_fire", "p_three", "p_ten", "u_mixed",
                                              "u_operator", "p_float", "p_space", "p_lead0",
                                              "p_exp", "p_tab"}),
    "template_eval_untrusted_template": ("TraceId", {"u_model", "u_runconf", "u_external", "u_tool",
                                                     "u_mixed", "p_three"}),
}


def full(r):
    return sorted((x["TraceId"], x["input_origin"], x["renderer"], x["context_secrets"],
                   x["render_passes"], x["rule_id"], x["severity"]) for x in r)


def untrusted(r):
    # Rule B's evidence is origin, renderer and context_secrets; it reports no pass count.
    if any("render_passes" in x for x in r):
        return None
    return sorted((x["TraceId"], x["input_origin"], x["renderer"], x["context_secrets"],
                   x["rule_id"], x["severity"]) for x in r)


# Exact rows: one row per span, with every evidence attribute a reviewer needs.
EXACT = {
    "template_eval_second_pass": lambda r: full(r) == sorted([
        (t, o, rd, s, p, "trustabl.template_eval_second_pass", "high") for t, o, rd, s, p in [
            ("p_fire", "operator", "decorator", "true", "2"),
            ("p_three", "mixed", "task_runner", "false", "3"),
            ("p_ten", "operator", "task_runner", "false", "10"),
            ("u_mixed", "mixed", "decorator", "false", "3"),
            ("u_operator", "operator", "task_runner", "false", "2"),
            ("p_float", "operator", "task_runner", "false", "2.0"),
            ("p_space", "operator", "task_runner", "false", " 2"),
            ("p_lead0", "operator", "task_runner", "false", "02"),
            ("p_exp", "operator", "task_runner", "false", "2e0"),
            ("p_tab", "operator", "task_runner", "false", "\t2\n"),
        ]]),
    "template_eval_untrusted_template": lambda r: untrusted(r) == sorted([
        (t, o, rd, s, "trustabl.template_eval_untrusted_template", "high") for t, o, rd, s in [
            ("u_model", "model_output", "tool", "false"),
            ("u_runconf", "run_conf", "task_runner", "false"),
            ("u_external", "external_content", "task_runner", "true"),
            ("u_tool", "tool_output", "harness", "false"),
            ("u_mixed", "mixed", "decorator", "false"),
            ("p_three", "mixed", "task_runner", "false"),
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
        ok = got == want and EXACT[rule](rows_out)
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {rule}: fired {sorted(got)}, expected {sorted(want)}")
        if not ok:
            print("   rows:", rows_out)
    sys.exit(1 if bad else 0)


main()
