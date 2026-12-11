#!/usr/bin/env python3
"""Tests for evaluator.py (trustabl.tool_loop over a Phoenix span dataframe).

  pip install pandas
  python3 translations/phoenix/test_evaluator.py

Exit 0 when every case behaves, 1 otherwise. Synthetic dataframes only; not run against a real
Phoenix export. The cases mirror the OpenLIT query's (whole-run sliding window, ties by start time).
"""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evaluator import evaluate_tool_loop  # noqa: E402

RUN = "attributes.trustabl.run_id"
FP = "attributes.trustabl.tool.input_fp"
STEP = "attributes.trustabl.step_index"
RUN_OUT = RUN


def call(run, step, fp, t=None, trace=None, op="execute_tool", side="write", tool="fetch"):
    return {
        "attributes.gen_ai.operation.name": op,
        RUN: run,
        STEP: step,
        FP: fp,
        "attributes.trustabl.tool.side_effect": side,
        "attributes.gen_ai.tool.name": tool,
        "context.trace_id": trace if trace is not None else (run or "no-trace"),
        "start_time": pd.Timestamp("2026-12-11T10:00:00Z") + pd.Timedelta(seconds=t if t is not None else step),
    }


def df(*rows):
    return pd.DataFrame(list(rows))


def seq(run, fps, **kw):
    """One call per fingerprint in the list, step_index 1..n."""
    return [call(run, i + 1, fp, **kw) for i, fp in enumerate(fps)]


results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f"  {detail}"))


def fired(frame):
    out = evaluate_tool_loop(frame)
    return out, {(r[RUN_OUT], r[FP]) for _, r in out.iterrows()}


# --- fires
out, f = fired(df(*seq("r1", ["A", "A", "A"])))
check("three in a row fire", f == {("r1", "A")})
row = out.iloc[0]
check("row fields", row["count"] == 3 and row["step_index"] == 3 and row["tool_name"] == "fetch"
      and row["rule_id"] == "trustabl.tool_loop" and bool(row["label"]), str(row.to_dict()))

out, f = fired(df(*seq("r1", ["A", "x", "A", "y", "A"])))
check("positions 1,3,5 fit one window", f == {("r1", "A")})

out, f = fired(df(*seq("r1", ["A", "A", "A"] + [f"o{i}" for i in range(5)])))
check("loop the agent broke out of still fires", f == {("r1", "A")})
check("its step_index is the last call of the latest qualifying window", out.iloc[0]["step_index"] == 5,
      str(out.iloc[0]["step_index"]))

out, f = fired(df(*seq("r1", ["x", "A", "A", "A", "x"])))
check("count and step_index of the window", out.iloc[0]["count"] == 3 and out.iloc[0]["step_index"] == 5)

out, f = fired(df(*seq("r1", ["A", "A", "A", "A"])))
check("four in a row: count 4 in the latest window", out.iloc[0]["count"] == 4 and out.iloc[0]["step_index"] == 4)

out, f = fired(df(*seq("r1", ["A", "A"]), *seq("r1", ["B"] * 3)[:0], call("r1", 3, "B"), call("r1", 4, "B"),
                  call("r1", 5, "B")))
check("two fingerprints are judged apart", f == {("r1", "B")})

# --- silent
_, f = fired(df(*seq("r1", ["A", "x", "A", "y", "z", "A"])))
check("positions 1,3,6 do not fit 5 calls", f == set())
_, f = fired(df(*seq("r1", ["A", "A"])))
check("two calls are below the threshold", f == set())
_, f = fired(df(*seq("r1", ["A"] * 3, side="pure")))
check("pure calls are not counted", f == set())
_, f = fired(df(*seq("r1", ["A"] * 3, op="chat")))
check("non execute_tool spans are ignored", f == set())
_, f = fired(df(*seq("r1", [None, None, None])))
check("calls with no fingerprint are ignored", f == set())
_, f = fired(df(*seq("r1", ["", "", ""])))
check("calls with an empty fingerprint are ignored", f == set())
_, f = fired(df(call("r1", 1, "A"), call("r2", 1, "A"), call("r1", 2, "A"), call("r2", 2, "x")))
check("runs are judged apart", f == set())
_, f = fired(df(*seq("r1", ["A", "A", "A"], side=None)[:0], call("r1", 1, "A", side=None),
                call("r1", 2, "A", side=None), call("r1", 3, "A", side=None)))
check("a missing side_effect is not pure", f == {("r1", "A")})

# --- ordering
# step_index arrives as text in some exports: "10" must sort after "9", not after "1"
rows = [call("r1", str(s), "A" if s in (8, 9, 10) else f"o{s}", t=s) for s in range(1, 11)]
out, f = fired(df(*rows))
check("step 10 sorts after step 9 (numeric, not text order)", f == {("r1", "A")}, str(f))
check("... and step_index is that of the last call", out.iloc[0]["step_index"] == "10")
rows = [call("r1", str(s), "A" if s in (1, 9, 10) else f"o{s}", t=s) for s in range(1, 11)]
_, f = fired(df(*rows))
check("steps 1, 9, 10 are far apart in the numeric order", f == set(), str(f))

# ties by start time: same step_index, row order differs from time order
tie = df(
    call("r1", 1, "A", t=10), call("r1", 1, "X1", t=1), call("r1", 1, "X2", t=2),
    call("r1", 1, "X3", t=3), call("r1", 1, "A", t=11), call("r1", 1, "A", t=12),
)
out, f = fired(tie)
check("ties on step_index are ordered by start_time", f == {("r1", "A")}, str(f))
check("... and the window ends at the last call", out.iloc[0]["step_index"] == 1)
tie_silent = df(
    call("r1", 1, "A", t=1), call("r1", 1, "A", t=2), call("r1", 1, "X1", t=3),
    call("r1", 1, "X2", t=4), call("r1", 1, "X3", t=5), call("r1", 1, "A", t=6),
)
_, f = fired(tie_silent)
check("start_time order can also keep a loop out of one window", f == set(), str(f))
no_time = tie.drop(columns=["start_time"])
out, _ = fired(no_time)
check("no start_time column: still runs (row order breaks ties)", len(out) == 0)

# --- spans with no run_id
rows = [call(None, i + 1, "A", trace="t1") for i in range(3)]
out, f = fired(df(*rows))
check("no run_id: grouped by trace, not dropped", f == {("t1", "A")}, str(f))
rows = [call(None, 1, "A", trace="t1"), call(None, 2, "A", trace="t1"),
        call(None, 1, "A", trace="t2"), call(None, 2, "A", trace="t2")]
_, f = fired(df(*rows))
check("no run_id: two traces are not merged", f == set(), str(f))
rows = [call("", i + 1, "A", trace="t3") for i in range(3)]
_, f = fired(df(*rows))
check("empty run_id is treated as missing", f == {("t3", "A")}, str(f))
rows = [call("r1", 1, "A", trace="t1"), call(None, 2, "A", trace="t1"), call(None, 3, "A", trace="t1")]
_, f = fired(df(*rows))
check("a run_id span and a no-run_id span of a trace are separate groups", f == set(), str(f))
no_trace = df(*[call(None, i + 1, "A") for i in range(3)]).drop(columns=["context.trace_id"])
_, f = fired(no_trace)
check("no run_id and no trace id column: one shared group, no error", f == {("", "A")}, str(f))

# --- empty
out = evaluate_tool_loop(df(*seq("r1", ["A"], op="chat")))
check("nothing to judge gives an empty frame with the columns",
      out.empty and {"count", "step_index", "tool_name", "rule_id", "label"} <= set(out.columns))

sys.exit(0 if all(results) else 1)
