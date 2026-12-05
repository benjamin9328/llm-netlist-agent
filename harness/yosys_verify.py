#!/usr/bin/env python3
"""
yosys_verify.py  -  Trustworthy, external-tool equivalence verification.

Both checkers below are FORMAL (a real proof, not simulation) and INDEPENDENT
of the engine: the independent `indep` parser emits a DFF-cut combinational
Verilog (DFF.Q->__q input, DFF.D->__d output), and an external prover decides
combinational equivalence around the DFF boundary (Q30):

  * Yosys  - native Verilog frontend + output miter + SAT.  Robust, but its
             monolithic SAT is slow on very large designs.
  * ABC    - `cec` (AIG-based combinational eq.).  Fast on large designs.

`verify_equiv` runs Yosys first (short timeout) and falls back to ABC cec when
Yosys times out or is inconclusive -> fast AND trustworthy across all sizes.

Run under WSL/Linux where yosys/abc live:
    python3 harness/yosys_verify.py                 # self-checks
    python3 harness/yosys_verify.py a.v b.v         # compare two netlists
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import indep                       # noqa: E402  (independent parser, no engine)

YOSYS = os.environ.get("YOSYS", "yosys")


def _abc_path():
    env = os.environ.get("CADA_ABC")
    if env and os.path.isfile(env):
        return env
    p = shutil.which("abc")
    if p:
        return p
    cand = os.path.normpath(os.path.join(HERE, "..", "cada1043", "bin", "abc"))
    return cand if os.path.isfile(cand) else None


def _write_views(gold_v, gate_v, tmp):
    gv = os.path.join(tmp, "gold.v")
    tv = os.path.join(tmp, "gate.v")
    with open(gv, "w") as fh:
        fh.write(indep.parse_file(gold_v).to_comb_verilog())
    with open(tv, "w") as fh:
        fh.write(indep.parse_file(gate_v).to_comb_verilog())
    return gv, tv


def _yosys_prove(gv, tv, timeout, tmp):
    script = (
        "read_verilog {gold}; prep -flatten -top top_comb; design -stash gold; "
        "read_verilog {gate}; prep -flatten -top top_comb; design -stash gate; "
        "design -copy-from gold -as gold top_comb; "
        "design -copy-from gate -as gate top_comb; "
        "miter -equiv -flatten -make_assert gold gate miter; "
        "hierarchy -top miter; sat -prove-asserts miter"
    ).format(gold=gv, gate=tv)
    try:
        p = subprocess.run([YOSYS, "-p", script], cwd=tmp, timeout=timeout,
                           check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.TimeoutExpired:
        return "inconclusive", "yosys timeout"
    low = ((p.stdout or b"") + (p.stderr or b"")).decode("utf-8", "replace").lower()
    if "no model found: success" in low:
        return "equivalent", "yosys SAT proof"
    if "model found" in low or "failed" in low:
        return "not_equivalent", "yosys found a distinguishing input"
    return "inconclusive", "yosys inconclusive"


def _miter_dprove(gv, tv, timeout, tmp):
    """Robust, fast combinational equivalence at the DFF boundary.

    Yosys builds a miter connecting same-named ports (by NAME -- immune to
    write_aiger reordering its I/O, which silently mispairs the cut __q/__d
    lines and produced FALSE 'not equivalent' verdicts when the engine writes
    its netlist in a different order).  Undriven / floating nets are tied to 0
    consistently in BOTH designs (`setundef -undriven -zero`) -- this matches
    indep.equiv's shared-float semantics and, crucially, stops the miter from
    collapsing to a trivial AIG (a `$anyseq` float otherwise degenerates it into
    a bogus SAT).  The single-output miter is handed to ABC `dprove`:
    UNSAT => equivalent, SAT => not_equivalent.  ~1s even on 40k-gate designs."""
    abc = _abc_path()
    if abc is None:
        return "inconclusive", "no abc"
    m = os.path.join(tmp, "miter.aig")
    # Light frontend only (comb views are pure structural gates -- no `proc`
    # needed, and `prep`/`opt` are slow on big designs; ABC does the heavy
    # optimisation in dprove).  This cut the test35 build from >200s to ~28s.
    script = (
        "read_verilog {gold}; hierarchy -top top_comb; flatten; "
        "setundef -undriven -zero; design -stash gold; "
        "read_verilog {gate}; hierarchy -top top_comb; flatten; "
        "setundef -undriven -zero; design -stash gate; "
        "design -copy-from gold -as gold top_comb; "
        "design -copy-from gate -as gate top_comb; "
        "miter -equiv -flatten gold gate m; hierarchy -top m; flatten; "
        "setundef -undriven -zero; techmap; aigmap; write_aiger {m}"
    ).format(gold=gv, gate=tv, m=m)
    try:
        subprocess.run([YOSYS, "-p", script], cwd=tmp, timeout=timeout,
                       check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.TimeoutExpired:
        return "inconclusive", "yosys miter timeout"
    if not os.path.isfile(m):
        return "inconclusive", "miter build failed"
    try:
        p = subprocess.run([abc, "-c", "read {}; dprove".format(m)], cwd=tmp,
                           timeout=timeout, check=False,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.TimeoutExpired:
        return "inconclusive", "abc dprove timeout"
    low = ((p.stdout or b"") + (p.stderr or b"")).decode("utf-8", "replace").lower()
    if "unsatisfiable" in low:
        return "equivalent", "by-name miter + abc dprove: UNSAT"
    if "satisfiable" in low:
        return "not_equivalent", "by-name miter + abc dprove: SAT"
    return "inconclusive", "abc dprove inconclusive"


def _dff_sets_match(gold_v, gate_v):
    """True iff the two netlists share the same DFF instance-name set.  When
    they differ (dead-FF sweep / merge) the comb-boundary __q/__d ports no
    longer line up -- those cases need the sequential prover, not this one."""
    try:
        ga = {d.name for d in indep.parse_file(gold_v).dffs}
        gb = {d.name for d in indep.parse_file(gate_v).dffs}
    except Exception:
        return True   # let the prover decide
    return ga == gb


def verify_equiv(gold_v, gate_v, abc_timeout=300, yosys_timeout=300):
    """Combinational equivalence (Q30) at the DFF boundary.

    Primary path is a BY-NAME Yosys miter proved by ABC `dprove` (see
    _miter_dprove): fast and robust to write_aiger's I/O reordering, which a
    positional ABC `cec` would mispair into FALSE 'not equivalent' verdicts.
    When the two designs have DIFFERENT DFF instance sets (dead-FF sweep / FF
    merge) the comb boundary can't be aligned -> 'inconclusive', so the caller
    escalates to the sequential prover (seq_verify).  Falls back to Yosys SAT
    on the by-name miter if `dprove` is inconclusive.
    Returns ('equivalent' | 'not_equivalent' | 'inconclusive', detail)."""
    if not _dff_sets_match(gold_v, gate_v):
        return "inconclusive", "DFF instance sets differ; needs sequential equivalence"
    tmp = tempfile.mkdtemp(prefix="cada_verify_")
    try:
        try:
            gv, tv = _write_views(gold_v, gate_v, tmp)
        except Exception as e:
            return "inconclusive", "indep parse/emit failed: " + repr(e)
        v, d = _miter_dprove(gv, tv, abc_timeout, tmp)
        if v in ("equivalent", "not_equivalent"):
            return v, d
        # dprove inconclusive -> by-name Yosys SAT (also order-independent)
        vy, dy = _yosys_prove(gv, tv, yosys_timeout, tmp)
        if vy in ("equivalent", "not_equivalent"):
            return vy, dy
        return "inconclusive", "{}; {}".format(d, dy)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# back-compat alias
yosys_equiv = verify_equiv


def _selftest():
    cases = os.path.normpath(os.path.join(HERE, "..", "testcases", "cases"))
    a = os.path.join(cases, "test21", "test21.v")
    tmp = tempfile.mkdtemp(prefix="cada_yt_")
    b = os.path.join(tmp, "broken.v")
    with open(a) as fh:
        s = fh.read()
    with open(b, "w") as fh:
        fh.write(re.sub(r"\bnand\b", "nor", s, count=1))
    print("yosys:", subprocess.run([YOSYS, "-V"], capture_output=True, text=True).stdout.strip())
    print("abc:", _abc_path())
    v1, d1 = verify_equiv(a, a)
    print("[{}] self vs self -> {} ({})".format("PASS" if v1 == "equivalent" else "FAIL", v1, d1))
    v2, d2 = verify_equiv(a, b)
    print("[{}] self vs broken -> {} ({})".format("PASS" if v2 == "not_equivalent" else "FAIL", v2, d2))
    return 0 if (v1 == "equivalent" and v2 == "not_equivalent") else 1


def main():
    if len(sys.argv) == 3:
        v, d = verify_equiv(sys.argv[1], sys.argv[2])
        print("{}  ({})".format(v, d))
        return 0 if v == "equivalent" else 1
    return _selftest()


if __name__ == "__main__":
    sys.exit(main())
