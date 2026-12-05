#!/usr/bin/env python3
"""
test_stage_b.py  -  Regression tests for the Stage-B correctness hardening:

  * the universal transaction gate rolls back a transform that breaks
    combinational equivalence (and raises ToolError);
  * funceq.design_equivalent distinguishes equal vs differing designs around
    PI/PO/DFF boundaries (and survives boundary-net renaming);
  * merge_duplicates preserves equivalence and never commits a false merge.

Run:  python tests/test_stage_b.py   (exits non-zero on any failure)
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from netlist import Design, Gate            # noqa: E402
import funceq as fe                         # noqa: E402
import transforms as tr                     # noqa: E402
import tools                                # noqa: E402

failures = []


def check(label, cond, extra=""):
    print("[{}] {}{}".format("PASS" if cond else "FAIL", label,
                             "  -- " + extra if extra else ""))
    if not cond:
        failures.append(label)


def _scalar(names):
    return {n: (None, None) for n in names}


def _design_and():
    """y = a & b ; plus a duplicate AND feeding a DFF.D, and a registered Q."""
    d = Design()
    d.inputs = _scalar(["a", "b"])
    d.outputs = _scalar(["y"])
    d.wires = _scalar(["t", "q", "dn"])
    g0 = Gate("and", "g0"); g0.out = "y"; g0.fanin = ["a", "b"]
    g1 = Gate("and", "g1"); g1.out = "t"; g1.fanin = ["a", "b"]   # duplicate of g0
    gd = Gate("and", "g2"); gd.out = "dn"; gd.fanin = ["t", "q"]  # D logic uses t
    ff = Gate("dff", "g3"); ff.out = "q"; ff.fanin = ["dn"]
    ff.ck, ff.rn, ff.sn = "a", "1'b1", "1'b1"
    for g in (g0, g1, gd, ff):
        d.gates[g.name] = g
    d.rebuild_index()
    return d


def test_design_equivalent_basic():
    d = _design_and()
    same = d.clone()
    r = fe.design_equivalent(d, same)
    check("design_equivalent: identity is equal", r.status == "equal", r.detail)

    broken = d.clone()
    broken.gates["g0"].fanin = ["a", "a"]   # y = a&a = a  (was a&b) -> differs
    broken.mark_dirty(); broken.ensure_index()
    r2 = fe.design_equivalent(d, broken)
    check("design_equivalent: broken PO detected as differ",
          r2.status == "differ", r2.detail)

    # rename the DFF.D boundary net but keep function -> must stay 'equal'
    renamed = d.clone()
    tr.rename_net(renamed, "dn", "dn_renamed")
    r3 = fe.design_equivalent(d, renamed)
    check("design_equivalent: DFF.D rename stays equal (instance match)",
          r3.status == "equal", r3.detail)


def test_transaction_rollback():
    d = _design_and()
    ctx = tools.Context()
    ctx.design = d
    ctx.original = d.clone()
    before = d.clone()

    def _breaker(a, c):
        g = c.design.gates["g0"]
        g.fanin = ["a", "1'b0"]            # y becomes constant 0 -> not equivalent
        c.design.mark_dirty(); c.design.ensure_index()
        return "deliberately broke the design"

    tools._TOOLS["__breaker"] = _breaker
    tools._MUTATING_TOOLS.add("__breaker")
    raised = False
    try:
        tools.dispatch("__breaker", {}, ctx)
    except tools.ToolError:
        raised = True
    finally:
        tools._TOOLS.pop("__breaker", None)
        tools._MUTATING_TOOLS.discard("__breaker")

    check("transaction gate raises ToolError on a breaking transform", raised)
    check("transaction gate rolled back to an equivalent design",
          fe.design_equivalent(before, ctx.design).status == "equal")
    check("rolled-back design still computes y = a & b",
          ctx.design.gates["g0"].fanin == ["a", "b"])


def test_merge_preserves_equivalence():
    d = _design_and()
    before = d.clone()
    n = tr.merge_duplicates(d, functional=True)
    check("merge_duplicates merged the true duplicate (g0/g1)", n >= 1,
          "merged={}".format(n))
    check("merge_duplicates preserved equivalence",
          fe.design_equivalent(before, d).status == "equal")


def main():
    test_design_equivalent_basic()
    test_transaction_rollback()
    test_merge_preserves_equivalence()
    print()
    if failures:
        print("STAGE-B TESTS FAILED: {}".format(failures))
        return 1
    print("STAGE-B TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
