#!/usr/bin/env python3
"""Run the write_after_budget_stop OpenLIT query against synthetic spans: cases that must fire,
cases that must stay silent, and edges. Uses chdb (embedded ClickHouse) with OpenLIT's full
`otel_traces` layout (the OpenTelemetry ClickHouse Exporter).

  python3 translations/openlit/tests/run_budget_stop_queries.py   # needs: pip install chdb
Exit 0 when every case behaves, 1 otherwise.

Each trace id is one run. Offsets are seconds BEFORE now (bigger = earlier).
"""
import json
import sys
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

rows = []


def span(trace, name, ago_s, attrs):
    rows.append((trace, name, ago_s, attrs))


def budget(trace, ago_s, response=None, pct=None, agent=None):
    a = {"trustabl.budget.pack_id": "pack1"}
    if response:
        a["trustabl.budget.response"] = response
    if pct is not None:
        a["trustabl.budget.remaining_pct"] = str(pct)
    if agent:
        a["gen_ai.agent.id"] = agent
    span(trace, "budget", ago_s, a)


def tool(trace, ago_s, effect, name="send_payment", agent=None, run=None, op_attr=False):
    a = {"gen_ai.tool.name": name, "trustabl.tool.side_effect": effect}
    if agent:
        a["gen_ai.agent.id"] = agent
    if run:
        a["trustabl.run_id"] = run
    if op_attr:
        a["gen_ai.operation.name"] = "execute_tool"
    span(trace, "execute_tool " + name if not op_attr else "tool_call", ago_s, a)


# fires: write after response=stop
budget("wb_stop", 300, response="stop", agent="ag")
tool("wb_stop", 200, "write", agent="ag", run="r_stop")

# fires: irreversible after stop, operation.name naming
budget("wb_opname", 300, response="stop")
tool("wb_opname", 100, "irreversible", op_attr=True)

# fires: pause_hitl first, then a stop; only the write after the stop counts
budget("wb_pause_then_stop", 400, response="pause_hitl")
tool("wb_pause_then_stop", 300, "write", name="approved")
budget("wb_pause_then_stop", 200, response="stop")
tool("wb_pause_then_stop", 100, "write", name="after_stop")

# fires: pct 0 with a response that is not pause_hitl
budget("wb_pct_alert", 300, response="alert", pct=0)
tool("wb_pct_alert", 100, "write")

# fires: pause_hitl on one span, a later span carries only pct 0 (documented limit)
budget("wb_pause_pct", 400, response="pause_hitl")
budget("wb_pause_pct", 300, pct=0)
tool("wb_pause_pct", 100, "write")

# SILENT: write after pause_hitl (approval is not observable; not covered)
budget("sl_pause", 300, response="pause_hitl")
tool("sl_pause", 100, "irreversible")

# SILENT: pause_hitl with pct 0 on the same span
budget("sl_pause_pct", 300, response="pause_hitl", pct=0)
tool("sl_pause_pct", 100, "write")

# SILENT: pause_hitl, a HITL-required label, then the write
budget("sl_pause_label", 400, response="pause_hitl")
span("sl_pause_label", "attest", 300, {"trustabl.confirmation.hitl": "true"})
tool("sl_pause_label", 100, "write")

# fires: remaining_pct 0 with no response label ("0" must be read as exhausted)
budget("wb_zero", 300, pct=0)
tool("wb_zero", 100, "write")

# fires: negative remaining_pct
budget("wb_neg", 300, pct=-3)
tool("wb_neg", 100, "write")

# fires: two writes, counted once per trace and agent
budget("wb_two", 300, response="stop")
tool("wb_two", 200, "write", name="a")
tool("wb_two", 100, "irreversible", name="b")

# fires: stop repeated; earliest stop span decides (writes between the two stops count)
budget("wb_repeat", 300, response="stop")
tool("wb_repeat", 200, "write")
budget("wb_repeat", 100, response="stop")

# fires: budget span has no agent id, write has one
budget("wb_noagent", 300, response="stop")
tool("wb_noagent", 100, "write", agent="ag")

# SILENT: write BEFORE the stop
tool("sl_before", 300, "write")
budget("sl_before", 200, response="stop")

# SILENT: write after stop but only reads / pure
budget("sl_read", 300, response="stop")
tool("sl_read", 200, "read")
tool("sl_read", 100, "pure")

# SILENT: budget says alert / degrade, not exhausted
budget("sl_alert", 300, response="alert", pct=10)
tool("sl_alert", 200, "write")
budget("sl_degrade", 300, response="degrade", pct=5)
tool("sl_degrade", 200, "irreversible")

# SILENT: remaining_pct above 0, no response
budget("sl_pct", 300, pct=1)
tool("sl_pct", 200, "write")

# SILENT: write in a different trace from the stop
budget("sl_other_a", 300, response="stop")
tool("sl_other_b", 200, "write")

# SILENT: stop and write are different agents
budget("sl_agents", 300, response="stop", agent="ag1")
tool("sl_agents", 200, "write", agent="ag2")

# SILENT: no budget span at all
tool("sl_nobudget", 200, "write")

# SILENT: write after stop is older than the lookback (25 h)
budget("sl_old", 25 * 3600 + 300, response="stop")
tool("sl_old", 25 * 3600 + 200, "write")

# EDGE: write on the same span as the stop signal does not count (same instant)
span("ed_same", "execute_tool x", 200, {"gen_ai.tool.name": "x", "trustabl.tool.side_effect": "write",
                                        "trustabl.budget.response": "stop"})

# EDGE: one write before and one after the stop -> fires once, for the later write only
tool("ed_mixed", 400, "write", name="early")
budget("ed_mixed", 300, response="stop")
tool("ed_mixed", 200, "write", name="late")

# EDGE: non-numeric remaining_pct text must not read as 0
budget("ed_text", 300, pct="n/a")
tool("ed_text", 200, "write")

WRITES = {"wb_stop": 1, "wb_opname": 1, "wb_zero": 1, "wb_neg": 1, "wb_two": 2, "wb_repeat": 1,
          "wb_noagent": 1, "ed_mixed": 1, "wb_pause_then_stop": 1, "wb_pct_alert": 1,
          "wb_pause_pct": 1}
FIRE = set(WRITES)


def main():
    s = session.Session()
    s.query("CREATE DATABASE otel")
    s.query(DDL)
    for i, (trace, name, ago, attrs) in enumerate(rows):
        m = "map(" + ",".join(f"'{k}','{v}'" for k, v in attrs.items()) + ")"
        s.query(
            "INSERT INTO otel.otel_traces (Timestamp, TraceId, SpanId, ParentSpanId, SpanName, "
            f"SpanAttributes) VALUES (now64(9) - toIntervalSecond({ago}), '{trace}', 's{i}', '', "
            f"'{name}', {m})"
        )
    sql = (HERE / "write_after_budget_stop.sql").read_text()
    out = s.query(sql, "JSONEachRow").bytes().decode().strip().splitlines()
    res = [json.loads(line) for line in out]
    got = {r["trace_id"] for r in res}
    counts = {r["trace_id"]: int(r["writes_after_stop"]) for r in res}
    ok = got == FIRE and counts == WRITES and len(res) == len(FIRE)
    print(f"{'PASS' if ok else 'FAIL'} write_after_budget_stop: fired {sorted(got)}, "
          f"expected {sorted(FIRE)}")
    if not ok:
        print("   rows:", res)
    sys.exit(0 if ok else 1)


main()
