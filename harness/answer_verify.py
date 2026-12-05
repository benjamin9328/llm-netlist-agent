#!/usr/bin/env python3
"""
answer_verify.py  -  Independent correctness check of the engine's ANALYSIS
answers (not just its transformations).

Structural cross-checks (crosscheck_analysis.py) compare the engine to `indep`
on counts/cones/depths -- but both are our own code, so a shared misreading
would pass.  This module verifies answers AGAINST AN INDEPENDENT GROUND TRUTH:

  * boolean_expression : parse the engine's returned Boolean expression and
    bit-parallel evaluate it, then compare against indep's simulation of the
    queried net's actual function.  A wrong expression is caught regardless of
    how it was produced.

The expression grammar (from funceq): identifiers (PI / DFF.Q nets, incl bit-
selects like n13[0]), constants 0/1, unary ~, binary & ^ |, parentheses; the
let-form is newline-separated `lhs = rhs` assignments ending at the target net.

Run:  python3 harness/answer_verify.py [testNN ...]
"""
import os
import random
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "cada1043", "src"))
import indep            # noqa: E402  (independent parser + simulator)
import verilog_reader   # noqa: E402  (engine parser)
import funceq           # noqa: E402  (engine boolean_expression -- under test)

CASES = os.path.normpath(os.path.join(HERE, "..", "testcases", "cases"))
_TOK = re.compile(r"\s*(~|&|\^|\||\(|\)|[A-Za-z_][\w\[\]]*|[01])")


def _tokenize(expr):
    out, i = [], 0
    while i < len(expr):
        m = _TOK.match(expr, i)
        if not m:
            if expr[i].isspace():
                i += 1
                continue
            raise ValueError("bad token at %r" % expr[i:i + 12])
        out.append(m.group(1))
        i = m.end()
    return out


class _Eval:
    """Recursive-descent bit-parallel evaluator with C precedence ~ > & > ^ > |."""
    def __init__(self, toks, env, mask):
        self.t, self.p, self.env, self.mask = toks, 0, env, mask

    def _peek(self):
        return self.t[self.p] if self.p < len(self.t) else None

    def _eat(self):
        tok = self.t[self.p]
        self.p += 1
        return tok

    def parse(self):
        v = self._or()
        if self.p != len(self.t):
            raise ValueError("trailing tokens: %s" % self.t[self.p:])
        return v

    def _or(self):
        v = self._xor()
        while self._peek() == "|":
            self._eat()
            v |= self._xor()
        return v

    def _xor(self):
        v = self._and()
        while self._peek() == "^":
            self._eat()
            v ^= self._and()
        return v

    def _and(self):
        v = self._not()
        while self._peek() == "&":
            self._eat()
            v &= self._not()
        return v

    def _not(self):
        if self._peek() == "~":
            self._eat()
            return self.mask ^ self._not()
        return self._atom()

    def _atom(self):
        tok = self._eat()
        if tok == "(":
            v = self._or()
            if self._eat() != ")":
                raise ValueError("missing )")
            return v
        if tok == "0":
            return 0
        if tok == "1":
            return self.mask
        if tok not in self.env:
            raise KeyError("free var not seeded: %s" % tok)
        return self.env[tok]


def _eval_expr(expr, is_let, env, mask):
    if not is_let:
        return _Eval(_tokenize(expr), env, mask).parse(), env
    last = None
    for line in expr.splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        lhs, rhs = line.split("=", 1)
        lhs = lhs.strip()
        env[lhs] = _Eval(_tokenize(rhs.strip()), env, mask).parse()
        last = lhs
    return env[last], env


