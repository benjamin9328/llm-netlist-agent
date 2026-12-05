#!/usr/bin/env python3
"""
run_all_offline.py  -  Offline regression harness over the 40 public testcases.

For each testcase it:
  1. feeds prompt.txt to the agent on stdin (router-only, no LLM/network),
  2. checks the process exits cleanly and emits one #RESPONSE/#END per request,
  3. re-parses the written <case>_out.v and confirms it is functionally
     equivalent to the originally loaded netlist on every primary-output bit
     (all our transforms are equivalence-preserving, so this MUST hold).

Run:  python tests/run_all_offline.py [path/to/testcases/cases]
"""
import os
import random
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import verilog_reader as vr   # noqa: E402
import funceq as fe           # noqa: E402


def po_equivalent(orig_path, out_path, patterns=256, seed=99):
    o = vr.parse_file(orig_path)
    d = vr.parse_file(out_path)
    rng = random.Random(seed)
    mask = (1 << patterns) - 1
    srcs = sorted(set(o.pi_bits) | {g.out for g in o.gates.values() if g.is_dff})
    assign = {s: rng.getrandbits(patterns) for s in srcs}
    pos = sorted(o.po_bits)
    vo = fe.simulate(o, pos, assign, mask)
    vd = fe.simulate(d, pos, assign, mask)
    bad = [p for p in pos if (vo.get(p, 0) & mask) != (vd.get(p, 0) & mask)]
    return len(pos), len(bad)


def main():
    cases = sys.argv[1] if len(sys.argv) > 1 else \
        os.path.join(HERE, "..", "..", "testcases", "cases")
    cases = os.path.abspath(cases)
    main_py = os.path.join(SRC, "main.py")
    n_ok = n_eq = 0
    tests = sorted(d for d in os.listdir(cases)
                   if d.startswith("test") and
                   os.path.isdir(os.path.join(cases, d)))
    print("Running {} testcases from {}\n".format(len(tests), cases))
    for t in tests:
        tdir = os.path.join(cases, t)
        prompt = os.path.join(tdir, "prompt.txt")
        if not os.path.isfile(prompt):
            continue
        t0 = time.time()
        with open(prompt, "rb") as fh:
            proc = subprocess.run([sys.executable, main_py, "-config", "none"],
                                  stdin=fh, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, cwd=cases, timeout=300)
        dt = time.time() - t0
        out = proc.stdout.decode("utf-8", "replace")
        nreq = sum(1 for ln in open(prompt, encoding="utf-8") if ln.strip())
        nresp = out.count("#END")
        ok = proc.returncode == 0 and nresp == nreq
        n_ok += ok
        eq_str = ""
        out_v = os.path.join(cases, t + "_out.v")
        if os.path.isfile(out_v):
            npo, bad = po_equivalent(os.path.join(tdir, t + ".v"), out_v)
            if bad == 0:
                n_eq += 1
                eq_str = "equiv OK ({} PO)".format(npo)
            else:
                eq_str = "EQUIV FAIL {}/{}".format(bad, npo)
        print("{:8s} {:5.2f}s  resp {}/{}  {}  {}".format(
            t, dt, nresp, nreq, "OK " if ok else "ERR", eq_str))
    print("\n{}/{} ran cleanly, {} outputs verified equivalent."
          .format(n_ok, len(tests), n_eq))


if __name__ == "__main__":
    main()
