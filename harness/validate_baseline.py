"""
validate_baseline.py - Drive the existing cada1043 agent over the 40 public
testcases (offline, router_only) and judge each case INDEPENDENTLY via indep.py,
producing results/baseline/scorecard.{md,csv}.

It does NOT modify cada1043/ or testcases/. Each case runs in its own scratch
dir that reproduces the contest relative-path layout  testcase/<case>/<case>.v
so the agent's file resolution is exercised exactly as during evaluation.

Per-case checks:
  run_ok      - process exits 0, no traceback / "Internal error", within timeout
  resp_count  - #RESPONSE/#END blocks == non-empty prompt lines, ids paired & monotonic
  out_reloads - <case>_out.v produced and reparses with indep
  equiv       - <case>_out.v combinationally equivalent to <case>.v (the key check)
  count_xcheck- the gate-count response block contains the independently computed totals
  max_block   - largest response block size (flags possible inline dump of huge lists)

Usage:
  python harness/validate_baseline.py [--cases test01,test05] [--timeout 900]
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import indep  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, ".."))
CASES_DIR = os.path.join(REPO, "testcases", "cases")
MAIN_PY = os.path.join(REPO, "cada1043", "src", "main.py")
RESULTS_DIR = os.path.join(REPO, "results", "baseline")

ROUTER_ONLY_CFG = 'provider: "openai"\nagent:\n  mode: "router_only"\n'
BLOCK_RE = re.compile(r"#RESPONSE\s+(\d+)\s*\n(.*?)\n#END\s+(\d+)", re.DOTALL)
LARGE_BLOCK_BYTES = 50_000
VERIFIER = "indep"   # "indep" (pure-Python sim) or "yosys" (external SAT proof)


@dataclass
class CaseResult:
    case: str
    run_ok: bool = False
    timed_out: bool = False
    secs: float = 0.0
    n_prompts: int = 0
    n_blocks: int = 0
    resp_count_ok: bool = False
    out_reloads: Optional[bool] = None
    equiv: str = "n/a"          # yes / no / review / error / n/a
    equiv_detail: str = ""
    count_xcheck: str = "n/a"   # ok / mismatch / n/a
    max_block: int = 0
    notes: List[str] = field(default_factory=list)


def _nonempty_lines(path: str) -> List[str]:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return [ln.strip().lstrip("﻿") for ln in fh if ln.strip()]


def _stage(case: str, scratch: str) -> str:
    """Create <scratch>/testcase/<case>/<case>.v ; return the scratch root."""
    dst_dir = os.path.join(scratch, "testcase", case)
    os.makedirs(dst_dir, exist_ok=True)
    shutil.copy(os.path.join(CASES_DIR, case, f"{case}.v"),
                os.path.join(dst_dir, f"{case}.v"))
    with open(os.path.join(scratch, "router_only.yaml"), "w", encoding="utf-8") as fh:
        fh.write(ROUTER_ONLY_CFG)
    return scratch


def _run_agent(scratch: str, prompt_path: str, timeout: float):
    cfg = os.path.join(scratch, "router_only.yaml")
    with open(prompt_path, "r", encoding="utf-8", errors="replace") as fh:
        stdin_data = fh.read()
    t0 = time.time()
    try:
        proc = subprocess.run(
            [sys.executable, MAIN_PY, "-config", cfg],
            input=stdin_data, cwd=scratch, capture_output=True,
            text=True, timeout=timeout,
        )
        return proc.returncode, proc.stdout, proc.stderr, time.time() - t0, False
    except subprocess.TimeoutExpired as e:
        so, se = e.stdout, e.stderr
        if isinstance(so, bytes):
            so = so.decode("utf-8", "replace")
        if isinstance(se, bytes):
            se = se.decode("utf-8", "replace")
        return None, so or "", se or "", time.time() - t0, True


def _check_blocks(stdout: str, n_prompts: int, res: CaseResult) -> List[tuple]:
    blocks = BLOCK_RE.findall(stdout)
    res.n_blocks = len(blocks)
    ids_ok = all(int(h) == int(t) for h, _, t in blocks)
    seq_ok = [int(h) for h, _, _ in blocks] == list(range(1, len(blocks) + 1))
    res.resp_count_ok = (len(blocks) == n_prompts) and ids_ok and seq_ok
    if not ids_ok:
        res.notes.append("response/end id mismatch")
    if not seq_ok:
        res.notes.append("response ids not 1..N monotonic")
    if blocks:
        res.max_block = max(len(b.encode("utf-8")) for _, b, _ in blocks)
        if res.max_block > LARGE_BLOCK_BYTES:
            res.notes.append(f"large inline block {res.max_block}B (verify big lists go to file)")
    return blocks


def _count_xcheck(case: str, blocks, prompts: List[str], res: CaseResult,
                  orig: indep.Netlist) -> None:
    # locate the "count all gates ... broken down by gate type" prompt
    idx = next((i for i, p in enumerate(prompts)
                if "count all the gates" in p.lower() or
                ("count" in p.lower() and "gate type" in p.lower())), None)
    if idx is None or idx >= len(blocks):
        return
    answer = blocks[idx][1]
    counts = orig.gate_counts()
    total = sum(counts.values())
    # every nonzero per-type number and the total should appear in the answer text
    numbers = [total] + [v for v in counts.values() if v > 0]
    missing = [n for n in numbers if not re.search(rf"\b{n}\b", answer)]
    res.count_xcheck = "ok" if not missing else "mismatch"
    if missing:
        res.notes.append(f"gate-count answer missing numbers {missing[:6]} "
                         f"(indep total={total}, counts={counts})")


def run_case(case: str, timeout: float) -> CaseResult:
    res = CaseResult(case=case)
    case_dir = os.path.join(CASES_DIR, case)
    vpath = os.path.join(case_dir, f"{case}.v")
    prompt_path = os.path.join(case_dir, "prompt.txt")
    prompts = _nonempty_lines(prompt_path)
    res.n_prompts = len(prompts)

    scratch = tempfile.mkdtemp(prefix=f"baseline_{case}_")
    try:
        _stage(case, scratch)
        rc, stdout, stderr, secs, timed_out = _run_agent(scratch, prompt_path, timeout)
        res.secs = round(secs, 2)
        res.timed_out = timed_out

        traceback = "Traceback (most recent call last)" in (stderr or "")
        internal = "Internal error:" in (stdout or "")
        res.run_ok = (not timed_out) and (rc == 0) and (not traceback) and (not internal)
        if timed_out:
            res.notes.append(f"TIMEOUT > {timeout}s")
        if traceback:
            res.notes.append("python traceback on stderr")
        if internal:
            res.notes.append("'Internal error:' in a response block")
        if rc not in (0, None):
            res.notes.append(f"exit code {rc}")

        blocks = _check_blocks(stdout, res.n_prompts, res)

        try:
            orig = indep.parse_file(vpath)
        except Exception as e:
            orig = None
            res.notes.append(f"indep failed to parse INPUT: {e}")

        # output netlist (write request always last; file is <case>_out.v)
        out_v = os.path.join(scratch, f"{case}_out.v")
        if os.path.exists(out_v):
            try:
                out_nl = indep.parse_file(out_v)
                res.out_reloads = True
                if orig is not None and VERIFIER == "yosys":
                    import yosys_verify
                    verdict, detail = yosys_verify.yosys_equiv(vpath, out_v)
                    # When the combinational (DFF-boundary) check is inconclusive
                    # -- typically because the transform changed the DFF instance
                    # set (dead-FF sweep / merge) so the boundary ports no longer
                    # align -- fall back to a true SEQUENTIAL equivalence proof.
                    if verdict == "inconclusive":
                        import seq_verify
                        sv, sd = seq_verify.verify_seq_equiv(vpath, out_v)
                        if sv != "inconclusive":
                            verdict, detail = sv, "seq: " + sd
                        else:
                            detail = "comb: {} ; seq: {}".format(detail, sd)
                    res.equiv = {"equivalent": "yes", "not_equivalent": "no"}.get(
                        verdict, "review")
                    res.equiv_detail = detail
                    if res.equiv in ("review", "no"):
                        res.notes.append("yosys: " + detail)
                elif orig is not None:
                    r = indep.equiv(orig, out_nl)
                    if r.equivalent is True:
                        res.equiv = "yes"
                    elif r.equivalent is False:
                        res.equiv = "no"
                    else:
                        res.equiv = "review"
                    res.equiv_detail = r.detail
                    if res.equiv in ("review", "no"):
                        res.notes.append(r.detail)
            except Exception as e:
                res.out_reloads = False
                res.equiv = "error"
                res.notes.append(f"indep failed to parse OUTPUT: {e}")
        else:
            res.out_reloads = False
            res.notes.append(f"{case}_out.v not produced")

        if orig is not None and blocks:
            _count_xcheck(case, blocks, prompts, res, orig)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return res


def _fmt_md(results: List[CaseResult]) -> str:
    def yn(b):
        return "OK" if b else "X"

    lines = ["# Baseline Scorecard (existing cada1043, router_only, offline)", ""]
    lines.append("| case | run | resp | out reloads | equiv | count xcheck | max block | secs | notes |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for r in results:
        lines.append(
            f"| {r.case} | {yn(r.run_ok)} | {r.n_blocks}/{r.n_prompts} "
            f"{'OK' if r.resp_count_ok else 'X'} | "
            f"{'-' if r.out_reloads is None else yn(r.out_reloads)} | {r.equiv} | "
            f"{r.count_xcheck} | {r.max_block} | {r.secs} | "
            f"{'; '.join(r.notes)} |"
        )
    n = len(results)
    runs = sum(r.run_ok for r in results)
    resp = sum(r.resp_count_ok for r in results)
    eq = sum(r.equiv == "yes" for r in results)
    eq_no = [r.case for r in results if r.equiv == "no"]
    eq_review = [r.case for r in results if r.equiv == "review"]
    eq_err = [r.case for r in results if r.equiv == "error"]
    cx_bad = [r.case for r in results if r.count_xcheck == "mismatch"]
    crashed = [r.case for r in results if not r.run_ok]
    slowest = sorted(results, key=lambda r: r.secs, reverse=True)[:5]
    lines += [
        "", "## Summary", "",
        f"- cases: {n}",
        f"- clean run: {runs}/{n}",
        f"- response-count ok: {resp}/{n}",
        f"- equivalence yes: {eq}/{n}",
        f"- equivalence NO (functional break): {eq_no or 'none'}",
        f"- equivalence review (boundary/rename mismatch): {eq_review or 'none'}",
        f"- equivalence error (parse fail): {eq_err or 'none'}",
        f"- gate-count cross-check mismatch: {cx_bad or 'none'}",
        f"- crashed / not clean: {crashed or 'none'}",
        "- slowest: " + ", ".join(f"{r.case}={r.secs}s" for r in slowest),
        "",
        ("Notes: equivalence verified FORMALLY (ABC cec on a by-name miter, with a "
         "sequential equiv_induct fallback for DFF-set-change cases) -- a proof, not "
         "simulation." if VERIFIER == "yosys" else
         "Notes: equivalence on large designs is high-confidence random simulation, not "
         "a proof (run with --verifier yosys + a bundled abc for a formal proof)."),
        "'review' means the output's PI/PO/DFF boundary net set differs from the input "
        "(often a legitimate rename) and needs manual confirmation.",
    ]
    return "\n".join(lines) + "\n"


def _fmt_csv(results: List[CaseResult]) -> str:
    rows = ["case,run_ok,resp_count_ok,n_blocks,n_prompts,out_reloads,equiv,count_xcheck,max_block,secs,timed_out,notes"]
    for r in results:
        notes = (";".join(r.notes)).replace(",", " ")
        rows.append(
            f"{r.case},{int(r.run_ok)},{int(r.resp_count_ok)},{r.n_blocks},{r.n_prompts},"
            f"{'' if r.out_reloads is None else int(r.out_reloads)},{r.equiv},{r.count_xcheck},"
            f"{r.max_block},{r.secs},{int(r.timed_out)},{notes}"
        )
    return "\n".join(rows) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="", help="comma list e.g. test01,test05 (default: all)")
    ap.add_argument("--timeout", type=float, default=900.0, help="per-case wall timeout (s)")
    ap.add_argument("--assert", dest="do_assert", action="store_true",
                    help="exit non-zero if any case crashes or shows a confirmed "
                         "functional break (equiv=no) - use as a CI regression gate")
    ap.add_argument("--verifier", choices=("indep", "yosys"), default="indep",
                    help="equivalence oracle: 'indep' (pure-Python sim, no deps) or "
                         "'yosys' (external SAT proof; run under WSL/Linux with yosys)")
    args = ap.parse_args(argv)
    global VERIFIER
    VERIFIER = args.verifier

    if args.cases:
        cases = [c.strip() for c in args.cases.split(",") if c.strip()]
    else:
        cases = sorted(d for d in os.listdir(CASES_DIR)
                       if re.fullmatch(r"test\d+", d))

    os.makedirs(RESULTS_DIR, exist_ok=True)
    results: List[CaseResult] = []
    for case in cases:
        print(f"[run] {case} ...", flush=True)
        r = run_case(case, args.timeout)
        results.append(r)
        print(f"      run={r.run_ok} resp={r.n_blocks}/{r.n_prompts} "
              f"equiv={r.equiv} count={r.count_xcheck} {r.secs}s "
              f"{'| ' + '; '.join(r.notes) if r.notes else ''}", flush=True)

    md = _fmt_md(results)
    with open(os.path.join(RESULTS_DIR, "scorecard.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    with open(os.path.join(RESULTS_DIR, "scorecard.csv"), "w", encoding="utf-8") as fh:
        fh.write(_fmt_csv(results))
    print("\n" + md)
    print(f"wrote {os.path.join(RESULTS_DIR, 'scorecard.md')}")

    breaks = [r.case for r in results if r.equiv == "no"]
    crashed = [r.case for r in results if not r.run_ok]
    bad_resp = [r.case for r in results if not r.resp_count_ok]
    violations = bool(breaks or crashed or bad_resp)
    if violations:
        print("INVARIANT VIOLATED -> functional breaks: {} | crashed: {} | "
              "bad response count: {}".format(breaks or "none", crashed or "none",
                                              bad_resp or "none"))
    else:
        print("INVARIANT OK -> no functional breaks, no crashes, all response counts correct")
    if args.do_assert and violations:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
