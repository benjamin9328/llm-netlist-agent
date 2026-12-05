"""
selftest_indep.py - Sanity checks for indep.py so the baseline harness cannot
silently false-pass. Run:  python harness/selftest_indep.py
Exits non-zero if any check fails.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import indep  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CASES = os.path.normpath(os.path.join(HERE, "..", "testcases", "cases"))

# --- handwritten micro netlists ---------------------------------------

AND_DIRECT = """
module top(a, b, y);
  input a, b;
  output y;
  wire y;
  and g0(y, a, b);
endmodule
"""

# De Morgan: y = ~(~(a & b))  ==  a & b   (equivalent to AND_DIRECT)
AND_DEMORGAN = """
module top(a, b, y);
  input a, b;
  output y;
  wire y, t;
  nand g0(t, a, b);
  not  g1(y, t);
endmodule
"""

# Wrong: OR instead of AND  (NOT equivalent to AND_DIRECT)
OR_WRONG = """
module top(a, b, y);
  input a, b;
  output y;
  wire y;
  or g0(y, a, b);
endmodule
"""

DFF_DESIGN = """
module top(clk, rst, a, q);
  input clk, rst, a;
  output q;
  wire q, d;
  buf g0(d, a);
  dff g1(.RN(rst), .SN(1'b1), .CK(clk), .D(d), .Q(q));
endmodule
"""

failures = []


def check(label: str, cond: bool, extra: str = "") -> None:
    status = "PASS" if cond else "FAIL"
    print(f"[{status}] {label}" + (f"  -- {extra}" if extra else ""))
    if not cond:
        failures.append(label)


def main() -> int:
    a = indep.parse(AND_DIRECT)
    b = indep.parse(AND_DEMORGAN)
    c = indep.parse(OR_WRONG)

    r_eq = indep.equiv(a, b)
    check("equivalent rewrite recognized as equivalent",
          r_eq.equivalent is True and r_eq.proven, r_eq.detail)

    r_ne = indep.equiv(a, c)
    check("non-equivalent rewrite recognized as NOT equivalent",
          r_ne.equivalent is False, r_ne.detail)

    r_self = indep.equiv(a, indep.parse(AND_DIRECT))
    check("identity is equivalent", r_self.equivalent is True, r_self.detail)

    # DFF boundary modeling
    d = indep.parse(DFF_DESIGN)
    srcs = d.sources()
    outs = d.comb_outputs()
    check("DFF.Q ('q') treated as source", "q" in srcs, f"sources={sorted(srcs)}")
    check("DFF.D net ('d') treated as comb output", "d" in outs, f"outs={sorted(outs)}")
    check("DFF self-equivalence holds", bool(indep.equiv(d, indep.parse(DFF_DESIGN))))

    # real testcases: parse + identity equivalence + structural sanity
    for case in ("test04", "test21"):
        vpath = os.path.join(CASES, case, f"{case}.v")
        if not os.path.exists(vpath):
            check(f"{case}.v present", False, vpath)
            continue
        nl = indep.parse_file(vpath)
        counts = nl.gate_counts()
        pis, pos = nl.port_bits()
        total = sum(v for k, v in counts.items())
        check(f"{case}: parses, gates>0", total > 0,
              f"counts={counts} #PI={len(pis)} #PO={len(pos)}")
        r = indep.equiv(nl, indep.parse_file(vpath))
        check(f"{case}: identical file is equivalent to itself",
              r.equivalent is True, r.detail)

    print()
    if failures:
        print(f"SELFTEST FAILED: {len(failures)} check(s) failed: {failures}")
        return 1
    print("SELFTEST PASSED: all checks green")
    return 0


if __name__ == "__main__":
    sys.exit(main())
