#!/usr/bin/env python3
"""
seq_verify.py  -  SEQUENTIAL equivalence verification (formal, engine-independent).

The combinational checker in yosys_verify.py cuts the design at the DFF boundary
(DFF.Q->input, DFF.D->output) and proves equivalence of that comb view.  That
fails when a transformation changes the DFF instance SET (e.g. a dead flip-flop
is swept, or FFs are merged) -- the two comb views then have different __q/__d
ports and cannot be mitered.  Those cases (test27/29/36) need true SEQUENTIAL
equivalence: keep the flip-flops and prove the two state machines produce the
same outputs for every input sequence.

The independent `indep` parser emits a sequential Verilog (`to_seq_verilog`)
with each DFF modelled as a behavioural register (posedge CK, async active-low
RN reset->0 / SN set->1).  Equivalence is then decided by Yosys, by NAME:

  * equiv_induct  - temporal (k-)induction; PROVES equivalence (sound primary,
                    never falsely passes a broken design).
  * bounded SAT   - by-name sequential miter `sat -seq N -prove-asserts`; finds
                    a concrete distinguishing input sequence -> not_equivalent.

NOTE: `abc dsec gold.aig gate.aig` is deliberately NOT used: ABC pairs primary
I/O and latches POSITIONALLY, so when the engine writes its output netlist with
a different port/DFF order it reports a false 'not equivalent' (this bit
test36 -- proven equivalent once compared by name).  Everything here pairs by
name.  All paths are formal and independent of the cada1043 engine.

Run under WSL/Linux where yosys/abc live:
    python3 harness/seq_verify.py                 # self-checks
    python3 harness/seq_verify.py gold.v gate.v   # compare two netlists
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


def _seq_views(gold_v, gate_v, tmp):
    gv = os.path.join(tmp, "gold_seq.v")
    tv = os.path.join(tmp, "gate_seq.v")
    with open(gv, "w") as fh:
        fh.write(indep.parse_file(gold_v).to_seq_verilog())
    with open(tv, "w") as fh:
        fh.write(indep.parse_file(gate_v).to_seq_verilog())
    return gv, tv


def _run(cmd, timeout, tmp):
    try:
        p = subprocess.run(cmd, cwd=tmp, timeout=timeout, check=False,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.TimeoutExpired:
        return None
    return ((p.stdout or b"") + (p.stderr or b"")).decode("utf-8", "replace")


def _yosys_seq_prove(gv, tv, timeout, tmp):
    # Build two designs, pair them, prove by temporal induction.  async2sync
    # turns $adff async resets into a sync form equiv_induct can reason about
    # (applied to both sides identically, so relative equivalence is preserved).
    script = (
        "read_verilog {gold}; hierarchy -top top_seq; proc; async2sync; "
        "memory; flatten; opt -full; design -stash gold; "
        "read_verilog {gate}; hierarchy -top top_seq; proc; async2sync; "
        "memory; flatten; opt -full; design -stash gate; "
        "design -copy-from gold -as gold top_seq; "
        "design -copy-from gate -as gate top_seq; "
        "equiv_make gold gate equiv; hierarchy -top equiv; "
        "equiv_simple -seq 5; equiv_induct equiv; equiv_status"
    ).format(gold=gv, gate=tv)
    out = _run([YOSYS, "-p", script], timeout, tmp)
    if out is None:
        return "inconclusive", "yosys timeout"
    low = out.lower()
    if "equivalence successfully proven" in low:
        return "equivalent", "yosys equiv_induct proof"
    m = re.search(r"are proven and\s+(\d+)\s+are unproven", low)
    if m:
        unproven = int(m.group(1))
        if unproven == 0:
            return "equivalent", "yosys equiv_induct: 0 unproven"
        return "inconclusive", "yosys equiv_induct: {} unproven".format(unproven)
    if "no such command" in low or "error" in low:
        return "inconclusive", "yosys error"
    return "inconclusive", "yosys inconclusive"


def _yosys_seq_disprove(gv, tv, timeout, tmp, depth=20):
    # Bounded counterexample search: build a by-name sequential miter and look
    # for an assertion violation within `depth` cycles.  A model is a concrete
    # distinguishing input SEQUENCE -> genuinely not_equivalent.  Finding none
    # within the bound proves nothing (could differ deeper), so -> inconclusive.
    # By-name (equiv_make/miter) avoids the port/latch-ORDER pitfalls that make
    # `abc dsec gold.aig gate.aig` (positional pairing) report false negatives.
    script = (
        "read_verilog {gold}; hierarchy -top top_seq; proc; async2sync; "
        "memory; flatten; opt -full; design -stash gold; "
        "read_verilog {gate}; hierarchy -top top_seq; proc; async2sync; "
        "memory; flatten; opt -full; design -stash gate; "
        "design -copy-from gold -as gold top_seq; "
        "design -copy-from gate -as gate top_seq; "
        "miter -equiv -flatten -make_assert gold gate miter; "
        "hierarchy -top miter; sat -seq {depth} -prove-asserts -verify-no-timeout"
    ).format(gold=gv, gate=tv, depth=depth)
    out = _run([YOSYS, "-p", script], timeout, tmp)
    if out is None:
        return "inconclusive", "yosys disprove timeout"
    low = out.lower()
    if "model found" in low and "no model found" not in low:
        return "not_equivalent", "yosys bounded SAT counterexample"
    return "inconclusive", "no counterexample within depth {}".format(depth)


def verify_seq_equiv(gold_v, gate_v, yosys_timeout=300, abc_timeout=300):
    """Sequential equivalence of two gate-level netlists with flip-flops.
    Yosys equiv_induct (by-name, temporal induction) is the sound primary: it
    PROVES equivalence and can never falsely pass a broken design (a real
    difference simply stays "unproven").  When unproven, a bounded sequential
    SAT searches for a concrete distinguishing input sequence to label it
    not_equivalent; if none is found within the bound the verdict is
    inconclusive (flag for manual review), never a silent pass.
    Returns ('equivalent' | 'not_equivalent' | 'inconclusive', detail)."""
    tmp = tempfile.mkdtemp(prefix="cada_seq_")
    try:
        try:
            gv, tv = _seq_views(gold_v, gate_v, tmp)
        except Exception as e:
            return "inconclusive", "indep parse/emit failed: " + repr(e)
        v, d = _yosys_seq_prove(gv, tv, yosys_timeout, tmp)
        if v == "equivalent":
            return v, d
        vd, dd = _yosys_seq_disprove(gv, tv, yosys_timeout, tmp)
        if vd == "not_equivalent":
            return vd, dd
        return "inconclusive", "{}; {}".format(d, dd)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _selftest():
    cases = os.path.normpath(os.path.join(HERE, "..", "testcases", "cases"))
    a = os.path.join(cases, "test21", "test21.v")
    tmp = tempfile.mkdtemp(prefix="cada_st_")
    # break it: flip one gate's function (xor->xnor) -> a real difference that
    # propagates to an output (a D->const rewire may hit a dead FF and stay equiv)
    b = os.path.join(tmp, "broken.v")
    with open(a) as fh:
        s = fh.read()
    b_src = re.sub(r"\bxor\b", "xnor", s, count=1)
    with open(b, "w") as fh:
        fh.write(b_src)
    print("yosys:", subprocess.run([YOSYS, "-V"], capture_output=True,
                                    text=True).stdout.strip())
    print("abc:", _abc_path())
    v1, d1 = verify_seq_equiv(a, a)
    print("[{}] self vs self   -> {} ({})".format(
        "PASS" if v1 == "equivalent" else "FAIL", v1, d1))
    v2, d2 = verify_seq_equiv(a, b)
    print("[{}] self vs broken -> {} ({})".format(
        "PASS" if v2 == "not_equivalent" else "FAIL", v2, d2))
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if (v1 == "equivalent" and v2 == "not_equivalent") else 1


def main():
    if len(sys.argv) == 3:
        v, d = verify_seq_equiv(sys.argv[1], sys.argv[2])
        print("{}  ({})".format(v, d))
        return 0 if v == "equivalent" else 1
    return _selftest()


if __name__ == "__main__":
    sys.exit(main())
