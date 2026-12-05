#!/usr/bin/env python3
"""
test_dff_enable_hold.py - enable/hold detection follows Q&A A46/A47/A69.1.

A47 fixes the one structure that counts:

    D = (EN & DATA) | (!EN & Q)

and A46 says the decision must come from the Boolean function, not from a gate
pattern.  Feeding Q back into D is only a NECESSARY condition: a toggle
(D = Q ^ x) and an inverting hold (D = (EN & DATA) | (!EN & !Q)) both read Q
yet hold nothing, and the old structural test counted them.

Solving A47 for the Q-cofactors gives !EN = D|Q=0 & !D|Q=1 and DATA = D|Q=0,
which exist exactly when D is positive unate in Q, so that is what these tests
pin down.

Run:  python tests/test_dff_enable_hold.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)
os.environ.setdefault("CADA_NO_SLANG", "1")

import funceq as fe                        # noqa: E402
from netlist import Design, Gate           # noqa: E402


def base_design():
    """PIs en/data/x, one DFF whose Q is a primary output."""
    d = Design()
    d.module = "top"
    d.port_order = ["clk", "en", "data", "x", "q"]
    d.inputs = {n: (None, None) for n in ("clk", "en", "data", "x")}
    d.outputs = {"q": (None, None)}
    ff = Gate("dff", "ff0")
    ff.out, ff.ck, ff.rn, ff.sn = "q", "clk", "1'b1", "1'b1"
    ff.fanin = ["d"]
    d.gates["ff0"] = ff
    return d, ff


def add(d, gtype, name, out, ins):
    g = Gate(gtype, name)
    g.out, g.fanin = out, list(ins)
    d.gates[name] = g
    return g


def enable_hold():
    """D = (en & data) | (!en & q)  - the structure A47 accepts."""
    d, ff = base_design()
    add(d, "and", "g1", "t1", ["en", "data"])
    add(d, "not", "g2", "enb", ["en"])
    add(d, "and", "g3", "t2", ["enb", "q"])
    add(d, "or", "g4", "d", ["t1", "t2"])
    d.rebuild_index()
    return d, ff


def toggle():
    """D = q ^ x  - reads Q, holds nothing."""
    d, ff = base_design()
    add(d, "xor", "g1", "d", ["q", "x"])
    d.rebuild_index()
    return d, ff


def inverting_hold():
    """D = (en & data) | (!en & !q)  - reads Q but is negative unate in it."""
    d, ff = base_design()
    add(d, "and", "g1", "t1", ["en", "data"])
    add(d, "not", "g2", "enb", ["en"])
    add(d, "not", "g3", "qb", ["q"])
    add(d, "and", "g4", "t2", ["enb", "qb"])
    add(d, "or", "g5", "d", ["t1", "t2"])
    d.rebuild_index()
    return d, ff


def plain_load():
    """D = x  - no Q dependence at all."""
    d, ff = base_design()
    add(d, "buf", "g1", "d", ["x"])
    d.rebuild_index()
    return d, ff


def nand_enable_hold():
    """Same function as enable_hold(), built from NAND/NOT only (A46: the
    implementation style must not change the verdict)."""
    d, ff = base_design()
    add(d, "not", "g1", "enb", ["en"])
    add(d, "nand", "g2", "n1", ["en", "data"])
    add(d, "nand", "g3", "n2", ["enb", "q"])
    add(d, "nand", "g4", "d", ["n1", "n2"])       # NAND of two NANDs = OR
    d.rebuild_index()
    return d, ff


def constant_hold():
    """D = q  - always holds; depends on Q and is positive unate, so it is the
    EN = 0 corner of A47's form and must count."""
    d, ff = base_design()
    add(d, "buf", "g1", "d", ["q"])
    d.rebuild_index()
    return d, ff


CASES = [
    ("enable_hold        D=(en&data)|(!en&q)", enable_hold, True),
    ("nand_enable_hold   same function, NAND", nand_enable_hold, True),
    ("constant_hold      D=q", constant_hold, True),
    ("toggle             D=q^x", toggle, False),
    ("inverting_hold     D=(en&data)|(!en&!q)", inverting_hold, False),
    ("plain_load         D=x", plain_load, False),
]


def main():
    fails = []
    for label, build, want in CASES:
        d, ff = build()
        got = fe.dff_has_enable(d, ff)
        mark = "ok " if got == want else "BAD"
        print("  %s %-42s expected=%-5s got=%s" % (mark, label, want, got))
        if got != want:
            fails.append(label)
    print("dff enable/hold: %s" % ("FAIL" if fails else "PASS"))
    for f in fails:
        print("  FAILED: %s" % f)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
