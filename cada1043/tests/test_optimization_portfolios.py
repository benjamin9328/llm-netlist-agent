#!/usr/bin/env python3
"""Regression checks for the bounded contest-time optimization portfolios."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import optimize as opt  # noqa: E402


NEW_RECIPE = ["dc2", "dch", "balance", "dc2", "dch", "balance"]


def main():
    failures = []

    def check(label, condition, detail=""):
        if not condition:
            failures.append((label, detail))

    check("depth keeps five established recipes plus the requested recipe",
          len(opt._DEPTH_RECIPES) == 6, repr(opt._DEPTH_RECIPES))
    check("gate keeps five established recipes plus the requested recipe",
          len(opt._GATE_RECIPES) == 6, repr(opt._GATE_RECIPES))
    check("requested recipe is in depth exactly once",
          opt._DEPTH_RECIPES.count(NEW_RECIPE) == 1)
    check("requested recipe is in gates exactly once",
          opt._GATE_RECIPES.count(NEW_RECIPE) == 1)
    check("ordinary depth starts with the five-time dch winner",
          opt._DEPTH_RECIPES[0] == ["dch"],
          repr(opt._DEPTH_RECIPES))
    check("requested recipe is first in gates",
          opt._GATE_RECIPES[0] == NEW_RECIPE,
          repr(opt._GATE_RECIPES))

    critical_recipes = [recipe for recipe, _ in opt._CRITICAL_MACRO_RECIPES]
    check("requested recipe is in critical macro exactly once",
          critical_recipes.count(NEW_RECIPE) == 1)
    check("critical macro starts with the test28 speedup winner",
          opt._CRITICAL_MACRO_RECIPES[0] == (["dch -f"], "speedup"),
          repr(opt._CRITICAL_MACRO_RECIPES))
    check("critical macro keeps the long recipe in the first wave",
          opt._CRITICAL_MACRO_RECIPES[1] == (NEW_RECIPE, "map"),
          repr(opt._CRITICAL_MACRO_RECIPES))
    check("critical macro remains bounded",
          len(opt._CRITICAL_MACRO_RECIPES) == 5,
          repr(opt._CRITICAL_MACRO_RECIPES))

    depth_first, depth_second = opt._candidate_waves("depth", None, None)
    and_first, and_second = opt._candidate_waves(
        "depth", "and_not", None)
    cone_first, cone_second = opt._candidate_waves(
        "depth", "nand_not", "n14")
    gate_first, gate_second = opt._candidate_waves("gates", None, None)
    depth_specs = depth_first + depth_second
    and_specs = and_first + and_second
    cone_specs = cone_first + cone_second
    gate_specs = gate_first + gate_second
    # 6 recipes x 3 ABC modes = 18, plus the 5 if-K8 LUT-mapping chains which
    # are added in `map` mode only (every winner measured across 37 netlists
    # used `map`, so the other two modes would only cost candidate budget).
    check("six depth recipes expand over three ABC modes, plus if-K8 in map",
          len(depth_specs) == 23, str(len(depth_specs)))
    # 32 as before, plus the stacked if-K6/if-K8 macro recipe.
    check("AND/NOT keeps all normal and macro candidates",
          len(and_specs) == 33, str(len(and_specs)))
    check("cone depth keeps all generic recipes",
          len(cone_specs) == 6, str(len(cone_specs)))
    check("six gate recipes expand over three ABC modes",
          len(gate_specs) == 18, str(len(gate_specs)))
    check("no candidate is duplicated by wave ordering",
          all(len(specs) == len({
              (s[0], s[1], s[2], tuple(s[3]), s[4]) for s in specs})
              for specs in (depth_specs, and_specs, cone_specs, gate_specs)))

    check("ordinary depth first wave starts dch/map",
          depth_first[0] == ("abc", True, False, ["dch"], "map"),
          repr(depth_first))
    check("test27 map-a K2 winner is second",
          depth_first[1] == (
              "abc", True, True, ["dch", "if -K 2", "balance"], "map"),
          repr(depth_first))
    check("test29 long macro winner is first for AND/NOT",
          and_first[0] == (
              "an_macro", True, False, NEW_RECIPE, "map"),
          repr(and_first))
    check("test30 special macro winner is second for AND/NOT",
          and_first[1] == (
              "an_macro", True, False, opt._ANDNOT_K8_RECIPE, "map"),
          repr(and_first))
    check("test28 speedup is retained in AND/NOT first wave",
          and_first[3] == (
              "an_macro", True, False, ["dch -f"], "speedup"),
          repr(and_first))
    check("gate-count starts with the winning long map mode",
          gate_first[:2] == [
              ("abc", True, False, NEW_RECIPE, "map"),
              ("abc", True, True, NEW_RECIPE, "map"),
          ], repr(gate_first))
    check("cone depth starts with cheap dch/resub generic diversity",
          cone_first == [
              ("abc", False, False, ["dch"], "map"),
              ("abc", False, False, ["resub", "balance"], "map"),
          ], repr(cone_first))

    if failures:
        print("OPTIMIZATION PORTFOLIO FAILURES:")
        for label, detail in failures:
            print("  {}: {}".format(label, detail))
        return 1
    print("optimization portfolios: PASS "
          "(depth=6, gates=6, critical_macro=5)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
