#!/usr/bin/env python3
"""
profile_case.py - per-testcase time breakdown to inform the C++/architecture
decision.  Drives the agent IN-PROCESS (router-only, no LLM) over a case's
prompt, under cProfile, and aggregates cumulative time by source module.

It separates:
  * parse        (verilog_reader / _slang)        -- already C++ via pyslang
  * analysis     (analysis.py)                     -- our pure-Python query compute
  * funceq/sim   (funceq.py)                        -- equivalence sim; PROD uses ABC
  * transforms   (transforms.py)
  * abc_io       (subprocess to ABC; ~0 on Windows, no binary)
  * router/agent (interpretation)

Usage:  python harness/profile_case.py test33 [test39 ...]
        (run from repo root; copies the case into a temp cwd so output files
         do not touch the repo)
"""
import cProfile
import os
import pstats
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "cada1043", "src")
CASES = os.path.join(ROOT, "testcases", "cases")
sys.path.insert(0, SRC)

import config as config_mod      # noqa: E402

MODULE_BUCKETS = {
    "verilog_reader": "parse",
    "verilog_reader_slang": "parse",
    "analysis.py": "analysis(ours)",
    "funceq.py": "funceq/sim(prod=ABC)",
    "transforms.py": "transforms",
    "abc_io.py": "abc_io(subproc)",
    "router.py": "router",
    "agent.py": "agent",
    "yosys_verify": "yosys(subproc)",
    "seq_verify": "seq_verify",
}


def bucket_for(filename: str):
    base = os.path.basename(filename)
    for key, label in MODULE_BUCKETS.items():
        if base == key or base == key + ("" if key.endswith(".py") else ".py"):
            return label
    return None


def run_case(case: str):
    tdir = os.path.join(CASES, case)
    prompt = os.path.join(tdir, "prompt.txt")
    if not os.path.isfile(prompt):
        print("  no prompt for", case)
        return
    lines = [ln.strip().lstrip("﻿")
             for ln in open(prompt, encoding="utf-8") if ln.strip()]

    tmp = tempfile.mkdtemp(prefix="prof_" + case + "_")
    for layout in ("testcase", os.path.join("testcases", "cases")):
        dst = os.path.join(tmp, layout, case)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copytree(tdir, dst)
    old = os.getcwd()
    os.chdir(tmp)
    try:
        from tools import Context
        from agent import Agent
        cfg = config_mod.load_config("none")
        roots = [tmp, os.path.join(tmp, "testcase"),
                 os.path.join(tmp, "testcases", "cases"), "."]
        agent = Agent(Context(work_dir=tmp, search_roots=roots),
                      llm=None, mode="router_first")

        per_line = []
        pr = cProfile.Profile()
        t_all = time.perf_counter()
        for ln in lines:
            t0 = time.perf_counter()
            pr.enable()
            try:
                agent.handle(ln)
            except Exception as exc:
                _ = "ERR " + str(exc)
            pr.disable()
            per_line.append((time.perf_counter() - t0, ln))
        wall = time.perf_counter() - t_all
    finally:
        os.chdir(old)
        shutil.rmtree(tmp, ignore_errors=True)

    st = pstats.Stats(pr)
    buckets = {}
    for (filename, lineno, func), (cc, nc, tt, ct, callers) in st.stats.items():
        lab = bucket_for(filename)
        if lab is None:
            continue
        buckets[lab] = buckets.get(lab, 0.0) + tt   # tottime = self time

    print("\n===== {} =====".format(case))
    print("wall over {} prompt lines: {:.2f}s".format(len(lines), wall))
    print("-- tottime by module bucket (self time, excludes children) --")
    for lab, tt in sorted(buckets.items(), key=lambda x: -x[1]):
        print("  {:24s} {:7.2f}s  {:5.1f}%".format(lab, tt, 100 * tt / wall))
    other = wall - sum(buckets.values())
    print("  {:24s} {:7.2f}s  {:5.1f}%".format("(python/other)", other,
                                               100 * other / wall))
    print("-- slowest prompt lines --")
    for dt, ln in sorted(per_line, reverse=True)[:6]:
        print("  {:6.2f}s  {}".format(dt, ln[:80]))


if __name__ == "__main__":
    targets = sys.argv[1:] or ["test33", "test39", "test14", "test35"]
    for c in targets:
        run_case(c)
