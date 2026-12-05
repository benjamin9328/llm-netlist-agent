#!/usr/bin/env python3
"""
diagnose_andnot_macros.py - compare exact AND/NOT macro mapping candidates.

This is a development harness for the invariant:

    ABC genlib delay == exact-expanded AND/NOT netlist depth

Run under WSL/Linux with ABC visible, for example:

    CADA_ABC=/path/to/abc CADA_NO_SLANG=1 \
        python3 harness/diagnose_andnot_macros.py test28 test29 test30
"""
from __future__ import annotations

import argparse
import math
import os
import re
import sys
from typing import Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "cada1043", "src")
sys.path.insert(0, SRC)

import abc_io                  # noqa: E402
import analysis as an          # noqa: E402
import funceq as fe            # noqa: E402
import transforms as tr        # noqa: E402
from verilog_reader import parse_file  # noqa: E402

CASES = os.path.join(ROOT, "testcases", "cases")

RECIPES = {
    "dch_f": (["dch -f"], "map"),
    "dch": (["dch"], "map"),
    "resyn2": (["resyn2"], "map"),
    "resyn2_dch_f": (["resyn2", "dch -f"], "map"),
    "balance_dch_f": (["balance", "dch -f"], "map"),
    "speedup_dch_f": (["dch -f"], "speedup"),
    "nf_dch_f": (["dch -f"], "nf"),
    "ifg_dch_f": (["st", "if -g -K 6", "st", "dch -f"], "map"),
}


def _case_path(case: str) -> str:
    return os.path.join(CASES, case, case + ".v")


def _compact_counts(counts: Optional[Dict[str, int]]) -> str:
    if not counts:
        return "-"
    return ",".join("{}:{}".format(k, counts[k]) for k in sorted(counts))


def _abc_delay_lev(stats: Optional[Dict[str, object]]) -> str:
    if not stats:
        return "-"
    line = str(stats.get("abc_stats", ""))
    md = re.search(r"\bdelay\s*=\s*([0-9.]+)", line)
    ml = re.search(r"\blev\s*=\s*([0-9]+)", line)
    if not md and not ml:
        return "-"
    return "delay={},lev={}".format(
        md.group(1) if md else "?",
        ml.group(1) if ml else "?")


def _depth_diag(d) -> str:
    dm = an.net_depth_map(d)
    endpoints = list(d.po_bits)
    endpoints += [g.fanin[0] for g in d.gates.values() if g.is_dff and g.fanin]
    max_depth = max([dm.get(e, 0) for e in endpoints] or [0])
    tie = sum(1 for e in endpoints if dm.get(e, 0) == max_depth)
    _, where = an.max_comb_depth_full_where(d)
    if where.startswith("flip-flop ") and where.endswith(".D"):
        root = d.gates[where[len("flip-flop "):-2]].fanin[0]
    elif where.startswith("output "):
        root = where[len("output "):]
    else:
        root = where
    support = len(fe.support_sources(d, [root])) if root else 0
    lb = int(math.ceil(math.log(max(1, support), 2))) if support > 1 else support
    return "tie={} support={} lb={} endpoint={}".format(
        tie, support, lb, where)


def _report(label: str, orig, cand, stats: Optional[Dict[str, object]],
            note: str = "") -> None:
    if cand is None:
        print("{:<18s} {:>6s} {:>8s} {:>6s} {:>7s}  {}".format(
            label, "FAIL", "", "", "", note))
        return
    depth = an.max_comb_depth_full(cand)
    gates = cand.total_gate_count()
    basis = tr._in_basis(cand, "and_not")
    eq = fe.design_equivalent(orig, cand).status
    extra = ""
    if stats:
        extra = "{} cells={}".format(
            _abc_delay_lev(stats), _compact_counts(stats.get("cell_counts")))
    print("{:<18s} {:>6d} {:>8d} {:>6s} {:>7s}  {}{}".format(
        label, depth, gates, str(basis), eq, note,
        (" " + extra) if extra else ""))
    print("  {}".format(_depth_diag(cand)))


def run_case(case: str, recipes: List[str]) -> None:
    path = _case_path(case)
    orig = parse_file(path)
    print("\n{} orig_depth={} orig_gates={}".format(
        case, an.max_comb_depth_full(orig), orig.total_gate_count()))
    print("{:<18s} {:>6s} {:>8s} {:>6s} {:>7s}  {}".format(
        "candidate", "depth", "gates", "basis", "equiv", "note"))
    for rname in recipes:
        recipe, flow = RECIPES[rname]
        base = orig.clone()
        try:
            ok = abc_io.abc_optimize(base, metric="depth", keep_basis="and_not",
                                     prefer_map=True, map_area=False,
                                     recipe=recipe)
        except Exception as exc:
            ok = False
            note = type(exc).__name__ + ": " + str(exc)[:80]
        else:
            note = getattr(abc_io, "_LAST_OPT_FAIL", "") if not ok else ""
        _report("base_" + rname, orig, base if ok else None, None, note)

        macro = orig.clone()
        try:
            stats = abc_io.abc_optimize_andnot_macros(
                macro, recipe=recipe, map_area=False, flow=flow)
        except Exception as exc:
            stats = None
            note = type(exc).__name__ + ": " + str(exc)[:80]
        else:
            note = getattr(abc_io, "_LAST_OPT_FAIL", "") if stats is None else ""
        _report("macro_" + rname, orig, macro if stats is not None else None,
                stats, note)


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cases", nargs="*", default=["test28", "test29", "test30"])
    ap.add_argument("--recipes", default="dch_f",
                    help="comma-separated recipe names, or 'all'")
    args = ap.parse_args(argv)
    if not abc_io.abc_available():
        print("no abc binary -- set CADA_ABC")
        return 2
    if args.recipes == "all":
        recipes = list(RECIPES)
    else:
        recipes = [x.strip() for x in args.recipes.split(",") if x.strip()]
    bad = [r for r in recipes if r not in RECIPES]
    if bad:
        print("unknown recipes: {}".format(", ".join(bad)))
        return 2
    abc_io._selftest_andnot_macro_templates()
    for case in args.cases:
        run_case(case, recipes)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
