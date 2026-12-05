#!/usr/bin/env python3
"""
test_multifidelity.py - unit-test the multi-fidelity recipe SEARCH logic
(optimize._search_recipes) with injected mock run/measure/verify/clock, so it is
fully offline (no ABC binary, no API).  The real ABC-recipe improvement is
validated separately on WSL/TSRI where the abc binary exists.

Properties checked:
  1. ranks by cheap proxy and returns the min-cost VALID candidate that beats base
  2. when the cheapest is invalid (verify=False), takes the next-cheapest valid
  3. returns None when nothing beats base_cost
  4. the soft time budget stops launching further recipe runs
  5. primary-cost ties are ranked by a supplied secondary cost
  6. critical-cone-first heuristic only targets large whole-design AND/NOT depth
  7. critical raw/clean variants avoid redundant proof and retain safe fallback
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import optimize as opt            # noqa: E402


def fixed_clock():
    return 0.0


def step_clock():
    """Returns 1,2,3,... on successive calls (1 'second' per call)."""
    t = {"n": 0}

    def c():
        t["n"] += 1
        return float(t["n"])
    return c


def main():
    fails = []
    specs = ["a", "b", "c", "d"]
    cost = {"a": 5, "b": 3, "c": 4, "d": 9}
    run = lambda s: s                       # candidate == spec
    measure = lambda c: cost[c]

    # 1) all valid -> min cost (b=3)
    best = opt._search_recipes(None, specs, run, measure,
                               verify=lambda c: True, base_cost=10,
                               budget_s=1e9, clock=fixed_clock)
    if best != "b":
        fails.append(("min-cost", best, "expected b"))

    # 2) cheapest invalid -> next cheapest valid (b invalid -> c=4)
    best = opt._search_recipes(None, specs, run, measure,
                               verify=lambda c: c != "b", base_cost=10,
                               budget_s=1e9, clock=fixed_clock)
    if best != "c":
        fails.append(("skip-invalid", best, "expected c"))

    # 3) nothing beats base_cost (=3) -> None
    best = opt._search_recipes(None, specs, run, measure,
                               verify=lambda c: True, base_cost=3,
                               budget_s=1e9, clock=fixed_clock)
    if best is not None:
        fails.append(("no-improve", best, "expected None"))

    # 4) budget stops launching: with a step clock and budget 2, only the first
    #    two specs (a, b) are scored; if 'd' (the only verify-True) were ever run
    #    it would win -- so a None result proves later recipes were not launched.
    best = opt._search_recipes(None, specs, run, measure,
                               verify=lambda c: c == "d", base_cost=10,
                               budget_s=2.0, clock=step_clock())
    if best is not None:
        fails.append(("budget", best,
                      "expected None: 'd' should be past the time budget"))

    # 5) primary tie -> choose lower secondary cost.
    pcost = {"a": 5, "b": 4, "c": 4, "d": 6}
    scost = {"a": 7, "b": 9, "c": 2, "d": 1}
    best = opt._search_recipes(None, specs, run, lambda c: pcost[c],
                               verify=lambda c: True, base_cost=10,
                               budget_s=1e9, clock=fixed_clock,
                               secondary_measure=lambda c: scost[c],
                               base_secondary=10)
    if best != "c":
        fails.append(("secondary-tiebreak", best, "expected c"))

    # 6) base primary tie is acceptable only when the secondary improves.
    best = opt._search_recipes(None, specs, run, lambda c: pcost[c],
                               verify=lambda c: True, base_cost=4,
                               budget_s=1e9, clock=fixed_clock,
                               secondary_measure=lambda c: scost[c],
                               base_secondary=5)
    if best != "c":
        fails.append(("base-secondary-improve", best, "expected c"))

    # 7) aggressive critical-cone-first is deliberately narrow.
    if not opt._prefer_critical_cone_only("depth", "and_not", None, None,
                                          102, 36000):
        fails.append(("critical-only-large-andnot", False, "expected True"))
    if opt._prefer_critical_cone_only("depth", "and_not", "n8", None,
                                      2, 80000):
        fails.append(("critical-only-cone", True, "expected False"))
    if opt._prefer_critical_cone_only("depth", "and_not", None, "n15",
                                      35, 5000):
        fails.append(("critical-only-basis-cone", True, "expected False"))
    if opt._prefer_critical_cone_only("gates", "and_not", None, None,
                                      100, 36000):
        fails.append(("critical-only-gates", True, "expected False"))

    # 8) verification timing is emitted without changing candidate selection.
    events = []
    real_log = opt._log_opt_event
    try:
        opt._log_opt_event = lambda *args, **kwargs: events.append(
            (args, kwargs))
        best = opt._search_recipes(
            None, ["a"], lambda s: s, lambda c: 1,
            verify=lambda c: True, base_cost=10,
            budget_s=1e9, clock=fixed_clock)
    finally:
        opt._log_opt_event = real_log
    verify_events = [args for args, _ in events
                     if args and args[0] == "portfolio_verify"]
    if best != "a" or not verify_events or verify_events[-1][3] is None \
            or verify_events[-1][4] != "accepted":
        fails.append(("verify-timing", verify_events,
                      "expected accepted event with elapsed time"))

    # 9) Prefer the cheaper cleaned form and stop after its proof succeeds.
    variants = {
        "raw": {"depth": 102, "gates": 37031},
        "clean": {"depth": 102, "gates": 36308},
        "same": {"depth": 102, "gates": 37031},
    }
    real_cost_gates = opt.cost_gates
    try:
        opt.cost_gates = lambda c: c["gates"]
        calls = []
        chosen = opt._try_critical_variants(
            variants["raw"], variants["clean"],
            measure=lambda c: c["depth"],
            accept=lambda c, variant: calls.append(variant) or True)
        if chosen != "clean" or calls != ["clean"]:
            fails.append(("critical-clean-first", (chosen, calls),
                          "expected one successful clean proof"))

        # If the better cleaned form fails validation, raw remains a safe
        # fallback and is verified exactly once.
        calls = []
        chosen = opt._try_critical_variants(
            variants["raw"], variants["clean"],
            measure=lambda c: c["depth"],
            accept=lambda c, variant: calls.append(variant) or variant == "raw")
        if chosen != "raw" or calls != ["clean", "raw"]:
            fails.append(("critical-clean-fallback", (chosen, calls),
                          "expected clean rejection followed by raw"))

        # Equal-cost cleanup has no score benefit and must not trigger a second
        # proof attempt.
        calls = []
        chosen = opt._try_critical_variants(
            variants["raw"], variants["same"],
            measure=lambda c: c["depth"],
            accept=lambda c, variant: calls.append(variant) or True)
        if chosen != "raw" or calls != ["raw"]:
            fails.append(("critical-no-redundant-proof", (chosen, calls),
                          "expected raw only for non-improving cleanup"))
    finally:
        opt.cost_gates = real_cost_gates

    if fails:
        print("FAILURES ({}):".format(len(fails)))
        for f in fails:
            print("  ", f)
        sys.exit(1)
    print("multi-fidelity recipe search: rank/skip-invalid/no-improve/budget OK.")


if __name__ == "__main__":
    main()
