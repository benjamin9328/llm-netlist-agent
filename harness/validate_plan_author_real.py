#!/usr/bin/env python3
"""
validate_plan_author_real.py - ONE-OFF dev validation that a REAL gpt-4o-mini
can author valid plans from our prompt (the mock tests can't validate prompt
quality).  Hits the real API -- run manually, not in CI.

Loads CADA_OPENAI_KEY from .env (never printed), builds the real LLMClient, and
for a few in-scope NL requests has planner.solve() author+execute+render a plan,
checking the answer against an independent brute-force count.

Usage:  CADA_LLM_LOG=1 python harness/validate_plan_author_real.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "cada1043", "src")
sys.path.insert(0, SRC)


def load_dotenv(path):
    """Set os.environ from KEY=VALUE lines in .env (values never printed)."""
    if not os.path.isfile(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main():
    load_dotenv(os.path.join(ROOT, ".env"))
    import config as config_mod
    import planner as pl
    import primitives as p
    from llm_client import LLMClient
    from tools import Context
    from verilog_reader import parse_file
    import glob

    cfg = config_mod.load_config(os.path.join(ROOT, "cada1043", "config.yaml"))
    llm = LLMClient(cfg)
    if not llm.available():
        print("NO KEY: set CADA_OPENAI_KEY (or OPENAI_API_KEY) in .env")
        return 2

    # a small design with NON-ZERO expecteds (has DFFs + some high-fanout nets)
    # so a trivial "0" answer cannot pass -- and small enough to stay cheap.
    def _suitable(path):
        dd = parse_file(path)
        if not (50 < dd.total_gate_count() < 800):
            return False
        dd.ensure_index()
        return bool(p.all_dff(dd)) and any(
            p.fanout(dd, n) > 4 for n in p.all_nets(dd))
    cands = [d for d in sorted(glob.glob(os.path.join(
        ROOT, "testcases", "cases", "*", "*.v"))) if not d.endswith("_out.v")]
    dz = next((d for d in cands if _suitable(d)), cands[0])
    ctx = Context(work_dir=os.path.dirname(dz))
    ctx.design = parse_file(dz)
    d = ctx.design
    nets = p.all_nets(d)

    cases = [
        ("How many nets drive more than 4 loads?",
         sum(1 for n in nets if p.fanout(d, n) > 4)),
        ("How many signals have a fanout greater than 8?",
         sum(1 for n in nets if p.fanout(d, n) > 8)),
        ("How many flip-flops are in this design?", len(p.all_dff(d))),
        ("List every net whose fanout exceeds 4.",
         sum(1 for n in nets if p.fanout(d, n) > 4)),
    ]

    print("real gpt-4o-mini plan-authoring on",
          os.path.basename(os.path.dirname(dz)), "\n")
    ok = 0
    for req, expected in cases:
        try:
            ans = pl.solve(req, llm, ctx)
            hit = str(expected) in ans
            ok += hit
            print(("PASS" if hit else "FAIL"), "| exp=%s |" % expected, req,
                  "\n      ->", ans.replace("\n", " ")[:100])
        except Exception as exc:
            print("ERR  |", req, "\n      ->", str(exc)[:120])
    print("\n{}/{} authored a correct plan.".format(ok, len(cases)))
    print("usage:", llm.usage if hasattr(llm, "usage") else "(see stderr)")
    return 0 if ok == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
