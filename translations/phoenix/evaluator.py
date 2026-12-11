"""
trustabl.tool_loop -> Arize Phoenix evaluator.

SPECULATIVE, more so than the Grafana/Langfuse/Datadog packs. The source
memo ("Process metadata, portable rules, and a policy control plane",
30 Aug 2026) gives Phoenix only a one-line description at S5.6: "Phoenix:
evaluator over span attributes." No concrete evaluator shape is given in
the memo -- everything below (the pandas-based structure, function
signature, column-naming assumptions) is this pack's own construction, not
a memo transcription, and has not been run against a real Phoenix
instance.

Phoenix's evaluator mechanism (as this pack understands it, from Phoenix's
public docs, not from the memo) operates on a dataframe of spans -- one row
per span, with span attributes flattened into columns. This is a
deterministic, structural evaluator (matching Trustabl's "process metadata,
not content" stance from memo S4.3) -- it is NOT an LLM-as-judge evaluator,
which is Phoenix's more common eval pattern.

Mapping from rules/tool_loop.yaml:
  when.span                        -> filter spans_df to execute_tool rows
  when.condition.count_same        -> group by (run_id, tool.input_fp)
  when.window (any_5_consecutive_tool_calls_in_run)
                                    -> a sliding window over the whole run in
                                       step_index order (revised 2026-12-10;
                                       it used to read only the run's last 5
                                       calls and so missed a loop the agent
                                       later broke out of). Rebuilt from call
                                       positions, as in the OpenLIT query: three
                                       calls with one fingerprint at positions
                                       p < q < r fit one window when r - p <= 4.
  when.condition.gte               -> threshold parameter
  when.condition.side_effect_not   -> side_effect column filter
"""

from __future__ import annotations

import pandas as pd

RULE_ID = "trustabl.tool_loop"
WINDOW_SIZE = 5     # when.window: any_5_consecutive_tool_calls_in_run
THRESHOLD = 3        # when.condition.gte
EXCLUDED_SIDE_EFFECT = "pure"  # when.condition.side_effect_not


def evaluate_tool_loop(spans_df: pd.DataFrame) -> pd.DataFrame:
    """
    Evaluate the trustabl.tool_loop condition over a Phoenix span dataframe.

    Expects one row per span, with at least these columns (flattened
    attribute names -- adjust to however your Phoenix export actually
    names them):
      - "attributes.gen_ai.operation.name"
      - "attributes.trustabl.run_id"
      - "attributes.trustabl.step_index"
      - "attributes.trustabl.tool.input_fp"
      - "attributes.trustabl.tool.side_effect"
      - "attributes.gen_ai.tool.name"
      - "context.trace_id"   (optional; groups spans that have no run_id)
      - "start_time"         (optional; orders calls with the same step_index)

    Calls are ordered by numeric step_index, then by start_time, as the OpenLIT
    query orders by step_index, then Timestamp. A span with no run_id is not
    dropped: it is grouped with the other spans of its trace (the group key is
    then the trace id), as a run is a trace. Spans with neither run_id nor
    trace id form one group.

    Returns a dataframe of one row per (run, input_fp) group that fired
    the rule: run_id (the trace id for a run without a run_id), input_fp, count
    (calls with that fingerprint in the latest qualifying window), step_index
    (the step_index of the last call of that window), tool_name, rule_id and
    label.
    """
    run, fp, step = (
        "attributes.trustabl.run_id",
        "attributes.trustabl.tool.input_fp",
        "attributes.trustabl.step_index",
    )
    trace, started = "context.trace_id", "start_time"
    tool_spans = spans_df[
        spans_df["attributes.gen_ai.operation.name"] == "execute_tool"
    ].copy()

    tool_spans = tool_spans[
        tool_spans["attributes.trustabl.tool.side_effect"] != EXCLUDED_SIDE_EFFECT
    ]
    tool_spans = tool_spans[tool_spans[fp].notna() & (tool_spans[fp] != "")]

    # A span with no run_id is grouped by its trace instead of being dropped.
    trace_key = tool_spans[trace] if trace in tool_spans else pd.Series("", index=tool_spans.index)
    has_run = tool_spans[run].notna() & (tool_spans[run].astype(str) != "")
    tool_spans["_run"] = tool_spans[run].where(has_run, trace_key).fillna("")

    # Numeric step order, so step 10 comes after step 9; ties by start time, as the SQL does.
    tool_spans["_step"] = pd.to_numeric(tool_spans[step], errors="coerce").fillna(0)
    tool_spans["_time"] = (
        pd.to_datetime(tool_spans[started], errors="coerce", utc=True)
        if started in tool_spans
        else pd.NaT
    )
    tool_spans = tool_spans.sort_values(["_run", "_step", "_time"], kind="stable")

    fired = []
    for run_id, calls in tool_spans.groupby("_run", sort=False):
        calls = calls.reset_index(drop=True)
        n = len(calls)
        for fingerprint, same in calls.groupby(fp):
            pos = list(same.index + 1)  # 1-based positions of this fingerprint's calls
            # a first call i of three calls pos[i], pos[i+1], pos[i+2] that fit in WINDOW_SIZE
            ends = [
                min(n, pos[i] + WINDOW_SIZE - 1)
                for i in range(len(pos) - THRESHOLD + 1)
                if pos[i + THRESHOLD - 1] - pos[i] <= WINDOW_SIZE - 1
            ]
            if not ends:
                continue
            end = max(ends)  # the latest qualifying window ends here
            in_window = [p for p in pos if end - WINDOW_SIZE + 1 <= p <= end]
            fired.append(
                {
                    run: run_id,
                    fp: fingerprint,
                    "count": len(in_window),
                    "step_index": calls.loc[end - 1, step],
                    "tool_name": calls.loc[same.index[0], "attributes.gen_ai.tool.name"],
                }
            )

    out = pd.DataFrame(fired, columns=[run, fp, "count", "step_index", "tool_name"])
    out["rule_id"] = RULE_ID
    out["label"] = True
    return out
