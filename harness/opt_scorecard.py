#!/usr/bin/env python3
"""
opt_scorecard.py - self-test for OPTIMIZATION/transform quality.

Drives every public prompt through the engine in-process (deterministic router,
no LLM) and, for each response that CHANGES the design, records:
  * depth (max combinational depth, incl. DFF.D) before -> after
  * gate count before -> after
  * equivalence to the originally-loaded design (must stay 'equal')
  * the output gate-basis (gate types present -> lets you see NAND/NOT-only etc.)
Lines whose prompt asks to minimise/reduce a cost are tagged [opt] and summed.

Run under an abc environment for the REAL (ABC-optimised) numbers, e.g. WSL:
    CADA_ABC=$HOME/abc/abc CADA_NO_SLANG=1 python3 harness/opt_scorecard.py
Without abc it still runs (pure-Python optimisation), just weaker.
"""
import glob
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "cada1043", "src")
sys.path.insert(0, SRC)

import analysis as an              # noqa: E402
import funceq as fe                # noqa: E402
from agent import Agent            # noqa: E402
from tools import Context          # noqa: E402
from verilog_reader import parse_file  # noqa: E402

CASES = os.path.join(ROOT, "testcases", "cases")
OUT = os.path.join(ROOT, "results", "opt_scorecard.md")
_OPT_RE = re.compile(r"minimi|reduce|optimi|smaller is better|cost function|"
                     r"restructur|depth", re.I)
_FANOUT_RE = re.compile(r"more than .*load|fanout|drives? .*load|loads per", re.I)
_DEPTH_RE = re.compile(r"depth|critical path", re.I)
_GATECOST_RE = re.compile(r"gate count|number of gates", re.I)


def _cost_kind(line: str) -> str:
    """Which cost a question is scored on: 'fanout' (constraint, gates increase by
    design), 'depth', 'gates', or 'other'."""
    if _FANOUT_RE.search(line):
        return "fanout"
    if _DEPTH_RE.search(line):
        return "depth"
    if _GATECOST_RE.search(line):
        return "gates"
    return "other"


def metrics(d):
    d.ensure_index()
    return an.max_comb_depth_full(d), d.total_gate_count()


def basis(d):
    return "".join(sorted({g.type[0].upper() for g in d.gates.values()
                           if not g.is_dff}))


def run_case(case, rows):
    tdir = os.path.join(CASES, case)
    prompt = os.path.join(tdir, "prompt.txt")
    if not os.path.isfile(prompt):
        return
    lines = [ln.strip().lstrip("﻿")
             for ln in open(prompt, encoding="utf-8") if ln.strip()]
    tmp = tempfile.mkdtemp(prefix="opt_" + case + "_")
    for layout in ("testcase", os.path.join("testcases", "cases")):
        shutil.copytree(tdir, os.path.join(tmp, layout, case))
    old = os.getcwd()
    os.chdir(tmp)
    try:
        ag = Agent(Context(work_dir=tmp,
                           search_roots=[tmp, os.path.join(tmp, "testcase"),
                                         os.path.join(tmp, "testcases", "cases")]),
                   llm=None, mode="router_only")
        for ln in lines:
            d = ag.ctx.design
            before = metrics(d) if d is not None else None
            try:
                ag.handle(ln)
            except Exception:
                pass
            d = ag.ctx.design
            if before is None or d is None:
                continue
            after = metrics(d)
            if after == before:
                continue                       # design unchanged: not a transform
            eqv = (fe.design_equivalent(ag.ctx.original, d).status
                   if ag.ctx.original is not None else "n/a")
            rows.append({
                "case": case, "opt": bool(_OPT_RE.search(ln)),
                "depth_b": before[0], "depth_a": after[0],
                "gates_b": before[1], "gates_a": after[1],
                "equiv": eqv, "basis": basis(d), "line": ln[:60],
            })
    finally:
        os.chdir(old)
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    cases = sorted(d for d in os.listdir(CASES)
                   if d.startswith("test") and
                   os.path.isdir(os.path.join(CASES, d)))
    rows = []
    for c in cases:
        run_case(c, rows)

    md = ["# Optimization / Transform Scorecard\n",
          "| case | opt | line | depth | gates | equiv | out basis |",
          "|---|---|---|---|---|---|---|"]
    confirmed = unknown = 0
    depth_red = gate_red = 0
    fanout_q = 0
    for r in rows:
        if r["equiv"] in ("differ", "no"):
            confirmed += 1
        elif r["equiv"] == "unknown":
            unknown += 1
        kind = _cost_kind(r["line"]) if r["opt"] else "other"
        if kind == "depth":
            depth_red += r["depth_b"] - r["depth_a"]
        elif kind == "gates":
            gate_red += r["gates_b"] - r["gates_a"]
        elif kind == "fanout":
            fanout_q += 1
        md.append("| {case} | {o} | {line} | {db}->{da} | {gb}->{ga} | {eq} | {bz} |"
                  .format(case=r["case"], o="Y" if r["opt"] else "",
                          line=r["line"], db=r["depth_b"], da=r["depth_a"],
                          gb=r["gates_b"], ga=r["gates_a"], eq=r["equiv"],
                          bz=r["basis"]))
    md.append("")
    md.append("- design-changing responses: {}".format(len(rows)))
    md.append("- CONFIRMED equivalence breaks (MUST be 0): {}".format(confirmed))
    md.append("- unknown boundary (combinational miter can't align; "
              "validate_baseline confirms these via sequential-equiv): {}"
              .format(unknown))
    md.append("- depth-cost questions: total depth reduced {}".format(depth_red))
    md.append("- gate/area-cost questions: total gates reduced {}".format(gate_red))
    md.append("- fanout-constraint questions: {} (buffers added to meet the cap; "
              "gate count increases by design)".format(fanout_q))
    breaks = confirmed
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write("\n".join(md) + "\n")
    print("\n".join(md[-3:]))
    print("wrote", OUT)
    return 1 if breaks else 0


if __name__ == "__main__":
    sys.exit(main())
