#!/usr/bin/env python3
"""
measure_opt.py  -  Quantify ABC's depth-optimization benefit.

For each design, run optimize.optimize(metric='depth') twice -- once with ABC
disabled (pure-Python balance) and once with ABC -- and report the resulting
global max logic depth vs the original.  Run under WSL/Linux:

    CADA_ABC=$HOME/abc/abc python3 harness/measure_opt.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.normpath(os.path.join(HERE, "..", "cada1043", "src"))
CASES = os.path.normpath(os.path.join(HERE, "..", "testcases", "cases"))
sys.path.insert(0, SRC)

import verilog_reader as vr      # noqa: E402
import optimize as opt           # noqa: E402
import abc_io                    # noqa: E402
import funceq as fe              # noqa: E402

TARGETS = ["test04", "test22", "test23", "test24", "test27",
           "test28", "test29", "test30"]


def run(case, use_abc):
    d = vr.parse_file(os.path.join(CASES, case, case + ".v"))
    orig = vr.parse_file(os.path.join(CASES, case, case + ".v"))
    before = opt.cost_depth(d)
    saved = abc_io._abc_path
    if not use_abc:
        abc_io._abc_path = lambda: None
    try:
        opt.optimize(d, metric="depth")
    finally:
        abc_io._abc_path = saved
    after = opt.cost_depth(d)
    eq = fe.design_equivalent(orig, d).status
    return before, after, eq


def main():
    print("abc:", abc_io._abc_path())
    print("{:8} {:>6} {:>10} {:>10}  {}".format("case", "orig", "noABC", "ABC", "equiv(ABC)"))
    for c in TARGETS:
        b1, a_no, _ = run(c, False)
        b2, a_abc, eq = run(c, True)
        print("{:8} {:>6} {:>10} {:>10}  {}".format(c, b1, a_no, a_abc, eq))
    return 0


if __name__ == "__main__":
    sys.exit(main())