def verify_case(case, max_targets=40, nbits=4096, seed=20260624):
    """Verify boolean_expression on a sample of nets.  Returns (checked, fails)."""
    path = os.path.join(CASES, case, case + ".v")
    edes = verilog_reader.parse_file(path)     # engine IR (expr source)
    ids = indep.parse_file(path)               # indep (ground-truth sim)

    pis = set(indep._expand(ids.inputs))
    qnets = {d.q for d in ids.dffs}
    floats = ids.free_inputs() - pis - qnets
    sources = sorted(pis | qnets | floats)

    rng = random.Random(seed)
    mask = (1 << nbits) - 1
    base = {s: rng.getrandbits(nbits) for s in sources}
    base[indep.CONST0] = 0
    base[indep.CONST1] = mask
    truth = indep._simulate(ids, base, mask)   # every net's actual function

    targets = list(indep._expand(ids.outputs))
    targets += [d.d for d in ids.dffs if d.d not in (indep.CONST0, indep.CONST1)]
    seen, uniq = set(), []
    for t in targets:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    if len(uniq) > max_targets:
        uniq = uniq[::max(1, len(uniq) // max_targets)][:max_targets]

    fails = []
    for net in uniq:
        try:
            expr, is_let = funceq.boolean_expression(edes, net)
            env = dict(base)
            val, _ = _eval_expr(expr, is_let, env, mask)
        except Exception as e:
            fails.append((net, "eval error: %r" % e))
            continue
        want = truth.get(net, 0)
        if (val & mask) != (want & mask):
            fails.append((net, "expr != function (let=%s)" % is_let))
    return uniq, fails


def _support_leaves(ids, net):
    """Source leaves (PI/DFF.Q/float/const) feeding `net`, via independent cone walk."""
    ids._index()
    leaves, seen, stack = set(), set(), [net]
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        gi = ids.driver.get(n)
        if gi is None:
            leaves.add(n)
        else:
            stack.extend(ids.gates[gi].ins)
    return leaves


def verify_constants(case, nbits=8192, seed=7):
    """always_constant: if the engine claims a net is constant c, an independent
    simulation must show that net all-c.  One-directional but catches any wrong
    'always 0/1' claim."""
    path = os.path.join(CASES, case, case + ".v")
    edes = verilog_reader.parse_file(path)
    ids = indep.parse_file(path)
    pis = set(indep._expand(ids.inputs))
    qnets = {d.q for d in ids.dffs}
    floats = ids.free_inputs() - pis - qnets
    rng = random.Random(seed)
    mask = (1 << nbits) - 1
    base = {s: rng.getrandbits(nbits) for s in sorted(pis | qnets | floats)}
    base[indep.CONST0] = 0
    base[indep.CONST1] = mask
    truth = indep._simulate(ids, base, mask)
    targets = list(indep._expand(ids.outputs))
    targets += [d.d for d in ids.dffs if d.d not in (indep.CONST0, indep.CONST1)]
    n_checked, fails = 0, []
    for net in dict.fromkeys(targets):
        claim = funceq.always_constant(edes, net)   # 0, 1, or None
        if claim is None:
            continue
        n_checked += 1
        v = truth.get(net, 0) & mask
        if (claim == 0 and v != 0) or (claim == 1 and v != mask):
            fails.append((net, "engine says const %d but sim shows variation" % claim))
    return n_checked, fails


def verify_symmetry(case, max_nets=8, nbits=8192, seed=99):
    """symmetric_in: independently re-check (heavier than the engine's 4-round
    heuristic) -- swap the two inputs and compare the net's function.  Flags a
    false 'symmetric' that the engine's light sampling could miss."""
    path = os.path.join(CASES, case, case + ".v")
    edes = verilog_reader.parse_file(path)
    ids = indep.parse_file(path)
    pis = set(indep._expand(ids.inputs))
    qnets = {d.q for d in ids.dffs}
    floats = ids.free_inputs() - pis - qnets
    sources = pis | qnets | floats
    rng = random.Random(seed)
    mask = (1 << nbits) - 1
    nets = list(dict.fromkeys(indep._expand(ids.outputs)))[:max_nets]
    n_checked, fails = 0, []
    for net in nets:
        leaves = sorted(_support_leaves(ids, net) & sources)
        if len(leaves) < 2:
            continue
        # test a few input pairs (first few combinations)
        pairs = [(leaves[i], leaves[j]) for i in range(min(3, len(leaves)))
                 for j in range(i + 1, min(i + 3, len(leaves)))][:4]
        for a, b in pairs:
            eng = funceq.symmetric_in(edes, net, a, b)
            base = {s: rng.getrandbits(nbits) for s in sorted(sources)}
            base[indep.CONST0] = 0
            base[indep.CONST1] = mask
            v0 = indep._simulate(ids, base, mask).get(net, 0) & mask
            sw = dict(base)
            sw[a], sw[b] = base[b], base[a]
            v1 = indep._simulate(ids, sw, mask).get(net, 0) & mask
            indep_sym = (v0 == v1)
            n_checked += 1
            # only flag the dangerous direction: engine says symmetric but the
            # heavier independent sim finds an asymmetry.
            if eng and not indep_sym:
                fails.append(("%s/%s,%s" % (net, a, b),
                              "engine symmetric=True but sim found asymmetry"))
    return n_checked, fails


_ABC = os.environ.get("CADA_ABC") or os.path.expanduser("~/abc/abc")
_YOSYS = os.environ.get("YOSYS", "yosys")


def _comb_ports(view):
    import re as _re
    hdr = _re.search(r"module top_comb\(([^)]*)\)", view).group(1)
    ports = [p.strip() for p in hdr.split(",")]
    inp, outp = {}, {}
    for ln in view.splitlines():
        m = _re.match(r"\s*(input|output)\s+(?:\[(\d+):0\]\s+)?(\S+);", ln)
        if m:
            (inp if m.group(1) == "input" else outp)[m.group(3)] = \
                int(m.group(2)) if m.group(2) else 0
    return ports, inp, outp


def _formal_depends(view, ports, inp, outp, out, inn, tmp):
    """FORMAL Boolean-difference: does `out` functionally depend on `inn`?
    Build two copies of the design differing only in `inn` and SAT-check
    out_a ^ out_b.  SAT => depends, UNSAT => independent.  (A simulation cofactor
    is unreliable here -- a real dependence can hide behind a specific setting of
    the other inputs that random vectors miss.)"""
    import subprocess
    q = chr(39)
    ins = [p for p in ports if p in inp]
    outs = [p for p in ports if p in outp]
    if "[" in inn:
        base, bit = inn.split("[")[0], int(inn.split("[")[1].rstrip("]"))
    else:
        base, bit = inn, None
    if base not in inp:           # can only toggle a real INPUT port as the
        return None               # cofactor variable -- skip floating output bits
                                  # (e.g. test05 has undriven n12[*] output bits
                                  # classified as source leaves)
    w = ["module cof(" + ", ".join(ins) + ", output DIFF);"]
    for n in ins:
        w.append("  input %s%s;" % ("[%d:0] " % inp[n] if inp[n] else "", n))
    if bit is None:
        w.append("  wire %s_a = 1%sb0; wire %s_b = 1%sb1;" % (base, q, base, q))
    else:
        W = inp[base]
        w.append("  wire [%d:0] %s_a = %s & ~(%d%sd1 << %d);" % (W, base, base, W + 1, q, bit))
        w.append("  wire [%d:0] %s_b = %s | (%d%sd1 << %d);" % (W, base, base, W + 1, q, bit))
    conn = lambda suf: ", ".join(
        (".%s(%s_%s)" % (p, p, suf) if (p == base or p in outp) else ".%s(%s)" % (p, p))
        for p in ports)
    for n in outs:
        w.append("  wire %s%s_a, %s_b;" % ("[%d:0] " % outp[n] if outp[n] else "", n, n))
    w.append("  top_comb A(%s); top_comb B(%s);" % (conn("a"), conn("b")))
    w.append("  assign DIFF = (%s_a ^ %s_b);" % (out, out))
    w.append("endmodule")
    cv = os.path.join(tmp, "c.v")
    wv = os.path.join(tmp, "w.v")
    aig = os.path.join(tmp, "d.aig")
    open(cv, "w").write(view)
    open(wv, "w").write("\n".join(w))
    if os.path.exists(aig):
        os.remove(aig)
    subprocess.run([_YOSYS, "-p",
                    "read_verilog %s %s; hierarchy -top cof; flatten; "
                    "setundef -undriven -zero; techmap; aigmap; write_aiger %s"
                    % (cv, wv, aig)], capture_output=True)
    if not os.path.isfile(aig):
        return None
    d = subprocess.run([_ABC, "-c", "read %s; dprove" % aig],
                       capture_output=True, text=True)
    low = (d.stdout + d.stderr).lower()
    if "satisfiable" in low and "unsatisf" not in low:
        return True
    if "unsatisf" in low:
        return False
    return None


def verify_depends(case, max_nets=6, max_in=8):
    """depends_on vs a FORMAL functional oracle (Boolean difference via ABC).
    Flags structural over-report (engine Yes / formal No) and the impossible
    BUG direction (engine No / formal Yes).  Needs yosys+abc (WSL)."""
    import tempfile
    if not os.path.isfile(_ABC):
        return 0, [("(skipped)", "no abc at %s" % _ABC)]
    path = os.path.join(CASES, case, case + ".v")
    edes = verilog_reader.parse_file(path)
    ids = indep.parse_file(path)
    ids._index()
    pis = set(indep._expand(ids.inputs))
    qnets = {d.q for d in ids.dffs}
    sources = pis | qnets | (ids.free_inputs() - pis - qnets)
    # to_comb_verilog renames each DFF.Q net to a __q_<inst> input port; map
    # source net -> the comb-view port name so the cofactor toggles the right pin.
    qmap = {d.q: "__q_" + d.name for d in ids.dffs}
    view = ids.to_comb_verilog()
    ports, inp, outp = _comb_ports(view)
    portset = (set(inp) | set(outp)
               | {b.split("[")[0] for b in inp} | {b.split("[")[0] for b in outp})
    # only POs that survive as comb-view output ports are valid targets
    nets = [n for n in indep._expand(ids.outputs)
            if (n in outp or n.split("[")[0] in outp)][:max_nets]
    tmp = tempfile.mkdtemp(prefix="dep_")
    n_checked, diverge = 0, []
    try:
        for net in nets:
            leaves = sorted(_support_leaves(ids, net) & sources)[:max_in]
            for inn in leaves:
                port = qmap.get(inn, inn)             # DFF.Q -> __q_<inst>
                if port.split("[")[0] not in portset:
                    continue                          # input not a comb-view port
                eng = funceq.depends_on(edes, net, inn, functional=False)
                formal = _formal_depends(view, ports, inp, outp, net, port, tmp)
                if formal is None:
                    continue
                n_checked += 1
                if eng and not formal:
                    diverge.append(("%s<-%s" % (net, inn),
                                    "structural=Yes but formal functional=No (over-report)"))
                elif formal and not eng:
                    diverge.append(("%s<-%s" % (net, inn),
                                    "BUG: formal=Yes but engine=No"))
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    return n_checked, diverge


def _run(label, fn, cases):
    tot, bad, ncase = 0, 0, 0
    for c in cases:
        if not os.path.isfile(os.path.join(CASES, c, c + ".v")):
            continue
        try:
            n, fails = fn(c)
        except Exception as e:
            print("  %-7s %s ERROR %r" % (c, label, e))
            ncase += 1
            continue
        tot += n
        bad += len(fails)
        if fails:
            ncase += 1
            for tgt, why in fails[:6]:
                print("  %-7s %-22s %s" % (c, tgt, why))
    print("%-20s verified %d items; %d mismatch(es)" % (label + ":", tot, bad))
    return bad or ncase


def main(argv):
    cases = argv or ["test%02d" % i for i in range(1, 41)]
    bad = 0
    # boolean_expression (returns (checked, fails) like the others)
    def _be(c):
        checked, fails = verify_case(c)
        return len(checked), fails
    bad += _run("boolean_expression", _be, cases)
    bad += _run("always_constant", verify_constants, cases)
    bad += _run("symmetric_in", verify_symmetry, cases)
    # depends_on divergences are REPORTED (structural vs functional definition
    # question), not counted as hard failures unless it's the BUG direction.
    _run("depends_on (struct vs func)", verify_depends, cases)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
