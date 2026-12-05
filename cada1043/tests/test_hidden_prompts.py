#!/usr/bin/env python3
"""
test_hidden_prompts.py - Synthetic hidden-style request-loop regressions.

These tests create small Verilog fixtures under the local testcases/cases
layout, then ask prompts using the contest-style testcase/ path.  The goal is
to exercise routing, path resolution, current design state, deterministic EDA
semantics, and output writing together without touching official public cases.
"""
import os
import shutil
import sys
import tempfile
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

from agent import Agent                  # noqa: E402
from tools import Context                # noqa: E402


BOUNDARY_NETLIST = r"""
module top(clk, rst, a, b, c, y, qout, po_short, deep_out, forced0, renamed_out);
  input clk, rst, a, b, c;
  output y, qout, po_short, deep_out, forced0, renamed_out;
  wire clk, rst, a, b, c;
  wire y, qout, po_short, deep_out, forced0, renamed_out;
  wire n1, q0, n2, qterm, d1, d2, d3, old_wire;

  and g0(n1, a, b);
  dff r0(.RN(rst), .SN(1'b1), .CK(clk), .D(n1), .Q(q0));

  or g1(n2, q0, a);
  not g2(y, n2);
  dff rterm(.RN(rst), .SN(q0), .CK(clk), .D(a), .Q(qterm));

  dff riso(.RN(rst), .SN(1'b1), .CK(clk), .D(b), .Q(qout));
  buf gpo(po_short, a);

  and gd1(d1, a, b);
  or gd2(d2, d1, c);
  nand gd3(d3, d2, b);
  dff rdeep(.RN(rst), .SN(1'b1), .CK(clk), .D(d3), .Q(deep_out));

  and gforced0(forced0, q0, 1'b0);
  xor gren(old_wire, a, b);
  buf gout_rename(renamed_out, old_wire);
endmodule
"""


FANOUT_TIE_NETLIST = r"""
module top(a, b, c, y0, y1, y2, qb1);
  input a, b, c;
  output y0, y1, y2, qb1;
  wire a, b, c;
  wire y0, y1, y2, qb1;

  and ga0(y0, a, c);
  or ga1(y1, a, b);
  nand gb0(y2, b, c);
  dff rb1(.RN(1'b1), .SN(1'b1), .CK(b), .D(a), .Q(qb1));
endmodule
"""


def _make_agent(case: str, verilog: str):
    tmp = tempfile.mkdtemp(prefix="hidden_prompt_")
    tdir = os.path.join(tmp, "testcases", "cases", case)
    os.makedirs(tdir, exist_ok=True)
    with open(os.path.join(tdir, case + ".v"), "w", encoding="utf-8") as fh:
        fh.write(textwrap.dedent(verilog).strip() + "\n")
    roots = [tmp, os.path.join(tmp, "testcase"),
             os.path.join(tmp, "testcases"),
             os.path.join(tmp, "testcases", "cases"), "."]
    ctx = Context(work_dir=tmp, search_roots=roots)
    return tmp, Agent(ctx, llm=None, mode="router_only")


def _expect(ans: str, *needles: str):
    missing = [s for s in needles if s not in ans]
    if missing:
        raise AssertionError("missing {} in answer:\n{}".format(missing, ans))


def _ask(ag: Agent, request: str, *needles: str) -> str:
    ans = ag.handle(request)
    _expect(ans, *needles)
    return ans


def test_boundary_case():
    tmp, ag = _make_agent("hidden01", BOUNDARY_NETLIST)
    try:
        _ask(ag, "This is the beginning of a new testcase. The case name is hidden01.",
             'Initialized testcase "hidden01"')
        _ask(ag, "Please load the design from the file hidden01.v located in the directory testcase/hidden01/.",
             "Loaded gate-level Verilog", "14 gate")

        _ask(ag, "Give me a breakdown of the gates by type.",
             "Total gates: 14", "AND=3", "DFF=4")
        _ask(ag, "Find every gate in the fan-out cone of q0.",
             "reaches 4 gates", "g1 (or)", "g2 (not)", "rterm (dff)", "gforced0 (and)")
        # Both nets come straight off a flip-flop, so their combinational cone
        # is empty -- but Q&A A94 item 3 answers this exact wording directly:
        # "when X itself is a DFF.Q output, should the answer be 1 (the DFF
        # itself, consistent with A74), or 0 (empty cone per Q21/A65)?" ->
        # "Yes, same convention -- answer is 1, not 0."  These rows read 0
        # until 2026-08-27.
        _ask(ag, "How many gates are in the logic cone of q0?",
             "contains 1 gates")
        _ask(ag, "How many gates are in the logic cone of output qout?",
             "contains 1 gates")

        _ask(ag, "What is the maximum combinational depth in the entire design?",
             "3 gate levels", "flip-flop rdeep.D")
        _ask(ag, "What is the maximum combinational depth from any primary input to any primary output?",
             "2 gate levels")

        _ask(ag, "Is signal q0 always 0 regardless of all inputs?",
             "No - q0 is not constant")
        _ask(ag, "Is output forced0 always 0 regardless of all inputs?",
             "Yes - output forced0 is always 0")

        _ask(ag, "Rename wire old_wire to renamed_wire. Ensure functional equivalence is preserved.",
             'Renamed signal "old_wire" to "renamed_wire"', "updated 2 reference")
        _ask(ag, "Which gates are connected to net renamed_wire?",
             "gout_rename (buf)")
        _ask(ag, "Verify functional equivalence between the current design and the original loaded netlist.",
             "Yes - the current design is functionally equivalent")
        _ask(ag, "Please write the current design to the output file hidden01_out.v.",
             "Wrote the current design")

        out = os.path.join(tmp, "hidden01_out.v")
        if not os.path.isfile(out):
            raise AssertionError("missing output file " + out)
        txt = open(out, encoding="utf-8").read()
        if "renamed_wire" not in txt or "old_wire" in txt:
            raise AssertionError("rename was not reflected in output netlist")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_fanout_tie_case():
    tmp, ag = _make_agent("hidden02", FANOUT_TIE_NETLIST)
    try:
        _ask(ag, "This is the beginning of a new testcase. The case name is hidden02.",
             'Initialized testcase "hidden02"')
        _ask(ag, "Load the netlist hidden02.v from the directory testcase/hidden02/.",
             "Loaded gate-level Verilog", "4 gate")
        _ask(ag, "Which input pin ends up driving the most gates?",
             "Primary inputs a, b are tied", "each driving 3 loads")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    tests = [test_boundary_case, test_fanout_tie_case]
    for fn in tests:
        fn()
        print("[PASS]", fn.__name__)
    print("\nHidden-style prompt regressions passed.")


if __name__ == "__main__":
    main()
