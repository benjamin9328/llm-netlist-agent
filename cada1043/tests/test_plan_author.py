#!/usr/bin/env python3
"""
test_plan_author.py - prove the NL->plan->execute loop (planner.solve) works
offline with a mock LLM (NEVER a real API), including the informed-retry path.

The mock returns the JSON plan an LLM would emit; solve() parses, executes over
the basis, and renders.  We check the rendered answer against brute-force.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)
sys.path.insert(0, HERE)            # for mock_llm

import planner as pl              # noqa: E402
import primitives as p           # noqa: E402
from mock_llm import MockLLM      # noqa: E402
from tools import Context         # noqa: E402
from verilog_reader import parse_file  # noqa: E402

CASES = os.path.join(HERE, "..", "..", "testcases", "cases")

VALID_PLAN = json.dumps({
    "steps": [
        {"op": "all_nets", "args": {"d": "$design"}, "out": "nets"},
        {"op": "metric_map", "args": {"d": "$design", "kind": "fanout",
                                      "domain": "$nets"}, "out": "m"},
        {"op": "select", "args": {"mapping": "$m", "op": ">", "k": 4},
         "out": "sel"},
        {"op": "keys", "args": {"mapping": "$sel"}, "out": "result"},
    ],
    "render": {"kind": "count", "handle": "$result",
               "title": "nets with fanout > 4"},
})


class SequenceLLM:
    """Returns canned ('text', payload) responses in order (for retry tests)."""
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0

    def available(self):
        return True

    def complete(self, system, user, tools):
        out = self.payloads[min(self.calls, len(self.payloads) - 1)]
        self.calls += 1
        return ("text", out)


def small_design():
    import glob
    for dz in sorted(glob.glob(os.path.join(CASES, "*", "*.v"))):
        if dz.endswith("_out.v"):
            continue
        d = parse_file(dz)
        if 20 < d.total_gate_count() < 400:
            return dz
    raise RuntimeError("no suitable small design found")


def main():
    dz = small_design()
    ctx = Context(work_dir=os.path.dirname(dz))
    ctx.design = parse_file(dz)
    expected = sum(1 for n in p.all_nets(ctx.design)
                   if p.fanout(ctx.design, n) > 4)
    fails = []

    # 1) good plan from a mock LLM -> correct rendered count, zero real API
    llm = MockLLM({"loads": ("text", VALID_PLAN)})
    ans = pl.solve("Which nets drive more than 4 loads? Give the count.", llm, ctx)
    if str(expected) not in ans:
        fails.append(("good-plan", ans[:80], expected))
    if not llm.calls:
        fails.append(("good-plan", "mock not consulted", ""))

    # 2) informed retry: invalid JSON first, valid plan second -> succeeds
    seq = SequenceLLM(["sorry, here is the plan: (oops not json)", VALID_PLAN])
    ans2 = pl.solve("count high fanout nets", seq, ctx)
    if str(expected) not in ans2 or seq.calls != 2:
        fails.append(("retry", ans2[:60], "calls=%d" % seq.calls))

    # 3) always-invalid -> PlanError after retries (no crash, no API)
    bad = SequenceLLM(["not a plan", "still not a plan", "nope"])
    try:
        pl.solve("count high fanout nets", bad, ctx)
        fails.append(("always-bad", "did not raise", ""))
    except pl.PlanError:
        pass

    # 4) the system prompt is non-empty and lists ops (cacheable, stable)
    sysp = pl.system_prompt()
    if "metric_map" not in sysp or "OPS" not in sysp:
        fails.append(("system_prompt", "missing catalog", ""))

    print("plan-author checks on design {}".format(os.path.basename(
        os.path.dirname(dz))))
    if fails:
        print("FAILURES ({}):".format(len(fails)))
        for f in fails:
            print("  ", f)
        sys.exit(1)
    print("NL->plan->execute loop works offline (mock LLM); retry + validation "
          "OK. (A) plan authoring PoC OK.")


if __name__ == "__main__":
    main()
