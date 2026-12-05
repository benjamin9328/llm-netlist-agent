#!/usr/bin/env python3
"""
compare_basis_remap.py - inspect ABC basis-remap candidates.

This is a development harness for whole-design "reconstruct using only
AND/NOT/NAND/NOT/..." prompts.  It reports each ABC recipe's mapped depth,
gate count, basis validity, and equivalence status so optimization work can be
driven by measurements instead of guessing.

Run under WSL/Linux with ABC visible, for example:

    CADA_ABC=/path/to/abc CADA_NO_SLANG=1 \
        python3 harness/compare_basis_remap.py test28 test29
"""
from __future__ import annotations

import os
import sys
from collections import Counter
from typing import List, Tuple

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

RECIPES: List[Tuple[str, List[str]]] = [
    ("dch", ["dch"]),
    ("dch_if2_balance", ["dch", "if -K 2", "balance"]),
    ("resyn2", ["resyn2"]),
    ("balance_dch_balance", ["balance", "dch", "balance"]),
    ("dch_dch", ["dch", "dch"]),
    ("dc2", ["dc2"]),
    ("resyn2_balance_dch", ["resyn2", "balance", "dch"]),
    ("balance_resyn2", ["balance", "resyn2"]),
    ("resyn2_resyn2", ["resyn2", "resyn2"]),
    ("dch_resyn2", ["dch", "resyn2"]),
]


def basis_for(case: str) -> str:
    if case in ("test28", "test29", "test30"):
        return "and_not"
    if case in ("test33", "test40"):
        return "nand_not"
    return "and_not"


def main(argv: List[str]) -> int:
    if not abc_io.abc_available():
        print("no abc binary -- set CADA_ABC")
        return 2
    cases = argv or ["test28", "test29", "test30", "test40"]
    for case in cases:
        basis = basis_for(case)
        path = os.path.join(CASES, case, case + ".v")
        orig = parse_file(path)
        base_depth = an.max_comb_depth_full(orig)
        base_gates = orig.total_gate_count()
        safe_view, _ = abc_io._safe_comb_view(orig)
        outs = [g.out for g in safe_view.gates.values()]
        dup_drivers = [n for n, c in Counter(outs).items() if c > 1]
        pi_po_overlap = sorted(set(safe_view.pi_bits) & set(safe_view.po_bits))
        print("\n{} basis={} base_depth={} base_gates={}".format(
            case, basis, base_depth, base_gates))
        print("safe_view gates={} inputs={} outputs={} dup_drivers={} pi_po_overlap={}".format(
            len(safe_view.gates), len(safe_view.pi_bits), len(safe_view.po_bits),
            len(dup_drivers), len(pi_po_overlap)))
        if dup_drivers:
            print("  duplicate driven nets:", dup_drivers[:8])
        if pi_po_overlap:
            print("  PI/PO overlap:", pi_po_overlap[:8])
        print("{:<28s} {:>7s} {:>8s} {:>7s} {:>8s}  {}".format(
            "candidate", "depth", "gates", "basis", "equiv", "note"))
        best = None
        candidates = [(True, False, "map_" + label, recipe) for label, recipe in RECIPES]
        candidates += [(True, True, "map_a_" + label, recipe) for label, recipe in RECIPES]
        candidates += [(False, False, "generic_" + label, recipe) for label, recipe in RECIPES]
        for prefer_map, map_area, label, recipe in candidates:
            cand = orig.clone()
            note = ""
            try:
                ok = abc_io.abc_optimize(cand, metric="depth",
                                         keep_basis=basis, cone_net=None,
                                         prefer_map=prefer_map,
                                         map_area=map_area,
                                         recipe=recipe)
            except Exception as exc:
                ok = False
                note = type(exc).__name__ + ": " + str(exc)[:80]
            if not ok:
                note = note or getattr(abc_io, "_LAST_OPT_FAIL", "")
                print("{:<28s} {:>7s} {:>8s} {:>7s} {:>8s}  {}".format(
                    label, "FAIL", "", "", "", note))
                continue
            depth = an.max_comb_depth_full(cand)
            gates = cand.total_gate_count()
            in_basis = tr._in_basis(cand, basis)
            eq = fe.design_equivalent(orig, cand).status
            print("{:<28s} {:>7d} {:>8d} {:>7s} {:>8s}  {}".format(
                label, depth, gates, str(in_basis), eq, note))
            if in_basis and eq == "equal" and (best is None or depth < best[0]):
                best = (depth, gates, label)
        if best is None:
            print("best: none")
        else:
            print("best: depth={} gates={} recipe={}".format(*best))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
