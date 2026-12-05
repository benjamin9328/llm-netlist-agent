#!/usr/bin/env python3
"""
bench_opt.py  -  End-to-end optimization-RANKING benchmark.

For every optimization testcase, run the FULL engine (router_only, abc enabled)
to produce its <case>_out.v, then measure the contest's cost metric on the
ORIGINAL vs the engine's OUTPUT with the independent `indep` analyzer.  This is
the number that is actually scored (smaller is better), so it tells us whether
the engine is improving the cost and by how much.

Cost metric per case (from the prompts):
  * max_depth      -> maximum combinational logic depth of the whole design
  * cone:<net>     -> logic depth of the cone of <net>
  * gates          -> total gate count (buffer-insertion cases)

Run under WSL/Linux with abc visible:
    CADA_ABC=$HOME/abc/abc python3 harness/bench_opt.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, ".."))
CASES = os.path.join(REPO, "testcases", "cases")
MAIN = os.path.join(REPO, "cada1043", "src", "main.py")
sys.path.insert(0, HERE)
import indep  # noqa: E402

CFG = 'provider: "openai"\nagent:\n  mode: "router_only"\n'

METRIC = {
    "test22": "max_depth", "test23": "max_depth", "test24": "max_depth",
    "test25": "max_depth", "test26": "max_depth", "test27": "max_depth",
    "test28": "max_depth", "test29": "max_depth", "test30": "max_depth",
    "test33": "cone:n8", "test40": "cone:n14", "test36": "gates",
}


def _cost(nl, metric):
    if metric == "max_depth":
        return nl.max_comb_depth()
    if metric == "gates":
        c = nl.gate_counts()
        return sum(v for k, v in c.items() if k != "dff")
    if metric.startswith("cone:"):
        return nl.comb_depth(metric.split(":", 1)[1])
    raise ValueError(metric)


def _run_engine(case, scratch):
    cdir = os.path.join(CASES, case)
    shutil.copy(os.path.join(cdir, case + ".v"), os.path.join(scratch, case + ".v"))
    open(os.path.join(scratch, "cfg.yaml"), "w").write(CFG)
    prompt = open(os.path.join(cdir, "prompt.txt"), encoding="utf-8",
                  errors="replace").read()
    prompt = prompt.replace("testcase/%s/" % case, "").replace("design/netlist/", "")
    subprocess.run([sys.executable, MAIN, "-config", os.path.join(scratch, "cfg.yaml")],
                   input=prompt, cwd=scratch, capture_output=True, text=True, timeout=900)
    return os.path.join(scratch, case + "_out.v")


def main(argv):
    cases = argv or sorted(METRIC)
    print("%-7s %-10s %8s %8s %8s   %s" %
          ("case", "metric", "orig", "engine", "delta", "improvement"))
    rows = []
    for c in cases:
        if c not in METRIC:
            continue
        metric = METRIC[c]
        orig = indep.parse_file(os.path.join(CASES, c, c + ".v"))
        co = _cost(orig, metric)
        scratch = tempfile.mkdtemp(prefix="bench_")
        try:
            out_v = _run_engine(c, scratch)
            if not os.path.isfile(out_v):
                print("%-7s %-10s   ENGINE PRODUCED NO OUTPUT" % (c, metric))
                continue
            ce = _cost(indep.parse_file(out_v), metric)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        delta = co - ce
        pct = (100.0 * delta / co) if co else 0.0
        tag = "better" if delta > 0 else ("same" if delta == 0 else "WORSE")
        print("%-7s %-10s %8d %8d %8d   %+.1f%% %s" % (c, metric, co, ce, delta, pct, tag))
        rows.append((c, metric, co, ce))
    imp = [r for r in rows if r[3] < r[2]]
    same = [r for r in rows if r[3] == r[2]]
    worse = [r for r in rows if r[3] > r[2]]
    print("\nsummary: %d improved, %d unchanged, %d WORSE (of %d)"
          % (len(imp), len(same), len(worse), len(rows)))
    return 1 if worse else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
