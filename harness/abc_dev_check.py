#!/usr/bin/env python3
"""
abc_dev_check.py  -  Dev-only validation of the ABC integration (abc_io).

ABC is a Linux binary, so run this under WSL/Linux python3 with CADA_ABC
pointing at an abc binary, e.g.:

    CADA_ABC=$HOME/abc/abc python3 harness/abc_dev_check.py

Checks: (1) ABC can read the combinational view of a DFF design; (2) abc_cec
returns True for identical designs and False for a deliberately broken one;
(3) funceq.design_equivalent reports a PROVEN verdict when abc is present.
Exits non-zero on failure.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.normpath(os.path.join(HERE, "..", "cada1043", "src"))
CASES = os.path.normpath(os.path.join(HERE, "..", "testcases", "cases"))
sys.path.insert(0, SRC)

import verilog_reader as vr      # noqa: E402
import funceq as fe              # noqa: E402
import abc_io                    # noqa: E402

failures = []


def check(label, cond, extra=""):
    print("[{}] {}{}".format("PASS" if cond else "FAIL", label,
                             "  -- " + extra if extra else ""))
    if not cond:
        failures.append(label)


def vpath(case):
    return os.path.join(CASES, case, case + ".v")


def main():
    abc = abc_io._abc_path()
    print("abc binary:", abc)
    if abc is None:
        print("NO abc found (set CADA_ABC). Skipping abc checks.")
        return 0

    case = "test21"   # has 55 DFFs, constant pins, bit-select Q
    d = vr.parse_file(vpath(case))

    # 1) ABC reads the combinational view (DFFs expanded to __q/__d ports)
    f = os.path.join(tempfile.mkdtemp(prefix="cada_dev_"), "cv.v")
    abc_io.write_comb_view(d, f)
    r = subprocess.run([abc, "-q", "read_verilog {}; print_stats".format(f)],
                       capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    check("ABC reads combinational view of " + case,
          "i/o" in out and "failed" not in out.lower(), out[:140])

    # 2) cec identity vs broken
    check("abc_cec(identity) == True",
          abc_io.abc_cec(d, vr.parse_file(vpath(case))) is True)

    broken = vr.parse_file(vpath(case))
    for g in broken.gates.values():
        if not g.is_dff and len(g.fanin) == 2 and g.fanin[0] != g.fanin[1]:
            g.fanin = [g.fanin[0], g.fanin[0]]   # change a real gate's function
            break
    broken.mark_dirty(); broken.ensure_index()
    check("abc_cec(broken) == False",
          abc_io.abc_cec(d, broken) is False)

    # 3) design_equivalent is now PROVEN via abc
    v = fe.design_equivalent(d, vr.parse_file(vpath(case)))
    check("design_equivalent proven via abc", v.status == "equal" and v.proven,
          "{} proven={} {}".format(v.status, v.proven, v.detail[:60]))

    # 4) abc_optimize splice preserves equivalence and (hopefully) cuts depth
    import optimize as opt
    for oc in ("test04", "test27", "test21"):
        orig = vr.parse_file(vpath(oc))
        work = vr.parse_file(vpath(oc))
        before = opt.cost_depth(work)
        rep = opt.optimize(work, metric="depth")
        eq = fe.design_equivalent(orig, work)
        after = opt.cost_depth(work)
        check("{}: optimize keeps equivalence".format(oc), eq.status != "differ",
              "{} depth {}->{} reverted={}".format(eq.status, before, after, rep["reverted"]))

    # 5) Tier 1: signal equivalence + functional-constant via abc (SAT proofs)
    eqd = vr.parse_text("module top(a,b,y1,y2); input a,b; output y1,y2; "
                        "wire y1,y2,t1,t2,t3; and g0(y1,a,b); not g1(t1,a); "
                        "not g2(t2,b); or g3(t3,t1,t2); not g4(y2,t3); endmodule")
    check("abc_equiv: De Morgan pair equivalent", abc_io.abc_equiv(eqd, "y1", "y2") is True)
    ned = vr.parse_text("module top(a,b,y1,y2); input a,b; output y1,y2; "
                        "wire y1,y2; and g0(y1,a,b); or g1(y2,a,b); endmodule")
    check("abc_equiv: AND vs OR not equivalent", abc_io.abc_equiv(ned, "y1", "y2") is False)
    c0 = vr.parse_text("module top(a,z); input a; output z; wire z,na; "
                       "not g0(na,a); and g1(z,a,na); endmodule")
    check("abc_const: a&~a is const 0", abc_io.abc_const(c0, "z") == 0)
    cd = vr.parse_text("module top(a,z); input a; output z; wire z; buf g0(z,a); endmodule")
    check("abc_const: buffer of input is input-dependent", abc_io.abc_const(cd, "z") == "dep")

    # integration on a real large-support pair -> now PROVEN via abc
    d19 = vr.parse_file(vpath("test19"))
    v = fe.equivalent(d19, "n296", "n269")
    cross = abc_io.abc_equiv(d19, "n296", "n269")
    check("test19 n296 vs n269: funceq proven & agrees with abc",
          v.proven and (v.equal == (cross is True)),
          "equal={} proven={} abc={}".format(v.equal, v.proven, cross))

    print()
    if failures:
        print("ABC DEV CHECK FAILED:", failures)
        return 1
    print("ABC DEV CHECK PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
