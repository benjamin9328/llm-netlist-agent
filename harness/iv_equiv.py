#!/usr/bin/env python3
"""
iv_equiv.py  -  Independent combinational-equivalence cross-check via Icarus
Verilog (iverilog/vvp), a 4-state event simulator wholly independent of Yosys,
ABC and our own `indep` evaluator.

It builds the DFF-boundary combinational view of two netlists (indep.to_comb_
verilog), instantiates BOTH in one self-checking testbench, drives the shared
inputs (PI bits + cut DFF.Q lines) with the same random stimulus, and reports
the first vector on which any output (PO bit or cut DFF.D line) differs.

This is a TIE-BREAKER oracle: when the formal flow (Yosys->AIG->ABC cec) and the
Python simulator (indep.equiv) disagree, a third independent simulator decides
whether a counterexample is real.  Simulation can only DISPROVE (find a
mismatch) or give confidence (none found over N vectors); it is not a proof.

Gate instance names are rewritten to collision-free `__gN`: the engine may name
a gate identically to its output net (e.g. `nor u_1(u_1,...)`), which is legal
Verilog but makes iverilog reject the file.

Run under WSL/Linux:
    python3 harness/iv_equiv.py gold.v gate.v [vectors]
"""
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import indep  # noqa: E402

IVERILOG = os.environ.get("IVERILOG", "iverilog")
VVP = os.environ.get("VVP", "vvp")
_GATE_RE = re.compile(r"\b(and|or|nand|nor|xor|xnor|not|buf)\s+\S+\(")


def _safe_view(path: str, modname: str) -> str:
    """Comb view with the module renamed and every gate instance given a unique
    collision-free name (engine may reuse the output-net name as the instance
    name, which iverilog rejects)."""
    v = indep.parse_file(path).to_comb_verilog()
    v = v.replace("module top_comb(", "module %s(" % modname)
    cnt = [0]

    def repl(m):
        cnt[0] += 1
        return "%s __g%d(" % (m.group(1), cnt[0])

    return _GATE_RE.sub(repl, v)


def _ports(view: str):
    hdr = re.search(r"module \w+\(([^)]*)\)", view).group(1)
    order = [p.strip() for p in hdr.split(",")]
    inp, outp = {}, {}
    for ln in view.splitlines():
        m = re.match(r"\s*(input|output)\s+(?:\[(\d+):0\]\s+)?(\S+);", ln)
        if m:
            w = int(m.group(2)) if m.group(2) else 0
            (inp if m.group(1) == "input" else outp)[m.group(3)] = w
    ins = [p for p in order if p in inp]
    outs = [p for p in order if p in outp]
    return order, inp, outp, ins, outs


def _testbench(order, inp, outp, ins, outs, vectors):
    dollar = chr(36)  # build "$random" at runtime so no shell expands it
    tb = ["module tb;"]
    for n in ins:
        tb.append("  reg %s%s;" % ("[%d:0] " % inp[n] if inp[n] else "", n))
    for n in outs:
        w = "[%d:0] " % outp[n] if outp[n] else ""
        tb.append("  wire %s%s_g, %s_o;" % (w, n, n))

    def conn(suf):
        return ", ".join(".%s(%s%s)" % (p, p, suf if p in outp else "")
                         for p in order)

    tb.append("  top_comb_g G(%s);" % conn("_g"))
    tb.append("  top_comb_o O(%s);" % conn("_o"))
    tb.append("  integer i; reg bad;")
    tb.append("  initial begin bad = 0;")
    tb.append("    for (i = 0; i < %d; i = i + 1) begin" % vectors)
    for n in ins:
        tb.append("      %s = %srandom;" % (n, dollar))
    cmp = " || ".join("(%s_g !== %s_o)" % (n, n) for n in outs)
    tb.append("      #1; if (%s) begin $display(\"MISMATCH vec %%0d\", i); "
              "bad = 1; i = %d; end" % (cmp, vectors))
    tb.append("    end")
    tb.append("    if (!bad) $display(\"MATCH over %d vectors\");" % vectors)
    tb.append("    $finish; end")
    tb.append("endmodule")
    return "\n".join(tb)


def iv_equiv(gold_v, gate_v, vectors=50000, timeout=600):
    """Return ('match' | 'mismatch' | 'error', detail)."""
    tmp = tempfile.mkdtemp(prefix="cada_iv_")
    try:
        gv = _safe_view(gold_v, "top_comb_g")
        ov = _safe_view(gate_v, "top_comb_o")
        order, inp, outp, ins, outs = _ports(gv)
        gp = os.path.join(tmp, "g.v")
        op = os.path.join(tmp, "o.v")
        tbp = os.path.join(tmp, "tb.v")
        sim = os.path.join(tmp, "sim")
        open(gp, "w").write(gv)
        open(op, "w").write(ov)
        open(tbp, "w").write(_testbench(order, inp, outp, ins, outs, vectors))
        r = subprocess.run([IVERILOG, "-o", sim, gp, op, tbp],
                           capture_output=True, text=True)
        if r.returncode != 0:
            return "error", "iverilog: " + (r.stderr or r.stdout)[:300]
        r = subprocess.run([VVP, sim], capture_output=True, text=True,
                           timeout=timeout)
        out = (r.stdout or "") + (r.stderr or "")
        if "MISMATCH" in out:
            return "mismatch", out.strip().splitlines()[-1]
        if "MATCH over" in out:
            return "match", out.strip().splitlines()[-1]
        return "error", out.strip()[-200:]
    except subprocess.TimeoutExpired:
        return "error", "vvp timeout"
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    if len(sys.argv) >= 3:
        n = int(sys.argv[3]) if len(sys.argv) > 3 else 50000
        v, d = iv_equiv(sys.argv[1], sys.argv[2], vectors=n)
        print("{}  ({})".format(v, d))
        return 0 if v == "match" else 1
    print("usage: iv_equiv.py gold.v gate.v [vectors]")
    return 2


if __name__ == "__main__":
    sys.exit(main())
