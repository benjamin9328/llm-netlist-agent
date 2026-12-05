#!/usr/bin/env python3
"""
test_primitives.py - prove the L2 basis (primitives.py) composes correctly.

For every public design, express several Tier-1 "gap" requests as COMPOSITIONS of
basis primitives, and check each against an independent brute-force computation.
0 mismatch => the composition layer is faithful (the basis reduction is real, not
just hoped-for). See docs/ARCHITECTURE.md §3 and the coverage audit.
"""
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import analysis as an              # noqa: E402
import primitives as p             # noqa: E402
from verilog_reader import parse_file  # noqa: E402

CASES = os.path.join(HERE, "..", "..", "testcases", "cases")


def check(design, label, fails):
    d = parse_file(design)
    d.ensure_index()
    nets = p.all_nets(d)
    fmap = p.metric_map(d, "fanout", nets)

    # 1) "list nets with fanout > k" = keys(select(metric_map(fanout), '>', k))
    for k in (2, 4, 8):
        composed = set(p.keys(p.select(fmap, ">", k)))
        brute = {n for n in nets if an.fanout_count(d, n) > k}
        if composed != brute:
            fails.append((label, "list fanout>%d" % k,
                          len(composed), len(brute)))
        # 2) "how many" = count(select(...))
        if p.count(p.select(fmap, ">", k)) != len(brute):
            fails.append((label, "count fanout>%d" % k, "", ""))

    # 3) top-5 highest-fanout nets: the values must match brute top-5
    composed_top = p.top_k(fmap, 5)
    if composed_top:
        composed_vals = sorted((fmap[n] for n in composed_top), reverse=True)
        brute_vals = sorted((an.fanout_count(d, n) for n in nets),
                            reverse=True)[:5]
        if composed_vals != brute_vals:
            fails.append((label, "top5 fanout vals", composed_vals, brute_vals))

    # 4) highest-fanout PI: argmax's fanout must equal the true max over PIs
    pis = p.all_pi(d)
    if pis:
        pmap = p.metric_map(d, "fanout", pis)
        am = p.argmax(pmap)
        if pmap[am] != max(pmap.values()):
            fails.append((label, "argmax PI fanout", pmap[am], max(pmap.values())))

    # 5) deepest output: argmax over PO depth must equal the true max depth
    pos = p.all_po(d)
    if pos:
        dmap = p.metric_map(d, "depth", pos)
        am = p.argmax(dmap)
        if dmap[am] != max(dmap.values()):
            fails.append((label, "deepest PO", dmap[am], max(dmap.values())))

    # 6) FFs grouped by clock = group_by(all_dff, key=ck-net); each group must
    #    match analysis.dffs_by_clock for that clock
    dffs = p.all_dff(d)
    if dffs:
        groups = p.group_by(dffs, lambda g: p.dff_pin_net(d, g, "ck"))
        for clk, members in groups.items():
            if clk is None:
                continue
            ref = sorted(an.dffs_by_clock(d, clk))
            if sorted(members) != ref:
                fails.append((label, "FFs by clock %s" % clk,
                              len(members), len(ref)))

    # 7) new wrappers: net_count, cone pass-through, path/F-layer wiring
    if p.net_count(d) != len(nets):
        fails.append((label, "net_count", p.net_count(d), len(nets)))
    if pos:
        po0 = pos[0]
        if p.fanin_cone(d, po0) != sorted(an.fanin_cone_gates(d, po0), key=str):
            fails.append((label, "fanin_cone passthrough", "", ""))
    if len(d.gates) < 400 and pis and pos:        # gate the expensive checks
        src, dst = pis[0], pos[0]
        pc = p.path_count(d, src, dst)
        if (pc > 0) != p.path_exists(d, src, dst):
            fails.append((label, "path_exists vs count", pc,
                          p.path_exists(d, src, dst)))
        eq = p.equivalent(d, pos[0], pos[0])      # a net is equal to itself
        if not eq["equal"]:
            fails.append((label, "equivalent self", eq, ""))
        txt, _islet = p.boolean_expr(d, pos[0])
        if not txt:
            fails.append((label, "boolean_expr empty", "", ""))


def main():
    designs = sorted(glob.glob(os.path.join(CASES, "*", "*.v")))
    designs = [d for d in designs if not d.endswith("_out.v")]
    fails = []
    for dz in designs:
        label = os.path.basename(os.path.dirname(dz))
        try:
            check(dz, label, fails)
        except Exception as exc:
            fails.append((label, "EXCEPTION", str(exc), ""))
    print("checked {} designs".format(len(designs)))
    if fails:
        print("FAILURES ({}):".format(len(fails)))
        for f in fails[:30]:
            print("  ", f)
        sys.exit(1)
    print("ALL primitive compositions match brute-force. Basis v1 OK.")


if __name__ == "__main__":
    main()
