#!/usr/bin/env python3
"""
test_router_planner.py - prove the planner is wired as the open-world fallback:
when neither the router nor the LLM tool-pick matches, Agent.handle authors and
executes a typed plan; and a normally-routed request is NOT diverted to it.

Offline only (MockLLM); never hits a real API.
"""
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)
sys.path.insert(0, HERE)

import primitives as p           # noqa: E402
import router                    # noqa: E402
from agent import Agent          # noqa: E402
from mock_llm import MockLLM      # noqa: E402
from tools import Context         # noqa: E402
from verilog_reader import parse_file  # noqa: E402

CASES = os.path.join(HERE, "..", "..", "testcases", "cases")

PLAN = json.dumps({
    "steps": [
        {"op": "all_nets", "args": {"d": "$design"}, "out": "nets"},
        {"op": "metric_map", "args": {"d": "$design", "kind": "fanout",
                                      "domain": "$nets"}, "out": "m"},
        {"op": "select", "args": {"mapping": "$m", "op": ">", "k": 4},
         "out": "sel"},
        {"op": "count", "args": {"x": "$sel"}, "out": "result"},
    ],
    "render": {"kind": "count", "handle": "$result",
               "title": "nets with fanout over four"},
})

# an obscure phrasing the deterministic router should NOT recognise
WEIRD = "Tabulate each conductor whose sink loading surpasses four; report the tally."


def small_design():
    for dz in sorted(glob.glob(os.path.join(CASES, "*", "*.v"))):
        if not dz.endswith("_out.v") and 50 < parse_file(dz).total_gate_count() < 800:
            return dz
    raise RuntimeError("no design")


def main():
    fails = []

    # precondition: the router really does not match the obscure phrasing
    if router.route(WEIRD) is not None:
        fails.append(("precondition", "router unexpectedly matched WEIRD",
                      router.route(WEIRD)))

    dz = small_design()
    ctx = Context(work_dir=os.path.dirname(dz))
    ctx.design = parse_file(dz)
    expected = sum(1 for n in p.all_nets(ctx.design)
                   if p.fanout(ctx.design, n) > 4)

    # 1) router miss + LLM returns a PLAN (text, not a tool) -> planner fallback
    #    fires and the engine returns the correct computed answer.
    llm = MockLLM({"conductor": ("text", PLAN)})
    ag = Agent(ctx, llm=llm, mode="router_first")
    ans = ag.handle(WEIRD)
    if str(expected) not in ans:
        fails.append(("planner-fallback", ans[:80], expected))

    # 2) regression: a normally-routed request is handled by its tool, NOT the
    #    planner -- and never returns the "unrecognised" message.
    routed = ("Please count all the gates in this design and report the total "
              "count broken down by gate type (AND, OR, NOT, NAND, NOR, XOR, "
              "XNOR, BUF, DFF).")
    if router.route(routed) is None:
        fails.append(("regression", "router failed to match a known prompt", ""))
    ag2 = Agent(ctx, llm=MockLLM(), mode="router_first")
    out = ag2.handle(routed)
    if "did not match any known" in out:
        fails.append(("regression", "routed prompt fell through", out[:80]))

    # 3) no-LLM (offline): unrecognised request degrades to the old message,
    #    planner never fires.
    ag3 = Agent(ctx, llm=None, mode="router_first")
    out3 = ag3.handle(WEIRD)
    if "did not match any known" not in out3:
        fails.append(("offline-degrade", out3[:80], ""))

    print("router->planner wiring checks on", os.path.basename(
        os.path.dirname(dz)))
    if fails:
        print("FAILURES ({}):".format(len(fails)))
        for f in fails:
            print("  ", f)
        sys.exit(1)
    print("planner fires on open-world miss; routed cases unaffected; offline "
          "degrades cleanly. (B) router->planner wiring OK.")


if __name__ == "__main__":
    main()
