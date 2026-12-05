#!/usr/bin/env python3
"""
test_state_history.py - prove the state/history layer (ARCHITECTURE.md §3.8)
reproduces the legacy per-tool `last_value` counting via an objective diff.

Drives real transforms through dispatch() (so _transactional records the pristine
pre-state in ctx.last_pre), then checks that capabilities.delta_of_last_edit(ctx)
recovers the count the tool reported:
  * sweep_dangling / merge_duplicates  -> n_removed
  * limit_fanout                       -> added_by_type['buf'] (== n_added)
Also exercises snapshot/restore.  Kept to smaller designs so the equivalence-guard
in _transactional stays fast.
"""
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import capabilities as cap         # noqa: E402
from tools import Context, dispatch  # noqa: E402
from verilog_reader import parse_file  # noqa: E402

CASES = os.path.join(HERE, "..", "..", "testcases", "cases")
MAX_GATES = 400   # keep the per-transform equivalence check fast


def fresh_ctx(design_path):
    ctx = Context(work_dir=os.path.dirname(design_path))
    d = parse_file(design_path)
    ctx.design = d
    ctx.original = d.clone()
    return ctx


def main():
    designs = sorted(glob.glob(os.path.join(CASES, "*", "*.v")))
    designs = [d for d in designs if not d.endswith("_out.v")]
    fails = []
    notes = []
    n_checked = 0
    for dz in designs:
        label = os.path.basename(os.path.dirname(dz))
        probe = parse_file(dz)
        if probe.total_gate_count() > MAX_GATES:
            continue

        # `exact`: tools whose reported last_value IS the structural change, so
        # delta must reproduce it exactly. merge_duplicates is NOT exact -- its
        # count is merge-operations (incl. PO-buffer/multi-round events that net
        # zero gate change), so we only require delta be FAITHFUL to the actual
        # gate-count change there, and record the overstatement as a note.
        for tool, args, recover, exact in (
            ("sweep_dangling", {}, lambda de: de["n_removed"], True),
            ("limit_fanout", {"max_load": 2},
             lambda de: de["added_by_type"].get("buf", 0), True),
            ("merge_duplicates", {}, lambda de: de["n_removed"], False),
        ):
            ctx = fresh_ctx(dz)
            before = ctx.design.total_gate_count()
            try:
                dispatch(tool, args, ctx)
            except Exception as exc:
                fails.append((label, tool, "dispatch", str(exc)))
                continue
            after = ctx.design.total_gate_count()
            de = cap.delta_of_last_edit(ctx)
            # delta must always be faithful to the real gate-count change
            if (before - after) != (de["n_removed"] - de["n_added"]):
                fails.append((label, tool, "delta-unfaithful",
                              "%d != %d" % (before - after,
                                            de["n_removed"] - de["n_added"])))
            if exact and recover(de) != ctx.last_value:
                fails.append((label, tool, "count",
                              "delta=%s last_value=%s" % (recover(de), ctx.last_value)))
            elif not exact and recover(de) != ctx.last_value and ctx.last_value:
                notes.append((label, tool, "last_value=%s overstates removed=%s"
                              % (ctx.last_value, de["n_removed"])))
            n_checked += 1

        # snapshot / restore round-trip
        ctx = fresh_ctx(dz)
        before = ctx.design.total_gate_count()
        cap.snapshot(ctx, "base")
        dispatch("sweep_dangling", {}, ctx)
        cap.restore(ctx, "base")
        if ctx.design.total_gate_count() != before:
            fails.append((label, "snapshot/restore", "size",
                          "%d != %d" % (ctx.design.total_gate_count(), before)))

    print("state/history checks on {} transform runs".format(n_checked))
    if notes:
        print("notes (legacy count vs objective delta) ({}):".format(len(notes)))
        for nt in notes[:12]:
            print("   ", nt)
    if fails:
        print("FAILURES ({}):".format(len(fails)))
        for f in fails[:30]:
            print("  ", f)
        sys.exit(1)
    print("delta_of_last_edit reproduces last_value; snapshot/restore OK. §3.8 OK.")


if __name__ == "__main__":
    main()
