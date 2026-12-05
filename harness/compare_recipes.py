#!/usr/bin/env python3
"""
compare_recipes.py - measure the multi-fidelity recipe search vs the single
default ABC flow (BORROW-3 validation).  Needs a real abc binary; run on
WSL/TSRI, e.g.:

    CADA_ABC=$HOME/abc/abc CADA_NO_SLANG=1 \
        python3 harness/compare_recipes.py

For each design and metric it reports:
    base   = cost of the original design
    single = cost after abc_optimize(recipe=None)         (old single flow)
    multi  = best cost over the recipe list                (the search)
Only equivalence-preserving candidates count (a non-equivalent abc result is
discarded, exactly as optimize() would).  Lower is better.
"""
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "cada1043", "src"))

import abc_io                       # noqa: E402
import analysis as an               # noqa: E402
import funceq as fe                 # noqa: E402
import optimize as opt              # noqa: E402
from verilog_reader import parse_file  # noqa: E402

CASES = os.path.join(ROOT, "testcases", "cases")


def cost(d, metric):
    return (an.max_comb_depth_full(d) if metric == "depth"
            else d.total_gate_count())


def try_recipe(orig, metric, recipe):
    """Return the equiv-preserving cost after one abc recipe, or None."""
    cand = orig.clone()
    try:
        abc_io.abc_optimize(cand, metric=metric, recipe=recipe)
    except Exception:
        return None
    if fe.design_equivalent(orig, cand).status != "equal":
        return None
    return cost(cand, metric)


def main():
    if not abc_io.abc_available():
        print("no abc binary -- set CADA_ABC to the abc path")
        return 2
    designs = sorted(glob.glob(os.path.join(CASES, "*", "*.v")))
    designs = [d for d in designs if not d.endswith("_out.v")]

    metric = "depth"
    recipes = opt._DEPTH_RECIPES
    print("metric=%s | recipes=%d | abc=%s\n" % (
        metric, len(recipes), abc_io._abc_path()))
    print("%-8s %6s %7s %7s   %s" % ("case", "base", "single", "multi", "winner"))
    wins = ties = 0
    tot_single = tot_multi = tot_base = 0
    for dz in designs:
        d = parse_file(dz)
        n = sum(1 for g in d.gates.values() if not g.is_dff)
        if not (30 < n < 4000):           # skip trivial / very large (time)
            continue
        label = os.path.basename(os.path.dirname(dz))
        base = cost(d, metric)
        single = try_recipe(d, metric, None)
        single = base if single is None else min(single, base)
        best, winner = single, "single"
        for r in recipes:
            c = try_recipe(d, metric, r)
            if c is not None and c < best:
                best, winner = c, "+".join(r)[:24]
        tot_base += base
        tot_single += single
        tot_multi += best
        if best < single:
            wins += 1
        elif best == single:
            ties += 1
        print("%-8s %6d %7d %7d   %s" % (label, base, single, best, winner))
    print("\nmulti beat single on %d designs (%d ties)." % (wins, ties))
    print("total depth -- base %d -> single %d -> multi %d  (multi saves %d vs single)"
          % (tot_base, tot_single, tot_multi, tot_single - tot_multi))
    return 0


if __name__ == "__main__":
    sys.exit(main())
