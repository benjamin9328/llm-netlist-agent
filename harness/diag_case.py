"""
diag_case.py - Deep-dive a single testcase to confirm whether an equiv=NO /
review verdict is a real functional break or a checker artifact.

Runs the agent (router_only) on one case, keeps the produced <case>_out.v, then:
  * reports DFF instance-set delta and PI/PO delta;
  * for each DFF matched by instance name, finds the FIRST whose D-input is not
    an identical function of (PI, all DFF.Q), and prints a concrete counterexample
    input assignment plus both D-cones (gate lists) for inspection.

Usage:  python harness/diag_case.py test30
"""

from __future__ import annotations

import os
import random
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import indep  # noqa: E402
import validate_baseline as vb  # noqa: E402


def _cone_gates(nl: indep.Netlist, root: str, limit: int = 40):
    nl._index()
    seen, order, stack = set(), [], [root]
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        gi = nl.driver.get(n)
        if gi is not None:
            g = nl.gates[gi]
            order.append(f"{g.name}: {g.gtype}({g.out} <= {', '.join(g.ins)})")
            stack.extend(g.ins)
    return order[:limit]


def main(case: str) -> int:
    case_dir = os.path.join(vb.CASES_DIR, case)
    scratch = tempfile.mkdtemp(prefix=f"diag_{case}_")
    out_v = os.path.join(scratch, f"{case}_out.v")
    try:
        vb._stage(case, scratch)
        rc, out, err, secs, to = vb._run_agent(scratch, os.path.join(case_dir, "prompt.txt"), 600)
        orig = indep.parse_file(os.path.join(case_dir, f"{case}.v"))
        if not os.path.exists(out_v):
            print(f"{case}: no out.v produced (rc={rc}, timeout={to})")
            return 1
        mod = indep.parse_file(out_v)
        try:
            os.makedirs(vb.RESULTS_DIR, exist_ok=True)
            shutil.copy(out_v, os.path.join(vb.RESULTS_DIR, f"{case}_out.v"))
            print(f"(kept output netlist at {os.path.join(vb.RESULTS_DIR, case + '_out.v')})")
        except Exception:
            pass
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    pis_a, pis_b = set(indep._expand(orig.inputs)), set(indep._expand(mod.inputs))
    pos_a, pos_b = set(indep._expand(orig.outputs)), set(indep._expand(mod.outputs))
    na, nb = {d.name for d in orig.dffs}, {d.name for d in mod.dffs}
    print(f"{case}: PI {len(pis_a)}->{len(pis_b)} (delta {sorted(pis_a ^ pis_b)[:6]})")
    print(f"{case}: PO {len(pos_a)}->{len(pos_b)} (delta {sorted(pos_a ^ pos_b)[:6]})")
    print(f"{case}: DFF {len(na)}->{len(nb)} removed={sorted(na - nb)[:6]} added={sorted(nb - na)[:6]}")
    print(f"{case}: gates orig={orig.gate_counts()}")
    print(f"{case}: gates out ={mod.gate_counts()}")

    r = indep.equiv(orig, mod)
    print(f"{case}: equiv verdict = {r.equivalent} ({r.detail})")
    if r.equivalent is not False:
        return 0

    common = sorted(na & nb)
    a_by = {d.name: d for d in orig.dffs}
    b_by = {d.name: d for d in mod.dffs}
    pis = sorted(pis_a & pis_b)
    rng = random.Random(7)
    W = 256
    mask = (1 << W) - 1
    patterns = {("pi", n): rng.getrandbits(W) for n in pis}
    for nm in common:
        patterns[("q", nm)] = rng.getrandbits(W)
    flo = ((orig.free_inputs() - pis_a - {d.q for d in orig.dffs}) |
           (mod.free_inputs() - pis_b - {d.q for d in mod.dffs}))
    for n in flo:
        patterns[("fl", n)] = rng.getrandbits(W)

    def asg(by, nl):
        a = {n: patterns[("pi", n)] for n in pis}
        for nm in common:
            a[by[nm].q] = patterns[("q", nm)]
        for n in (nl.free_inputs() - set(indep._expand(nl.inputs)) - {d.q for d in nl.dffs}):
            a[n] = patterns.get(("fl", n), 0)
        return a

    va = indep._simulate(orig, asg(a_by, orig), mask)
    vb2 = indep._simulate(mod, asg(b_by, mod), mask)
    for nm in common:
        da, db = a_by[nm].d, b_by[nm].d
        pa, pb = va.get(da, 0), vb2.get(db, 0)
        if pa != pb:
            x = pa ^ pb
            idx = (x & -x).bit_length() - 1
            print(f"\n*** MISMATCH at DFF {nm}: orig D={da!r} out D={db!r}")
            print(f"    differ on random vector bit {idx}: orig={(pa >> idx) & 1} out={(pb >> idx) & 1}")
            print("    orig D-cone:")
            for ln in _cone_gates(orig, da):
                print("      " + ln)
            print("    out  D-cone:")
            for ln in _cone_gates(mod, db):
                print("      " + ln)
            break
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "test30"))
