#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression for the AND/OR/NOT basis.

A prompt that names three gates -- "ensure the cone of X contains only AND, OR
and NOT gates" -- states a wider basis than any two-gate family.  Released case
test35 asks exactly that, and reading it as `and_not` made the optimizer reject
its own starting point: the previous request had already left the cone in
AND/OR/NOT, so an and_not reading marked the baseline invalid, no candidate
could satisfy it, and the depth came back unchanged (35 -> 35 with real ABC).

This checks the two halves of the fix that do not need ABC:

  1. the router reads the three-gate list as a constraint, and still reads the
     two-gate families the way it always did;
  2. the new rewrite templates put a design into {AND, OR, NOT} and preserve
     its function.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import analysis as an          # noqa: E402
import funceq                  # noqa: E402
import optimize as opt         # noqa: E402
import router                  # noqa: E402
import tools                   # noqa: E402
import transforms as tr        # noqa: E402
import verilog_reader as vr    # noqa: E402

FAILED = []


def check(name, cond, extra=""):
    print("[{}] {}{}".format("PASS" if cond else "FAIL", name,
                             "  " + extra if extra and not cond else ""))
    if not cond:
        FAILED.append(name)


# --------------------------------------------------------------------------
# 1. routing
# --------------------------------------------------------------------------
def test_router_reads_three_gate_basis():
    got = router.route_with_confidence(
        "Optimize the logic to minimize maximum path depth, ensuring the cone "
        "of n2281 contains only AND, OR, and NOT gates. Make sure nothing "
        "changes functionally. The cost function is the maximum logic depth "
        "of the final design; smaller is better.")
    check("three-gate constraint routes to and_or_not",
          got[0] is not None and got[0][0] == "optimize"
          and got[0][1].get("keep_basis") == "and_or_not", str(got))

    for text, want in (
            ("Reduce critical path depth through logic restructuring, "
             "ensuring the cone of n8[0] maintains only NOR and NOT gates. "
             "Preserve functional equivalence. The cost function is the "
             "maximum logic depth of the final design; smaller is better.",
             "nor_not"),
            ("Minimize the maximum logic depth of the design, ensuring the "
             "netlist remains AND and NOT only. Make sure nothing changes "
             "functionally. The cost function is the maximum logic depth of "
             "the final design; smaller is better.",
             "and_not")):
        got = router.route_with_confidence(text)
        check("two-gate constraint still reads as {}".format(want),
              got[0] is not None and got[0][1].get("keep_basis") == want,
              str(got))

    # The remap PATH must keep asking for a two-gate basis: remap_to_basis is
    # what builds those, and t_remap_basis names them in its answer.
    got = router.route_with_confidence(
        "Reconstruct the entire netlist using only AND and NOT gates while "
        "preserving functional equivalence.")
    check("whole-design remap still routes to a two-gate basis",
          got[0] is not None and got[0][0] == "remap_basis"
          and got[0][1].get("basis") == "and_not", str(got))


# --------------------------------------------------------------------------
# 2. the rewrite itself
# --------------------------------------------------------------------------
SRC = """
module top (a, b, c, d, y0, y1, y2, y3, y4);
  input a, b, c, d;
  output y0, y1, y2, y3, y4;
  wire t0, t1, t2, t3;
  nand g0 (t0, a, b);
  nor  g1 (t1, c, d);
  xor  g2 (t2, a, c);
  xnor g3 (t3, b, d);
  buf  g4 (y0, t0);
  and  g5 (y1, t1, t2);
  or   g6 (y2, t3, t0);
  not  g7 (y3, t1);
  xor  g8 (y4, t2, t3);
endmodule
"""

ALLOWED = {"and", "or", "not"}


def test_rewrite_reaches_the_basis_and_preserves_function():
    before = vr.parse_text(SRC)
    after = vr.parse_text(SRC)
    n = tr.remap_to_basis(after, "and_or_not", prefer_abc=False)
    check("rewrite touched every out-of-basis gate", n == 6, "rewrote " + str(n))

    strays = sorted({g.type for g in after.gates.values()
                     if not g.is_dff and g.type not in ALLOWED})
    check("only AND/OR/NOT remain", not strays, "left: " + str(strays))

    check("optimize agrees the basis holds",
          opt._basis_ok(after, "and_or_not", None))
    check("tools agrees the basis holds",
          tools._basis_ok_for_gates(after, list(after.gates), "and_or_not"))
    check("the stricter and_not basis is correctly NOT satisfied",
          not opt._basis_ok(after, "and_not", None))

    eq = funceq.design_equivalent(before, after)
    check("rewritten design is functionally equivalent",
          eq.equal and eq.proven, str(eq))


def test_cone_scoped_rewrite_leaves_the_rest_alone():
    before = vr.parse_text(SRC)
    after = vr.parse_text(SRC)
    tr.remap_to_basis(after, "and_or_not", cone_net="y2", prefer_abc=False)

    cone = an.fanin_cone_gates(after, "y2")
    strays = sorted({after.gates[g].type for g in cone
                     if g in after.gates and after.gates[g].type not in ALLOWED})
    check("scoped rewrite clears the cone", not strays, "left: " + str(strays))
    check("scoped rewrite satisfies the scoped check",
          opt._basis_ok(after, "and_or_not", "y2"))
    eq = funceq.design_equivalent(before, after)
    check("scoped rewrite keeps the design equivalent",
          eq.equal and eq.proven, str(eq))


def test_remap_answer_never_raises_on_the_new_basis():
    ctx = tools.Context()
    ctx.design = vr.parse_text(SRC)
    msg = tools.t_remap_basis({"basis": "and_or_not"}, ctx)
    check("t_remap_basis names the three-gate basis",
          "AND, OR and NOT" in msg, msg[:120])


if __name__ == "__main__":
    test_router_reads_three_gate_basis()
    test_rewrite_reaches_the_basis_and_preserves_function()
    test_cone_scoped_rewrite_leaves_the_rest_alone()
    test_remap_answer_never_raises_on_the_new_basis()
    print()
    if FAILED:
        print("AND/OR/NOT basis: FAILED -> {}".format(", ".join(FAILED)))
        sys.exit(1)
    print("AND/OR/NOT basis: PASS")
