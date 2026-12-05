#!/usr/bin/env python3
"""
crosscheck_analysis.py  -  Independent cross-validation of the engine's
structural-analysis answers (Tier 2-A).

For every public testcase we compute each recomputable quantity TWICE:
  * with the cada1043 engine (cada1043/src/analysis.py), and
  * with harness/indep.py (a wholly independent parser + algorithms),
then compare.  A mismatch is a real engine bug (no reference answers exist, so
this is our only correctness signal for these families).

Covered: gate-type counts, #PI/#PO, per-PO fanin-cone gate count, per-PO cone
depth, overall max combinational depth, per-PI fanout, and a sample PI->PO path
count.  Runs pure-Python (no abc needed):

    python harness/crosscheck_analysis.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.normpath(os.path.join(HERE, "..", "cada1043", "src"))
CASES = os.path.normpath(os.path.join(HERE, "..", "testcases", "cases"))
sys.path.insert(0, HERE)
sys.path.insert(0, SRC)

import indep                       # noqa: E402
import verilog_reader as vr        # noqa: E402
import analysis as an              # noqa: E402

mismatches = []      # (case, what, engine, indep)
checks = 0


def cmp(case, what, eng, ind):
    global checks
    checks += 1
    if eng != ind:
        mismatches.append((case, what, eng, ind))


def run_case(case):
    vp = os.path.join(CASES, case, case + ".v")
    d = vr.parse_file(vp)
    d.ensure_index()
    nl = indep.parse_file(vp)

    # 1) gate-type counts + total
    ec = d.gate_type_counts()
    ic = nl.gate_counts()
    for t in set(ec) | set(ic):
        cmp(case, "count[%s]" % t, ec.get(t, 0), ic.get(t, 0))
    cmp(case, "total_gates", sum(ec.values()), sum(ic.values()))

    # 2) #PI / #PO (bit sets)
    epi, epo = set(d.pi_bits), set(d.po_bits)
    ipi, ipo = set(indep._expand(nl.inputs)), set(indep._expand(nl.outputs))
    cmp(case, "PI_bits", sorted(epi), sorted(ipi))
    cmp(case, "PO_bits", sorted(epo), sorted(ipo))

    common_po = sorted(epo & ipo)
    common_pi = sorted(epi & ipi)

    # 3) per-PO fanin-cone gate count + cone depth
    for po in common_po:
        cmp(case, "cone_gates(%s)" % po,
            len(an.fanin_cone_gates(d, po)), nl.fanin_cone_gate_count(po))
        cmp(case, "cone_depth(%s)" % po, an.cone_depth(d, po), nl.comb_depth(po))

    # 4) overall max combinational depth (PO side)
    eng_md = max((an.cone_depth(d, po) for po in epo), default=0)
    ind_md = max((nl.comb_depth(po) for po in ipo), default=0)
    cmp(case, "max_depth_over_POs", eng_md, ind_md)

    # 5) per-PI fanout (immediate sink-pin count) + transitive fan-out cone
    for pi in common_pi:
        cmp(case, "fanout(%s)" % pi, an.fanout_count(d, pi), nl.fanout(pi))
        cmp(case, "fanout_cone(%s)" % pi,
            len(an.fanout_cone_gates(d, pi)), nl.fanout_cone_gate_count(pi))

    # 6) sample PI->PO path count (first PI, first PO)
    if common_pi and common_po:
        s, t = common_pi[0], common_po[0]
        eng_n = an.enumerate_paths(d, s, t, limit=0)[0]
        ind_n = nl.path_count(s, t)
        cmp(case, "path_count(%s->%s)" % (s, t), eng_n, ind_n)


def main():
    cases = sorted(c for c in os.listdir(CASES)
                   if c.startswith("test") and c[4:].isdigit())
    for c in cases:
        try:
            run_case(c)
            print("[done] %s" % c, flush=True)
        except Exception as e:
            mismatches.append((c, "EXCEPTION", repr(e), ""))
            print("[ERR ] %s: %s" % (c, e), flush=True)

    print("\n=== %d checks, %d mismatches ===" % (checks, len(mismatches)))
    for case, what, eng, ind in mismatches[:60]:
        es, is_ = str(eng), str(ind)
        if len(es) > 60:
            es = es[:57] + "..."
        if len(is_) > 60:
            is_ = is_[:57] + "..."
        print("  %-8s %-26s engine=%s  indep=%s" % (case, what, es, is_))
    return 1 if mismatches else 0


if __name__ == "__main__":
    sys.exit(main())
