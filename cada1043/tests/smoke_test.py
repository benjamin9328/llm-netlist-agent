#!/usr/bin/env python3
"""
smoke_test.py  -  Fast unit checks for the engine (no LLM, no network).

Covers: parser round-trip, structural analysis, functional equivalence, and
the equivalence-preservation of every transformation family.  Run:

    python tests/smoke_test.py
"""
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from netlist import Design, Gate          # noqa: E402
import verilog_reader as vr               # noqa: E402
import verilog_writer as vw               # noqa: E402
import analysis as an                     # noqa: E402
import funceq as fe                       # noqa: E402
import transforms as tr                   # noqa: E402
import tools                              # noqa: E402

CASES = os.path.join(HERE, "..", "..", "testcases", "cases")
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))


def _po_equiv(orig, d, patterns=256, seed=1):
    rng = random.Random(seed)
    mask = (1 << patterns) - 1
    srcs = sorted(set(orig.pi_bits) | {g.out for g in orig.gates.values() if g.is_dff})
    assign = {s: rng.getrandbits(patterns) for s in srcs}
    pos = sorted(orig.po_bits)
    vo = fe.simulate(orig, pos, assign, mask)
    vd = fe.simulate(d, pos, assign, mask)
    return all((vo.get(p, 0) & mask) == (vd.get(p, 0) & mask) for p in pos)


def _design():
    """a,b,c PIs; assorted gates."""
    d = Design()
    d.inputs = {"a": (None, None), "b": (None, None), "c": (None, None)}
    d.outputs = {"y": (None, None), "z": (None, None)}

    def g(t, n, o, ins):
        gg = Gate(t, n); gg.out = o; gg.fanin = ins; d.gates[n] = gg
    g("xor", "g1", "w1", ["a", "b"])
    g("xnor", "g2", "w2", ["b", "c"])
    g("and", "g3", "w3", ["w1", "w2"])
    g("or", "g4", "y", ["w3", "a"])
    g("not", "g5", "z", ["w3"])
    d.rebuild_index()
    return d


def _design_with_dff_fanout():
    """a drives comb logic and DFF pins; DFF.Q drives next-cycle logic."""
    d = Design()
    d.inputs = {"a": (None, None), "b": (None, None)}
    d.outputs = {"y": (None, None)}
    d.wires = {"t": (None, None), "q0": (None, None), "q1": (None, None)}

    g0 = Gate("and", "g0"); g0.out = "t"; g0.fanin = ["a", "b"]
    r0 = Gate("dff", "r0"); r0.out = "q0"; r0.fanin = ["t"]
    r0.ck, r0.rn, r0.sn = "a", "1'b1", "1'b1"
    r1 = Gate("dff", "r1"); r1.out = "q1"; r1.fanin = ["b"]
    r1.ck, r1.rn, r1.sn = "a", "1'b1", "1'b1"
    g_after = Gate("or", "g_after"); g_after.out = "y"; g_after.fanin = ["q0", "q1"]
    for g in (g0, r0, r1, g_after):
        d.gates[g.name] = g
    d.rebuild_index()
    return d


def check(name, cond):
    print(("  PASS " if cond else "  FAIL ") + name)
    assert cond, name


def test_unit():
    print("[unit] engine primitives")
    d = _design()
    check("fanin cone of y has 4 gates", len(an.fanin_cone_gates(d, "y")) == 4)
    check("cone depth of y == 3", an.cone_depth(d, "y") == 3)
    check("fanout of a == 2 (g1,g4)", an.fanout_count(d, "a") == 2)
    check("path a->y exists", an.path_exists(d, "a", "y"))
    check("a->z avoiding w3 does not exist",
          not an.path_exists(d, "a", "z", {"w3"}, set()))
    check("y depends on c", fe.depends_on(d, "y", "c"))
    fd = _design_with_dff_fanout()
    reachable = an.fanout_cone_gates(fd, "a")
    check("fanout cone includes DFF endpoints",
          {"g0", "r0", "r1"}.issubset(reachable))
    check("fanout cone does not cross DFF.Q", "g_after" not in reachable)
    check("logic cone of DFF.Q is downstream comb only",
          an.directed_cone_gates(fd, "q0") == {"g_after"})
    check("explicit fanout cone of DFF.Q still works",
          an.fanout_cone_gates(fd, "q0") == {"g_after"})
    # XOR/XNOR decompositions preserve function
    for fn in (lambda x: tr.decompose_xor_to_nand(x),
               lambda x: tr.decompose_xnor_to_nor(x),
               lambda x: tr.remap_to_basis(x, "and_not"),
               lambda x: tr.remap_to_basis(x, "nor_not"),
               lambda x: tr.remap_to_basis(x, "nand_not")):
        d2 = _design(); o = d2.clone(); fn(d2)
        check("transform keeps function", _po_equiv(o, d2))


def test_public():
    if not os.path.isdir(CASES):
        print("[public] skipped (no testcases dir)")
        return
    print("[public] parser round-trip + transform equivalence (sample)")
    ctx = tools.Context(work_dir=REPO,
                        search_roots=[REPO, os.path.join(REPO, "testcase"),
                                      os.path.join(REPO, "testcases"), "."])
    ctx.case_name = "test37"
    resolved = ctx.resolve_input("testcase/test37/test37.v")
    expected = os.path.join(CASES, "test37", "test37.v")
    check("prompt testcase/ path resolves to local testcases/cases",
          os.path.normcase(os.path.abspath(resolved or "")) ==
          os.path.normcase(os.path.abspath(expected)))
    for t in ("test01", "test27", "test33", "test40"):
        p = os.path.join(CASES, t, t + ".v")
        if not os.path.isfile(p):
            continue
        d = vr.parse_file(p)
        d2 = vr.parse_text(vw.write_text(d))
        check(t + " round-trip gate counts",
              d.gate_type_counts() == d2.gate_type_counts())


if __name__ == "__main__":
    test_unit()
    test_public()
    print("\nAll smoke tests passed.")
