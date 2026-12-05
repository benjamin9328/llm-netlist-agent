#!/usr/bin/env python3
"""
test_planner.py - prove the L4 plan executor (planner.py) runs typed IR plans
deterministically and faithfully, and rejects malformed plans.

End-to-end: author a plan (the JSON the LLM would emit), execute it over the
basis, and check the result against an independent brute-force computation.
"""
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import planner as pl              # noqa: E402
import primitives as p           # noqa: E402
from tools import Context        # noqa: E402
from verilog_reader import parse_file  # noqa: E402

CASES = os.path.join(HERE, "..", "..", "testcases", "cases")


def ctx_for(path):
    c = Context(work_dir=os.path.dirname(path))
    c.design = parse_file(path)
    return c


def plan_list_fanout(k):
    return {
        "steps": [
            {"op": "all_nets", "args": {"d": "$design"}, "out": "nets"},
            {"op": "metric_map",
             "args": {"d": "$design", "kind": "fanout", "domain": "$nets"},
             "out": "fmap"},
            {"op": "select", "args": {"mapping": "$fmap", "op": ">", "k": k},
             "out": "sel"},
            {"op": "keys", "args": {"mapping": "$sel"}, "out": "result"},
        ],
        "render": {"kind": "list", "handle": "$result",
                   "title": "Nets with fanout > %d" % k},
    }


def main():
    designs = sorted(glob.glob(os.path.join(CASES, "*", "*.v")))
    designs = [d for d in designs if not d.endswith("_out.v")]
    fails = []
    n = 0
    for dz in designs:
        label = os.path.basename(os.path.dirname(dz))
        d = parse_file(dz)
        if d.total_gate_count() > 1500:
            continue
        ctx = ctx_for(dz)
        nets = p.all_nets(ctx.design)

        # 1) list nets fanout>4 : plan result == brute force
        env = pl.run_plan(plan_list_fanout(4), ctx)
        brute = sorted(x for x in nets if p.fanout(ctx.design, x) > 4)
        if env["result"] != brute:
            fails.append((label, "list fanout>4",
                          len(env["result"]), len(brute)))
        out = pl.render(plan_list_fanout(4)["render"], env)
        if "(%d item" % len(brute) not in out:
            fails.append((label, "render count", out[:60], len(brute)))

        # 2) count via plan
        env2 = pl.run_plan({
            "steps": [
                {"op": "all_nets", "args": {"d": "$design"}, "out": "nets"},
                {"op": "metric_map", "args": {"d": "$design", "kind": "fanout",
                                              "domain": "$nets"}, "out": "fmap"},
                {"op": "select", "args": {"mapping": "$fmap", "op": ">", "k": 4},
                 "out": "sel"},
                {"op": "count", "args": {"x": "$sel"}, "out": "result"},
            ]}, ctx)
        if env2["result"] != len(brute):
            fails.append((label, "count fanout>4", env2["result"], len(brute)))

        # 3) highest-fanout PI via plan (argmax) -- value must equal true max
        pis = p.all_pi(ctx.design)
        if pis:
            env3 = pl.run_plan({
                "steps": [
                    {"op": "all_pi", "args": {"d": "$design"}, "out": "pis"},
                    {"op": "metric_map", "args": {"d": "$design",
                                                  "kind": "fanout",
                                                  "domain": "$pis"}, "out": "m"},
                    {"op": "argmax", "args": {"mapping": "$m"}, "out": "result"},
                ]}, ctx)
            pmap = p.metric_map(ctx.design, "fanout", pis)
            if pmap[env3["result"]] != max(pmap.values()):
                fails.append((label, "argmax PI fanout",
                              pmap[env3["result"]], max(pmap.values())))
        n += 1

    # 4) validation: malformed plans must raise PlanError
    ctx = ctx_for(designs[0])
    for bad in (
        {"steps": [{"op": "no_such_op", "args": {}, "out": "x"}]},
        {"steps": [{"op": "keys", "args": {"mapping": "$ghost"}, "out": "x"}]},
        {"steps": [{"op": "metric_map", "args": {"d": "$design"}, "out": "x"}]},
    ):
        try:
            pl.run_plan(bad, ctx)
            fails.append(("validation", "did not raise", bad["steps"][0]["op"], ""))
        except pl.PlanError:
            pass

    print("executed plans on {} designs".format(n))
    if fails:
        print("FAILURES ({}):".format(len(fails)))
        for f in fails[:30]:
            print("  ", f)
        sys.exit(1)
    print("planner runs typed plans faithfully and rejects bad plans. L4 PoC OK.")


if __name__ == "__main__":
    main()
