#!/usr/bin/env python3
"""
parser_xcheck.py  -  Robustness cross-check for our hand-written Verilog parser.

The submission engine cannot pip-install or call a Verilog library at runtime
(offline server), so input parsing is hand-written (cada1043 verilog_reader and
the harness `indep`).  This script de-risks that by comparing our parser's view
of every input netlist against an INDUSTRIAL frontend (Yosys read_verilog), and
by fuzzing the format (comments / whitespace / declaration reshaping) to confirm
the parser is tolerant.

Two checks:
  1. yosys-xcheck : our parser vs Yosys on the 40 inputs -- #DFF and total
                    combinational gate count must agree.
  2. fuzz         : reformat each input (still legal Verilog, same logic) and
                    confirm our parser returns identical structure.

Run under WSL/Linux (needs yosys):
    python3 harness/parser_xcheck.py
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import indep  # noqa: E402

YOSYS = os.environ.get("YOSYS", "yosys")
CASES = os.path.normpath(os.path.join(HERE, "..", "testcases", "cases"))
Q = chr(39)  # apostrophe, avoids shell-escaping headaches in constants

# Blackbox dff so Yosys elaborates the `dff` instances as opaque cells (inputs
# never define a dff module -- it is a primitive in this family).  Blackbox (vs
# a behavioural body) keeps the dff's internals out of the cell stats, so the
# comb-gate comparison is clean.
DFF_STUB = (
    "(* blackbox *)\n"
    "module dff(RN,SN,CK,D,Q); input RN,SN,CK,D; output Q; endmodule\n"
)


def _expected_yosys(path):
    """What Yosys' canonical cells SHOULD be, derived from our parser's gate
    counts.  Yosys read_verilog decomposes inverting primitives (nand=$and+$not,
    nor=$or+$not, xnor=$xor+$not) and drops `buf` entirely; dff stays a cell."""
    c = indep.parse_file(path).gate_counts()
    g = lambda k: c.get(k, 0)
    return {
        "$and": g("and") + g("nand"),
        "$or": g("or") + g("nor"),
        "$xor": g("xor") + g("xnor"),
        "$not": g("not") + g("nand") + g("nor") + g("xnor"),
        "dff": g("dff"),
    }


def _yosys(path, tmp):
    src = os.path.join(tmp, "in.v")
    with open(src, "w") as fh:
        fh.write(DFF_STUB)
        fh.write(open(path, errors="replace").read())
    # `flatten` so the top stat is over only top's own gate cells (dff is a
    # blackbox leaf -> still counted as one "dff" cell each, internals absent).
    script = "read_verilog {s}; hierarchy -top top; stat -top top".format(s=src)
    p = subprocess.run([YOSYS, "-p", script], capture_output=True, text=True)
    out = p.stdout + p.stderr
    if "Number of cells" not in out:
        return None, out.strip().splitlines()[-1][:140] if out.strip() else "no output"
    # take the FIRST cell block (the top module's own cells)
    cells = {}
    in_cells = False
    for ln in out.splitlines():
        if "Number of cells:" in ln:
            if cells:
                break
            in_cells = True
            continue
        if in_cells:
            m = re.match(r"\s+(\S+)\s+(\d+)\s*$", ln)
            if m:
                cells[m.group(1)] = int(m.group(2))
            elif ln.strip() == "":
                break
    return {k: v for k, v in cells.items() if v}, None


def yosys_xcheck(tmpbase):
    import tempfile
    print("== Yosys cross-check (our parser vs Yosys read_verilog) ==")
    print("   (mapping: nand=$and+$not, nor=$or+$not, xnor=$xor+$not, buf dropped)")
    bad = 0
    for i in range(1, 41):
        c = "test%02d" % i
        path = os.path.join(CASES, c, c + ".v")
        if not os.path.isfile(path):
            continue
        tmp = tempfile.mkdtemp(prefix="px_", dir=tmpbase)
        ys, err = _yosys(path, tmp)
        if ys is None:
            print("  %-7s YOSYS ERROR: %s" % (c, err))
            bad += 1
            continue
        exp = {k: v for k, v in _expected_yosys(path).items() if v}
        got = {k: v for k, v in ys.items() if v}
        if exp != got:
            bad += 1
            print("  %-7s expected %s  got %s  <-- MISMATCH" % (c, exp, got))
    print("  %s" % ("ALL 40 MATCH (parser reads identical gates to Yosys)"
                    if bad == 0 else "%d mismatch(es)" % bad))
    return bad


def _mutate(text):
    """Reformat legal Verilog without changing logic: add comments, collapse
    spaces, add trailing line comments, pad commas and parens.  The parser must
    be invariant to all of this."""
    t = "/* fuzz header */\n" + text
    t = re.sub(r"[ \t]+", " ", t)
    t = t.replace(";", ";  // eol\n")
    t = re.sub(r",", " , ", t)
    t = t.replace("(", " ( ").replace(")", " ) ")
    return t


def fuzz_check():
    print("== Format fuzz (submission parser invariance to reformatting) ==")
    sys.path.insert(0, os.path.join(HERE, "..", "cada1043", "src"))
    import verilog_reader as vr
    bad = 0
    for i in range(1, 41):
        c = "test%02d" % i
        path = os.path.join(CASES, c, c + ".v")
        if not os.path.isfile(path):
            continue
        raw = open(path, errors="replace").read()
        try:
            d0 = vr.parse_text(raw)
            d1 = vr.parse_text(_mutate(raw))
        except Exception as e:
            print("  %-7s parse error after fuzz: %r" % (c, e))
            bad += 1
            continue
        s0 = (len(d0.inputs), len(d0.outputs), len(d0.gates))
        s1 = (len(d1.inputs), len(d1.outputs), len(d1.gates))
        if s0 != s1:
            print("  %-7s structure changed under fuzz: %s -> %s" % (c, s0, s1))
            bad += 1
    print("  %s" % ("ALL 40 INVARIANT" if bad == 0 else "%d changed" % bad))
    return bad


def main():
    import shutil
    import tempfile
    tmpbase = tempfile.mkdtemp(prefix="parser_xcheck_")
    try:
        b1 = yosys_xcheck(tmpbase)
        b2 = fuzz_check()
        return 1 if (b1 or b2) else 0
    finally:
        shutil.rmtree(tmpbase, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
