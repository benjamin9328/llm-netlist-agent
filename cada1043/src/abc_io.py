"""
abc_io.py  -  Berkeley-ABC interface (optional, best-effort).

ABC is used as an external engine for (a) proof-grade combinational equivalence
(`cec`) and (b) depth/area optimization.  Everything here is OPTIONAL: with no
`abc` binary present, the callers fall back to the pure-Python engine, so the
system stays fully offline and dependency-free by default.

Empirical facts that shape this module (validated against ABC 1.01):
  * ABC's `read_verilog` accepts our COMBINATIONAL, positional gate-level
    Verilog, but NOT `dff g(.RN..)` named-pin instances.  So before handing a
    design to ABC we build a COMBINATIONAL VIEW: each DFF.Q becomes a fresh
    primary input `__q_<inst>` and each DFF.D a fresh primary output
    `__d_<inst>` (driven through a buf).  This matches the contest's
    combinational-equivalence semantics (Q30: DFF.Q is a PI, DFF.D a PO) and,
    because the boundary ports are keyed by DFF INSTANCE name, two designs with
    the same DFFs get identical interfaces even if internal Q/D net names were
    renamed by a transform.
  * ABC's `write_verilog` emits `assign` behavioural statements (see
    parse_abc_verilog in the optimization path).

The submission abc binary must be built on the eval machine (RHEL8); a dev
binary can be pointed to via the CADA_ABC environment variable.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, Optional, Tuple

from netlist import Design, Gate, CONST0, CONST1, is_const
import verilog_writer as vw


# --------------------------------------------------------------------------
# binary discovery
# --------------------------------------------------------------------------
def _abc_path() -> Optional[str]:
    """Locate an abc binary: CADA_ABC env override, then PATH, then
    cada1043/bin/abc (where the submission binary is bundled)."""
    env = os.environ.get("CADA_ABC")
    if env and os.path.isfile(env):
        return env
    for cand in ("abc", "abc.exe"):
        p = shutil.which(cand)
        if p:
            return p
    roots = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(meipass)
    roots.append(os.path.dirname(os.path.abspath(sys.executable)))
    here = os.path.dirname(os.path.abspath(__file__))
    roots.append(os.path.join(here, ".."))
    for root in roots:
        for cand in ("abc", "abc.exe"):
            local = os.path.join(root, "bin", cand)
            if os.path.isfile(local):
                return local
    for cand in ("abc", "abc.exe"):
        local = os.path.join(here, "..", "bin", cand)
        if os.path.isfile(local):
            return local
    return None


def abc_available() -> bool:
    return _abc_path() is not None


# --------------------------------------------------------------------------
# combinational view (DFF.Q -> PI, DFF.D -> PO), keyed by DFF instance name
# --------------------------------------------------------------------------
def dff_q_placeholder_leaks(d: Design) -> List[str]:
    """Return generated ``__q_<instance>`` names leaked into a live design.

    These names are legal only inside the temporary combinational view sent to
    ABC.  Once a candidate is spliced back, every reference must use the DFF's
    real Q net.  Otherwise the placeholder becomes a new floating signal and
    changes the sequential-boundary function.  Ignore the pathological case
    where the real Q net itself deliberately has the generated spelling.
    """
    d.ensure_index()
    reserved = {
        "__q_" + g.name
        for g in d.gates.values()
        if g.is_dff and g.out and g.out != "__q_" + g.name
    }
    if not reserved:
        return []
    leaked = set()
    for g in d.gates.values():
        if g.out in reserved:
            leaked.add(g.out)
        leaked.update(n for n in g.fanin if n in reserved)
        for pin in (g.ck, g.rn, g.sn):
            if pin in reserved:
                leaked.add(pin)
    return sorted(leaked)


def comb_view(d: Design) -> Design:
    """Return a purely combinational Design equivalent to `d` around its DFF
    boundary: every DFF.Q is a fresh input `__q_<inst>`, every DFF.D a fresh
    output `__d_<inst>` (= buf of the D net).  ABC can read this; the contest's
    combinational equivalence (Q30) is exactly equivalence of this view."""
    d.ensure_index()
    c = Design()
    c.module = d.module + "_comb"
    c.inputs = dict(d.inputs)
    c.outputs = dict(d.outputs)
    c.wires = dict(d.wires)

    dffs = [g for g in d.gates.values() if g.is_dff]
    qmap = {}
    for ff in dffs:
        qport = "__q_" + ff.name
        c.inputs[qport] = (None, None)
        if ff.out:
            qmap[ff.out] = qport

    def rm(x: str) -> str:
        return qmap.get(x, x)

    # combinational gates, with DFF.Q references rewired to the __q input ports
    for g in d.gates.values():
        if g.is_dff:
            continue
        ng = Gate(g.type, g.name)
        ng.out = g.out
        ng.fanin = [rm(f) for f in g.fanin]
        c.gates[g.name] = ng

    # DFF.D -> __d output port ; registered PO (Q is also a PO) driven from __q
    qbuf_seen = set()
    for ff in dffs:
        dport = "__d_" + ff.name
        c.outputs[dport] = (None, None)
        dnet = rm(ff.fanin[0]) if ff.fanin else CONST0
        # A previous ABC splice reconnects the original DFF.D to the boundary
        # net named __d_<ff>.  In that state the combinational logic already
        # drives dport directly; adding "__d_<ff> = __d_<ff>" would create a
        # self-loop/duplicate driver that ABC refuses to read.
        if dnet != dport:
            bg = Gate("buf", "__dbuf_" + ff.name)
            bg.out = dport
            bg.fanin = [dnet]
            c.gates[bg.name] = bg
        if ff.out in d.po_bits and ff.out not in qbuf_seen:
            qbuf_seen.add(ff.out)
            qg = Gate("buf", "__qbuf_" + ff.name)
            qg.out = ff.out
            qg.fanin = [qmap[ff.out]]
            c.gates[qg.name] = qg

    c.rebuild_index()
    return c


def write_comb_view(d: Design, path: str) -> None:
    vw.write_file(comb_view(d), path)


_SAFE_NAME = re.compile(r"^[A-Za-z_]\w*$")


def _abc_safe_name_map(c: Design) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Return original->ABC-safe and ABC-safe->original bit-name maps.

    ABC is fragile when bus-bit selections such as n14[0] appear as primitive
    outputs or top-level ports.  For optimization only, bit-blast the
    combinational view into scalar, simple identifiers before writing Verilog,
    then map ABC's result back to the original net names."""
    c.ensure_index()
    names = set(c.pi_bits) | set(c.po_bits)
    for g in c.gates.values():
        if g.out:
            names.add(g.out)
        names.update(g.fanin)
    names = {n for n in names if not is_const(n)}
    used = set()
    fwd: Dict[str, str] = {}
    rev: Dict[str, str] = {}
    for n in sorted(names):
        if _SAFE_NAME.match(n) and n not in used:
            s = n
        else:
            base = re.sub(r"\W+", "_", n).strip("_")
            s = "__abc_" + (base or "net")
            if not re.match(r"^[A-Za-z_]", s):
                s = "__abc_" + s
            root = s
            i = 0
            while s in used:
                i += 1
                s = "{}_{}".format(root, i)
        used.add(s)
        fwd[n] = s
        rev[s] = n
    return fwd, rev


def _safe_comb_view(d: Design) -> Tuple[Design, Dict[str, str]]:
    c = comb_view(d)
    fwd, rev = _abc_safe_name_map(c)

    def rm(n: str) -> str:
        return n if is_const(n) else fwd.get(n, n)

    s = Design()
    s.module = c.module + "_abc"
    s.inputs = {rm(n): (None, None) for n in sorted(c.pi_bits)}
    s.outputs = {rm(n): (None, None) for n in sorted(c.po_bits)}
    s.port_order = list(s.inputs) + list(s.outputs)
    s.wires = {}
    for g in c.gates.values():
        ng = Gate(g.type, g.name)
        ng.out = rm(g.out)
        ng.fanin = [rm(f) for f in g.fanin]
        s.gates[ng.name] = ng
    s.rebuild_index()
    return s, rev


# --------------------------------------------------------------------------
# combinational equivalence checking (ground truth)
# --------------------------------------------------------------------------
def abc_cec(d1: Design, d2: Design, timeout: int = 120) -> Optional[bool]:
    """Proof-grade combinational equivalence via `abc cec` on the two combinational
    views.  Returns True / False / None (no abc, boundary unalignable, or
    inconclusive).  Boundary alignment requires equal PI/PO bit sets and equal
    DFF instance-name sets (so __q_/__d_ port interfaces match); otherwise None
    so the caller falls back to the pure-Python checker."""
    abc = _abc_path()
    if abc is None:
        return None
    # A leaked placeholder would be turned into the very PI that comb_view()
    # normally creates for the DFF state.  That masks the broken Q connection
    # and can make ABC report a false proof.  Refuse to prove such a design;
    # the caller must reject the black-box candidate or use an independent
    # diagnostic comparison.
    if dff_q_placeholder_leaks(d1) or dff_q_placeholder_leaks(d2):
        return None
    d1.ensure_index()
    d2.ensure_index()
    if d1.pi_bits != d2.pi_bits or d1.po_bits != d2.po_bits:
        return None
    n1 = {g.name for g in d1.gates.values() if g.is_dff}
    n2 = {g.name for g in d2.gates.values() if g.is_dff}
    if n1 != n2:
        return None

    tmp = tempfile.mkdtemp(prefix="cada_cec_")
    try:
        f1 = os.path.join(tmp, "a.v")
        f2 = os.path.join(tmp, "b.v")
        write_comb_view(d1, f1)
        write_comb_view(d2, f2)
        proc = subprocess.run([abc, "-q", "cec {} {}".format(f1, f2)], cwd=tmp,
                              timeout=timeout, check=False,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out = ((proc.stdout or b"") + (proc.stderr or b"")).decode("utf-8", "replace").lower()
        if "not equivalent" in out or "are not equiv" in out:
            return False
        if "are equivalent" in out:
            return True
        return None
    except Exception:
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------
# signal-level proofs via ABC SAT (equivalence / functional-constant)
# --------------------------------------------------------------------------
def _qmap(d: Design) -> Dict[str, str]:
    """DFF.Q net -> its __q_<inst> combinational-input port name."""
    return {g.out: "__q_" + g.name for g in d.gates.values() if g.is_dff}


def _cone_comb(d: Design, roots: List[str]) -> Design:
    """Small combinational Design = the fan-in cone(s) of `roots` only, with
    DFF.Q nets in the cone turned into __q_<inst> inputs.  Keeps ABC calls cheap
    for signal-level queries (no need to serialise the whole design)."""
    import analysis as an          # lazy: analysis imports only netlist
    d.ensure_index()
    cone: set = set()
    for r in roots:
        cone |= an.fanin_cone_nets(d, r)
        cone.add(r)
    c = Design()
    c.module = "cone"
    c.inputs = dict(d.inputs)       # keep PI bus declarations (unused ones harmless)
    c.outputs = {}
    c.wires = {}
    qmap = {}
    for g in d.gates.values():
        if g.is_dff and g.out in cone:
            port = "__q_" + g.name
            c.inputs[port] = (None, None)
            qmap[g.out] = port
    pi_bits = set(d.pi_bits)
    for n in cone:                  # output-feeding floats -> scalar inputs
        if (not is_const(n) and n not in pi_bits and n not in qmap
                and d.driver.get(n) is None):
            c.inputs[n] = (None, None)
    for g in d.gates.values():
        if g.is_dff or g.out not in cone:
            continue
        ng = Gate(g.type, g.name)
        ng.out = g.out
        ng.fanin = [qmap.get(f, f) for f in g.fanin]
        c.gates[ng.name] = ng
    c.rebuild_index()
    return c


def _out_always0(c: Design, out_net: str, timeout: int = 60) -> Optional[bool]:
    """Run `abc sat` on combinational design `c` whose single relevant output
    is `out_net`.  True = output is unsatisfiable (always 0), False = it can be
    1, None = no abc / inconclusive."""
    abc = _abc_path()
    if abc is None:
        return None
    c.outputs = {out_net: (None, None)}
    c.mark_dirty()
    tmp = tempfile.mkdtemp(prefix="cada_sat_")
    try:
        f = os.path.join(tmp, "m.v")
        vw.write_file(c, f)
        proc = subprocess.run([abc, "-q", "read_verilog {}; strash; sat".format(f)],
                              cwd=tmp, timeout=timeout, check=False,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out = ((proc.stdout or b"") + (proc.stderr or b"")).decode("utf-8", "replace").lower()
        if "unsatisfiable" in out:
            return True
        if "satisfiable" in out:
            return False
        return None
    except Exception:
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def abc_equiv(d: Design, net_a: str, net_b: str) -> Optional[bool]:
    """Proof-grade functional equivalence of two signals via a miter + SAT.
    True = equivalent, False = differ, None = no abc / inconclusive."""
    if _abc_path() is None:
        return None
    qm = _qmap(d)
    a, b = qm.get(net_a, net_a), qm.get(net_b, net_b)
    c = _cone_comb(d, [net_a, net_b])
    g = Gate("xor", "__miter_g")
    g.out = "__miter"
    g.fanin = [a, b]
    c.gates[g.name] = g
    c.rebuild_index()
    return _out_always0(c, "__miter")     # miter UNSAT -> never differ -> equivalent


def abc_const(d: Design, net: str):
    """Functional-constant check via SAT.  Returns 0, 1, 'dep' (provably input-
    dependent), or None (no abc / inconclusive)."""
    if _abc_path() is None:
        return None
    qm = _qmap(d)
    n = qm.get(net, net)

    c1 = _cone_comb(d, [net])
    b1 = Gate("buf", "__c_buf"); b1.out = "__cprobe"; b1.fanin = [n]
    c1.gates[b1.name] = b1; c1.rebuild_index()
    r_can1 = _out_always0(c1, "__cprobe")     # True => net never 1 => const 0
    if r_can1 is None:
        return None
    if r_can1 is True:
        return 0

    c0 = _cone_comb(d, [net])
    n0 = Gate("not", "__c_not"); n0.out = "__cprobe"; n0.fanin = [n]
    c0.gates[n0.name] = n0; c0.rebuild_index()
    r_can0 = _out_always0(c0, "__cprobe")     # True => ~net never 1 => net const 1
    if r_can0 is None:
        return None
    if r_can0 is True:
        return 1
    return "dep"


# --------------------------------------------------------------------------
# parse ABC's `write_verilog` output  (assign-based behavioural Verilog)
# --------------------------------------------------------------------------
# ABC at AIG level emits only:  assign <lhs> = [~]<lit> & [~]<lit>;
# We defensively also accept | and ^ and single-literal (buffer) / constant
# right-hand sides.  Bus-bit nets appear as escaped identifiers  \n0[0]  .
_ESC = r"\\\S+"
_PLAIN = r"[A-Za-z_][\w$]*"
_CONST_TOK = r"\d+'[bB][01]"
_LIT = r"(?:{}|{}|{})".format(_CONST_TOK, _ESC, _PLAIN)
_OPERAND = re.compile(r"\s*(~?)\s*(" + _LIT + r")\s*")
_ASSIGN = re.compile(r"\bassign\b(.*?);", re.S)


def _denorm(tok: str) -> str:
    """ABC name -> our net name.  Escaped \\n0[0] -> n0[0]; constants -> CONST."""
    tok = tok.strip()
    if re.match(_CONST_TOK + r"$", tok):
        return CONST1 if tok[-1] == "1" else CONST0
    if tok.startswith("\\"):
        tok = tok[1:]
    return tok


class _Builder:
    """Accumulate gates while parsing, materialising/deduping inverters."""

    def __init__(self) -> None:
        self.gates: List[Tuple[str, str, List[str]]] = []  # (type, out, ins)
        self._inv: Dict[str, str] = {}
        self._seq = 0

    def _net(self) -> str:
        self._seq += 1
        return "__abc_n{}".format(self._seq)

    def _not(self, net: str) -> str:
        if net == CONST0:
            return CONST1
        if net == CONST1:
            return CONST0
        if net not in self._inv:
            o = self._net()
            self.gates.append(("not", o, [net]))
            self._inv[net] = o
        return self._inv[net]

    def add(self, lhs: str, a_net: str, a_inv: bool,
            op: Optional[str], b_net: str = "", b_inv: bool = False) -> None:
        if op is None:                         # buffer / constant / inverter
            if a_inv:
                self.gates.append(("not", lhs, [a_net]))
            else:
                self.gates.append(("buf", lhs, [a_net]))
            return
        if op == "&":
            if a_inv and b_inv:
                self.gates.append(("nor", lhs, [a_net, b_net]))        # ~a&~b
            else:
                ia = self._not(a_net) if a_inv else a_net
                ib = self._not(b_net) if b_inv else b_net
                self.gates.append(("and", lhs, [ia, ib]))
        elif op == "|":
            if a_inv and b_inv:
                self.gates.append(("nand", lhs, [a_net, b_net]))       # ~a|~b
            else:
                ia = self._not(a_net) if a_inv else a_net
                ib = self._not(b_net) if b_inv else b_net
                self.gates.append(("or", lhs, [ia, ib]))
        elif op == "^":
            if a_inv == b_inv:
                self.gates.append(("xor", lhs, [a_net, b_net]))        # a^b or ~a^~b
            else:
                self.gates.append(("xnor", lhs, [a_net, b_net]))       # a^~b
        else:
            raise ValueError("unknown ABC operator " + op)


def parse_abc_verilog(text: str) -> Design:
    """Parse ABC's assign-based Verilog into a combinational Design over our
    primitive gates (and/or/xor/nor/nand/xnor/not/buf)."""
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", " ", text)
    b = _Builder()
    for m in _ASSIGN.finditer(text):
        body = m.group(1)
        if "=" not in body:
            continue
        lhs_s, rhs = body.split("=", 1)
        lhs = _denorm(lhs_s)
        # split rhs into  op1 [BINOP op2]
        mm = re.match(r"\s*(~?)\s*(" + _LIT + r")\s*([&|^])\s*(~?)\s*(" + _LIT + r")\s*$", rhs)
        if mm:
            b.add(lhs, _denorm(mm.group(2)), mm.group(1) == "~",
                  mm.group(3), _denorm(mm.group(5)), mm.group(4) == "~")
            continue
        mu = re.match(r"\s*(~?)\s*(" + _LIT + r")\s*$", rhs)
        if mu:
            b.add(lhs, _denorm(mu.group(2)), mu.group(1) == "~", None)
            continue
        if _parse_multi_literal_assign(b, lhs, rhs):
            continue
        raise ValueError("cannot parse ABC assign rhs: " + rhs.strip()[:80])

    d = Design()
    for i, (gt, out, ins) in enumerate(b.gates):
        g = Gate(gt, "abc_u{}".format(i))
        g.out = out
        g.fanin = list(ins)
        d.gates[g.name] = g
    return d


def _parse_multi_literal_assign(b: _Builder, lhs: str, rhs: str) -> bool:
    toks = []
    pos = 0
    op_seen = None
    first = True
    while pos < len(rhs):
        if first:
            pat = r"\s*(~?)\s*(" + _LIT + r")\s*"
        else:
            pat = r"\s*([&|^])\s*(~?)\s*(" + _LIT + r")\s*"
        m = re.match(pat, rhs[pos:])
        if not m:
            return False
        if first:
            inv, net = m.group(1) == "~", _denorm(m.group(2))
            toks.append((net, inv))
            first = False
        else:
            op = m.group(1)
            if op_seen is None:
                op_seen = op
            elif op_seen != op:
                return False
            inv, net = m.group(2) == "~", _denorm(m.group(3))
            toks.append((net, inv))
        pos += m.end()
    if op_seen is None or len(toks) < 3:
        return False
    cur_net, cur_inv = toks[0]
    for i, (net, inv) in enumerate(toks[1:], 1):
        out = lhs if i == len(toks) - 1 else b._net()
        b.add(out, cur_net, cur_inv, op_seen, net, inv)
        cur_net, cur_inv = out, False
    return True


# Unit-delay genlib: every primitive costs 1 level, so ABC's delay-oriented
# `map` minimises the number of GATE levels == our depth metric (every gate +1).
# `map -a` performs area recovery and can be much deeper on long NAND/NOR
# chains after AND/NOT remapping, so callers try both and keep the verified
# lowest-depth candidate.  By RESTRICTING the genlib to the required basis, the
# mapped output is guaranteed to use only the allowed gates (a basis-constrained
# depth optimisation).
_GENLIB_HEADER = "GATE zero 0 O=CONST0;\nGATE one  0 O=CONST1;\n"
_GENLIB_GATE = {
    "buf":   "GATE buf   1 O=a;       PIN * NONINV 1 999 1 0 1 0\n",
    "inv":   "GATE inv   1 O=!a;      PIN * INV 1 999 1 0 1 0\n",
    "and2":  "GATE and2  1 O=a*b;     PIN * NONINV 1 999 1 0 1 0\n",
    "or2":   "GATE or2   1 O=a+b;     PIN * NONINV 1 999 1 0 1 0\n",
    "nand2": "GATE nand2 1 O=!(a*b);  PIN * INV 1 999 1 0 1 0\n",
    "nor2":  "GATE nor2  1 O=!(a+b);  PIN * INV 1 999 1 0 1 0\n",
    "xor2":  "GATE xor2  1 O=a^b;     PIN * UNKNOWN 1 999 1 0 1 0\n",
    "xnor2": "GATE xnor2 1 O=!(a^b);  PIN * UNKNOWN 1 999 1 0 1 0\n",
}
# keep_basis -> the genlib gate set.  None = unconstrained (all primitives).
# nand+inv / and+inv / nor+inv are each functionally complete, so ABC can map
# any logic into them.  buf is always allowed (it is a no-op wire).
_BASIS_GENLIB = {
    None:       ["buf", "inv", "and2", "or2", "nand2", "nor2", "xor2", "xnor2"],
    "and_not":  ["buf", "inv", "and2"],
    "nand_not": ["buf", "inv", "nand2"],
    "nor_not":  ["buf", "inv", "nor2"],
    "and_or_not": ["buf", "inv", "and2", "or2"],
}


def _genlib_text(keep_basis):
    """genlib for the basis, or None if the basis is unknown (caller falls back
    to the generic path rather than risk emitting a basis-violating netlist)."""
    if keep_basis not in _BASIS_GENLIB:
        return None
    return _GENLIB_HEADER + "".join(_GENLIB_GATE[n] for n in _BASIS_GENLIB[keep_basis])


_AN_MACRO_GENLIB = """\
GATE zero 0 O=CONST0;
GATE one  0 O=CONST1;
GATE an_inv   1 O=!a;
PIN a INV 1 999 1 0 1 0
GATE an_buf   1 O=a;
PIN a NONINV 1 999 1 0 1 0
GATE an_and2  1 O=a*b;
PIN a NONINV 1 999 1 0 1 0
PIN b NONINV 1 999 1 0 1 0
GATE an_nand2 2 O=!(a*b);
PIN a UNKNOWN 1 999 2 0 2 0
PIN b UNKNOWN 1 999 2 0 2 0
GATE an_nor2  3 O=!(a+b);
PIN a UNKNOWN 1 999 2 0 2 0
PIN b UNKNOWN 1 999 2 0 2 0
GATE an_or2   4 O=a+b;
PIN a UNKNOWN 1 999 3 0 3 0
PIN b UNKNOWN 1 999 3 0 3 0
GATE an_xor2  7 O=a^b;
PIN a UNKNOWN 1 999 4 0 4 0
PIN b UNKNOWN 1 999 4 0 4 0
GATE an_xnor2 7 O=!(a^b);
PIN a UNKNOWN 1 999 4 0 4 0
PIN b UNKNOWN 1 999 4 0 4 0
GATE an_xor3  13 O=a^b^c;
PIN a UNKNOWN 1 999 6 0 6 0
PIN b UNKNOWN 1 999 6 0 6 0
PIN c UNKNOWN 1 999 6 0 6 0
GATE an_xnor3 13 O=!(a^b^c);
PIN a UNKNOWN 1 999 6 0 6 0
PIN b UNKNOWN 1 999 6 0 6 0
PIN c UNKNOWN 1 999 5 0 5 0
GATE an_maj3  8 O=a*b+a*c+b*c;
PIN a UNKNOWN 1 999 5 0 5 0
PIN b UNKNOWN 1 999 5 0 5 0
PIN c UNKNOWN 1 999 5 0 5 0
GATE an_mux2  9 O=s*a+!s*b;
PIN a UNKNOWN 1 999 4 0 4 0
PIN b UNKNOWN 1 999 4 0 4 0
PIN s UNKNOWN 1 999 5 0 5 0
GATE an_aoi21 4 O=!(a*b+c);
PIN a UNKNOWN 1 999 3 0 3 0
PIN b UNKNOWN 1 999 3 0 3 0
PIN c UNKNOWN 1 999 2 0 2 0
GATE an_oai21 5 O=!((a+b)*c);
PIN a UNKNOWN 1 999 5 0 5 0
PIN b UNKNOWN 1 999 5 0 5 0
PIN c UNKNOWN 1 999 2 0 2 0
"""

_AN_EXPECTED_DELAYS = {
    "an_inv": {"a": 1},
    "an_buf": {"a": 1},
    "an_and2": {"a": 1, "b": 1},
    "an_nand2": {"a": 2, "b": 2},
    "an_nor2": {"a": 2, "b": 2},
    "an_or2": {"a": 3, "b": 3},
    "an_xor2": {"a": 4, "b": 4},
    "an_xnor2": {"a": 4, "b": 4},
    "an_xor3": {"a": 6, "b": 6, "c": 6},
    "an_xnor3": {"a": 6, "b": 6, "c": 5},
    "an_maj3": {"a": 5, "b": 5, "c": 5},
    "an_mux2": {"a": 4, "b": 4, "s": 5},
    "an_aoi21": {"a": 3, "b": 3, "c": 2},
    "an_oai21": {"a": 5, "b": 5, "c": 2},
}

_AN_EXPECTED_FUNC = {
    "an_inv": lambda p: int(not p["a"]),
    "an_buf": lambda p: p["a"],
    "an_and2": lambda p: p["a"] & p["b"],
    "an_nand2": lambda p: int(not (p["a"] & p["b"])),
    "an_nor2": lambda p: int(not (p["a"] | p["b"])),
    "an_or2": lambda p: p["a"] | p["b"],
    "an_xor2": lambda p: p["a"] ^ p["b"],
    "an_xnor2": lambda p: int(not (p["a"] ^ p["b"])),
    "an_xor3": lambda p: p["a"] ^ p["b"] ^ p["c"],
    "an_xnor3": lambda p: int(not (p["a"] ^ p["b"] ^ p["c"])),
    "an_maj3": lambda p: int((p["a"] + p["b"] + p["c"]) >= 2),
    "an_mux2": lambda p: (p["a"] if p["s"] else p["b"]),
    "an_aoi21": lambda p: int(not ((p["a"] & p["b"]) | p["c"])),
    "an_oai21": lambda p: int(not ((p["a"] | p["b"]) & p["c"])),
}

_AN_SELFTEST_DONE = False


def _andnot_macro_genlib_text() -> str:
    _selftest_andnot_macro_templates()
    return _AN_MACRO_GENLIB


def _add_an_gate(d: Design, gtype: str, out: str, fanin: List[str],
                 inst_prefix: str, seq: List[int]) -> None:
    name = "{}_{}".format(inst_prefix, seq[0])
    seq[0] += 1
    while name in d.gates:
        name = "{}_{}".format(inst_prefix, seq[0])
        seq[0] += 1
    g = Gate(gtype, name)
    g.out = out
    g.fanin = list(fanin)
    d.gates[g.name] = g


def _expand_an_macro(d: Design, cell: str, out: str, pins: Dict[str, str],
                     inst_prefix: str, seq: List[int],
                     temp_seq: List[int], used_nets: set) -> None:
    def need(pin: str) -> str:
        if pin not in pins:
            raise ValueError("{} missing pin {}".format(cell, pin))
        return pins[pin]

    def tmp() -> str:
        while True:
            n = "__an_tmp_{}_{}".format(inst_prefix, temp_seq[0])
            temp_seq[0] += 1
            if n not in used_nets:
                used_nets.add(n)
                d.wires[n] = (None, None)
                return n

    def inv(src: str, dst: Optional[str] = None) -> str:
        y = dst or tmp()
        _add_an_gate(d, "not", y, [src], inst_prefix, seq)
        return y

    def land(a: str, b: str, dst: Optional[str] = None) -> str:
        y = dst or tmp()
        _add_an_gate(d, "and", y, [a, b], inst_prefix, seq)
        return y

    if cell == "zero":
        land(CONST0, CONST0, out)
    elif cell == "one":
        inv(CONST0, out)
    elif cell == "an_inv":
        inv(need("a"), out)
    elif cell == "an_buf":
        land(need("a"), need("a"), out)
    elif cell == "an_and2":
        land(need("a"), need("b"), out)
    elif cell == "an_nand2":
        inv(land(need("a"), need("b")), out)
    elif cell == "an_nor2":
        land(inv(need("a")), inv(need("b")), out)
    elif cell == "an_or2":
        inv(land(inv(need("a")), inv(need("b"))), out)
    elif cell == "an_xor2":
        a, b = need("a"), need("b")
        land(inv(land(a, b)), inv(land(inv(a), inv(b))), out)
    elif cell == "an_xnor2":
        a, b = need("a"), need("b")
        land(inv(land(a, inv(b))), inv(land(inv(a), b)), out)
    elif cell == "an_xor3":
        a, b, c = need("a"), need("b"), need("c")
        t1 = inv(land(inv(a), land(b, c)))
        t2 = inv(land(inv(a), land(inv(b), inv(c))))
        t3 = inv(land(inv(b), land(a, c)))
        t4 = inv(land(inv(c), land(a, b)))
        land(t1, land(t2, land(t3, t4)), out)
    elif cell == "an_xnor3":
        a, b, c = need("a"), need("b"), need("c")
        nab = land(inv(a), inv(b))
        ab = land(a, b)
        left = inv(land(inv(nab), land(inv(c), inv(ab))))
        right = land(inv(land(a, land(b, c))), inv(land(c, nab)))
        land(left, right, out)
    elif cell == "an_maj3":
        a, b, c = need("a"), need("b"), need("c")
        inv(land(inv(land(a, b)), land(inv(land(a, c)), inv(land(b, c)))), out)
    elif cell == "an_mux2":
        a, b, s = need("a"), need("b"), need("s")
        inv(land(inv(land(s, a)), inv(land(inv(s), b))), out)
    elif cell == "an_aoi21":
        a, b, c = need("a"), need("b"), need("c")
        land(inv(land(a, b)), inv(c), out)
    elif cell == "an_oai21":
        a, b, c = need("a"), need("b"), need("c")
        inv(land(inv(land(inv(a), inv(b))), c), out)
    else:
        raise ValueError("unsupported AND/NOT macro cell {}".format(cell))


def _selftest_andnot_macro_templates() -> None:
    """Assert the exact-expansion templates match the genlib delay contract."""
    global _AN_SELFTEST_DONE
    if _AN_SELFTEST_DONE:
        return
    import itertools

    def eval_design(d: Design, out: str, vals: Dict[str, int]) -> int:
        netv = dict(vals)
        netv[CONST0] = 0
        netv[CONST1] = 1
        for g in d.gates.values():
            ins = [netv[n] for n in g.fanin]
            if g.type == "not":
                netv[g.out] = int(not ins[0])
            elif g.type == "and":
                netv[g.out] = ins[0] & ins[1]
            else:
                raise AssertionError("template used non-AND/NOT gate {}".format(g.type))
        return netv[out]

    def pin_delay(d: Design, out: str, pin: str) -> int:
        d.rebuild_index()
        memo: Dict[str, int] = {}

        def rec(net: str) -> int:
            if net == pin:
                return 0
            if net in memo:
                return memo[net]
            gn = d.driver.get(net)
            if gn is None:
                memo[net] = -1000000
                return memo[net]
            g = d.gates[gn]
            memo[net] = 1 + max(rec(f) for f in g.fanin)
            return memo[net]

        return rec(out)

    for cell, delays in sorted(_AN_EXPECTED_DELAYS.items()):
        d = Design()
        out = "y"
        pins = {p: p for p in delays}
        _expand_an_macro(d, cell, out, pins, "self_{}".format(cell), [0],
                         [0], set(list(pins.values()) + [out]))
        for bits in itertools.product((0, 1), repeat=len(pins)):
            vals = dict(zip(sorted(pins), bits))
            got = eval_design(d, out, vals)
            exp = _AN_EXPECTED_FUNC[cell](vals)
            if got != exp:
                raise AssertionError("{} template truth mismatch".format(cell))
        for pin, delay in delays.items():
            got = pin_delay(d, out, pin)
            if got != delay:
                raise AssertionError(
                    "{} pin {} delay {} != {}".format(cell, pin, got, delay))
    _AN_SELFTEST_DONE = True


_MAP_TYPE = {"and2": "and", "or2": "or", "nand2": "nand", "nor2": "nor",
             "xor2": "xor", "xnor2": "xnor", "inv": "not", "buf": "buf"}
_MAP_INST = re.compile(
    r"\b(and2|or2|nand2|nor2|xor2|xnor2|inv|buf|zero|one)\s+\w+\s*\(([^;]*)\)\s*;")
_AN_MAP_INST = re.compile(
    r"\b(an_inv|an_buf|an_and2|an_nand2|an_nor2|an_or2|an_xor2|an_xnor2|"
    r"an_xor3|an_xnor3|an_maj3|an_mux2|an_aoi21|an_oai21|zero|one)\s+(\w+)\s*\(([^;]*)\)\s*;")


def parse_mapped_verilog(text: str) -> Design:
    """Parse ABC's *technology-mapped* Verilog (named-pin gate instances over the
    unit-delay genlib, e.g. `and2 g(.a(X), .b(Y), .O(Z));`) into a combinational
    Design over our primitives.  Output is deterministic ABC, so this is safe."""
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", " ", text)
    d = Design()
    i = 0
    for m in _MAP_INST.finditer(text):
        gt = m.group(1)
        pins = {k: _denorm(v.strip())
                for k, v in re.findall(r"\.(\w+)\s*\(\s*(.*?)\s*\)", m.group(2))}
        out = pins.get("O", "")
        if not out:
            continue
        g = Gate("buf" if gt in ("zero", "one") else _MAP_TYPE[gt], "abc_m{}".format(i))
        g.out = out
        if gt == "zero":
            g.fanin = [CONST0]
        elif gt == "one":
            g.fanin = [CONST1]
        else:
            g.fanin = [pins[k] for k in ("a", "b") if k in pins]
        d.gates[g.name] = g
        i += 1
    return d


def _resolve_an_alias(net: str, aliases: Dict[str, str]) -> str:
    seen = set()
    while net in aliases and net not in seen:
        seen.add(net)
        net = aliases[net]
    return net


def _materialize_an_alias(d: Design, src: str, dst: str,
                          inst_prefix: str, seq: List[int]) -> None:
    if src == dst:
        return
    d.rebuild_index()
    if dst in d.driver:
        return
    if src == CONST0:
        _add_an_gate(d, "and", dst, [CONST0, CONST0], inst_prefix, seq)
        return
    if src == CONST1:
        _add_an_gate(d, "not", dst, [CONST0], inst_prefix, seq)
        return
    drv = d.driver.get(src)
    if drv is None:
        # PI/undriven source: keep a real driver on the output with one level,
        # still better than materialising a two-inverter buffer.
        _add_an_gate(d, "and", dst, [src, src], inst_prefix, seq)
        return
    g = d.gates[drv]
    _add_an_gate(d, g.type, dst, list(g.fanin), inst_prefix, seq)


def parse_andnot_macro_verilog(text: str) -> Tuple[Design, Dict[str, int]]:
    """Parse ABC mapped Verilog over `an_*` cells and exact-expand each macro
    to primitive AND/NOT gates.  This deliberately bypasses the generic
    basis-remapper so the genlib delay model and emitted netlist stay aligned."""
    _selftest_andnot_macro_templates()
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", " ", text)
    matches = list(_AN_MAP_INST.finditer(text))
    raw = []
    used_nets = set()
    for m in matches:
        pins = {k: _denorm(v.strip())
                for k, v in re.findall(r"\.(\w+)\s*\(\s*(.*?)\s*\)", m.group(3))}
        raw.append((m.group(1), pins))
        used_nets.update(pins.values())
    aliases = {
        pins["O"]: pins["a"]
        for cell, pins in raw
        if cell == "an_buf" and "O" in pins and "a" in pins
    }

    d = Design()
    counts: Dict[str, int] = {}
    seq = [0]
    temp_seq = [0]
    for idx, (cell, pins) in enumerate(raw):
        counts[cell] = counts.get(cell, 0) + 1
        if cell == "an_buf":
            continue
        pins = {
            k: (v if k == "O" else _resolve_an_alias(v, aliases))
            for k, v in pins.items()
        }
        out = pins.get("O", "")
        if not out:
            continue
        _expand_an_macro(d, cell, out, pins, "anm{}".format(idx), seq,
                         temp_seq, used_nets)
    for idx, (dst, src) in enumerate(sorted(aliases.items())):
        src = _resolve_an_alias(src, aliases)
        _materialize_an_alias(d, src, dst, "anbuf{}".format(idx), seq)
    return d, counts


# --------------------------------------------------------------------------
# ABC-driven optimization (depth / area), spliced back around the DFF boundary
# --------------------------------------------------------------------------
_ABC_ALIASES = {
    # Expanded from Berkeley ABC's abc.rc so recipes work in our private temp
    # directory without relying on a separately installed runtime file.
    "resyn2": ["balance", "rewrite", "refactor", "balance", "rewrite",
               "rewrite -z", "balance", "refactor -z", "rewrite -z",
               "balance"],
    "resyn2rs": [
        "balance", "resub -K 6", "rewrite", "resub -K 6 -N 2",
        "refactor", "resub -K 8", "balance", "resub -K 8 -N 2",
        "rewrite", "resub -K 10", "rewrite -z", "resub -K 10 -N 2",
        "balance", "resub -K 12", "refactor -z", "resub -K 12 -N 2",
        "rewrite -z", "balance"],
    "compress2rs": [
        "balance -l", "resub -K 6 -l", "rewrite -l",
        "resub -K 6 -N 2 -l", "refactor -l", "resub -K 8 -l",
        "balance -l", "resub -K 8 -N 2 -l", "rewrite -l",
        "resub -K 10 -l", "rewrite -z -l", "resub -K 10 -N 2 -l",
        "balance -l", "resub -K 12 -l", "refactor -z -l",
        "resub -K 12 -N 2 -l", "rewrite -z -l", "balance -l"],
}


def _expand_recipe(recipe: Optional[List[str]]) -> List[str]:
    out: List[str] = []
    for cmd in recipe or []:
        out.extend(_ABC_ALIASES.get(cmd, [cmd]))
    return out


def _abc_opt_script(in_v: str, out_v: str, metric: str,
                    recipe: Optional[List[str]] = None) -> str:
    cmds = ["read_verilog {}".format(in_v), "strash"]
    if recipe:                                  # multi-fidelity: caller-chosen seq
        cmds += _expand_recipe(recipe)
    elif metric == "depth":
        cmds += ["dch", "if -K 2", "balance", "dch", "if -K 2", "balance"]
    else:
        cmds += _expand_recipe(["dch", "resyn2", "resyn2", "balance"])
    cmds += ["write_verilog {}".format(out_v)]
    return "; ".join(cmds)


def _endpoint_root(d: Design) -> Optional[str]:
    import analysis as an
    _, where = an.max_comb_depth_full_where(d)
    if where.startswith("flip-flop ") and where.endswith(".D"):
        name = where[len("flip-flop "):-2]
        ff = d.gates.get(name)
        return ff.fanin[0] if ff is not None and ff.fanin else None
    if where.startswith("output "):
        return where[len("output "):]
    return where or None


def _scalar_cone_comb(d: Design, root: str) -> Design:
    """Fanin cone of one combinational endpoint with scalar boundary ports.

    `_cone_comb()` keeps original bus declarations, which is fine for SAT but
    can confuse ABC after the safe-name pass when only bit-selects of a bus are
    present.  For resynthesis every boundary source is declared as a scalar.
    """
    c = _cone_comb(d, [root])
    c.ensure_index()
    # _cone_comb() uses generated __q_<instance> input ports for SAT/ABC.
    # A critical cone is later spliced into the live sequential design, so
    # canonicalise those ports back to the real DFF.Q nets before mapping.
    qback = {
        "__q_" + g.name: g.out
        for g in d.gates.values() if g.is_dff and g.out
    }

    def rb(n: str) -> str:
        return qback.get(n, n)

    root = rb(root)
    used = {root}
    for g in c.gates.values():
        used.add(rb(g.out))
        used.update(rb(n) for n in g.fanin)
    inputs = {
        n: (None, None)
        for n in sorted(used)
        if (not is_const(n) and c.driver.get(n) is None and n != root)
    }
    out = Design()
    out.module = "critical_cone"
    out.inputs = inputs
    out.outputs = {root: (None, None)}
    out.port_order = list(out.inputs) + [root]
    for g in c.gates.values():
        ng = Gate(g.type, g.name)
        ng.out = rb(g.out)
        ng.fanin = [rb(n) for n in g.fanin]
        out.gates[ng.name] = ng
    out.rebuild_index()
    return out


def _rename_design_bits(des: Design, fwd: Dict[str, str]) -> Design:
    def rm(n: str) -> str:
        return n if is_const(n) else fwd.get(n, n)

    out = Design()
    out.module = des.module
    out.inputs = {rm(n): r for n, r in des.inputs.items()}
    out.outputs = {rm(n): r for n, r in des.outputs.items()}
    out.port_order = list(out.inputs) + list(out.outputs)
    for g in des.gates.values():
        ng = Gate(g.type, g.name)
        ng.out = rm(g.out)
        ng.fanin = [rm(f) for f in g.fanin]
        out.gates[ng.name] = ng
    out.rebuild_index()
    return out


def _abc_pi_po_name_map(view: Design) -> Dict[str, str]:
    """Map ABC's `&put` port names (pi000/po000/...) back to `view` names.

    ABC's &-commands number ports in declaration order.  Our writer emits
    scalar declarations in sorted-name order, not module-port-list order, so use
    sorted declarations here.
    """
    out: Dict[str, str] = {}
    for i, name in enumerate(sorted(view.inputs)):
        out["pi{:03d}".format(i)] = name
    for i, name in enumerate(sorted(view.outputs)):
        out["po{:03d}".format(i)] = name
    return out


def _abc_pi_po_names_ok(text: str, view: Design) -> bool:
    pis = {int(x) for x in re.findall(r"\bpi(\d{3})\b", text)}
    pos = {int(x) for x in re.findall(r"\bpo(\d{3})\b", text)}
    return (pis == set(range(len(view.inputs)))
            and pos == set(range(len(view.outputs))))


def _abc_map_cone(cone: Design, keep_basis: str, recipe: List[str],
                  map_area: bool, timeout: int,
                  use_andnot_macros: bool = False) -> Optional[Design]:
    abc = _abc_path()
    genlib_txt = _andnot_macro_genlib_text() if use_andnot_macros \
        else _genlib_text(keep_basis)
    if abc is None or genlib_txt is None:
        return None
    if use_andnot_macros and keep_basis != "and_not":
        return None
    fwd, rev = _abc_safe_name_map(cone)
    safe = _rename_design_bits(cone, fwd)
    tmp = tempfile.mkdtemp(prefix="cada_cone_")
    try:
        in_v = os.path.join(tmp, "in.v")
        out_v = os.path.join(tmp, "out.v")
        lib = os.path.join(tmp, "unit.genlib")
        vw.write_file(safe, in_v)
        with open(lib, "w") as fh:
            fh.write(genlib_txt)
        mid = "; ".join(_expand_recipe(recipe))
        map_cmd = "map -a" if map_area else "map"
        script = ("read_verilog {iv}; strash; {mid}; read_library {lib}; "
                  "{map_cmd}; write_verilog {ov}").format(
                      iv=in_v, mid=mid, lib=lib, map_cmd=map_cmd, ov=out_v)
        try:
            proc = subprocess.run([abc, "-q", script], cwd=tmp, timeout=timeout,
                                  check=False, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE)
        except OSError as exc:
            global _LAST_OPT_FAIL
            _LAST_OPT_FAIL = "critical-cone ABC failed: {}".format(exc)
            return None
        if not os.path.isfile(out_v):
            msg = ((proc.stdout or b"") + (proc.stderr or b"")).decode(
                "utf-8", "replace").strip().replace("\n", " ")
            _LAST_OPT_FAIL = "critical-cone ABC produced no output" + (
                ": " + msg[:160] if msg else "")
            return None
        with open(out_v, "r", errors="replace") as fh:
            text = fh.read()
            if use_andnot_macros:
                opt, _ = parse_andnot_macro_verilog(text)
                if "&" in mid:
                    opt = _rename_design_bits(opt, _abc_pi_po_name_map(safe))
            else:
                opt = parse_mapped_verilog(text)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    out = Design()
    out.module = "critical_cone_opt"
    out.inputs = dict(cone.inputs)
    out.outputs = dict(cone.outputs)
    out.port_order = list(out.inputs) + list(out.outputs)
    for i, g in enumerate(opt.gates.values()):
        ng = Gate(g.type, "cc_m{}".format(i))
        ng.out = rev.get(g.out, g.out)
        ng.fanin = [rev.get(f, f) for f in g.fanin]
        out.gates[ng.name] = ng
    out.rebuild_index()
    return out


def _splice_cone(design: Design, root: str, cone: Design) -> None:
    """Replace only root's driver with the optimized cone.

    The old upstream logic is left in place; the normal dangling sweep removes
    whatever became unreachable.  New cone-internal nets are freshened so they
    cannot collide with existing design nets.
    """
    design.ensure_index()
    qback = {
        "__q_" + g.name: g.out
        for g in design.gates.values() if g.is_dff and g.out
    }

    def rb(n: str) -> str:
        return qback.get(n, n)

    root = rb(root)
    old_drv = design.driver.get(root)
    if old_drv is not None and old_drv in design.gates:
        del design.gates[old_drv]

    internal_outs = {
        rb(g.out) for g in cone.gates.values()
        if rb(g.out) != root and g.out not in cone.inputs
        and not is_const(rb(g.out))
    }
    net_map = {n: design.new_net("cc") for n in sorted(internal_outs)}

    def rm(n: str) -> str:
        n = rb(n)
        return net_map.get(n, n)

    for g in cone.gates.values():
        ng = Gate(g.type, design.new_inst("cc"))
        ng.out = root if rb(g.out) == root else rm(g.out)
        ng.fanin = [rm(f) for f in g.fanin]
        design.gates[ng.name] = ng
    design.mark_dirty()
    design.ensure_index()
    leaks = dff_q_placeholder_leaks(design)
    if leaks:
        raise ValueError(
            "critical-cone splice leaked DFF.Q placeholder(s): {}".format(
                ", ".join(leaks[:8])))


def abc_resynthesize_critical_cone(design: Design, keep_basis: str = "and_not",
                                   timeout: int = 90,
                                   max_roots: int = 8) -> bool:
    """Resynthesise a few current full-depth critical endpoint cones.

    A design often has several endpoints tied at the same critical depth.  A
    single-root replacement can shorten its own cone yet leave the full-design
    maximum unchanged.  Therefore this routine works on a clone, repeatedly
    rewrites the current deepest endpoint, and commits only if the final full
    combinational depth is lower than the starting depth.  The caller still
    performs the final whole-design equivalence and basis guard.
    """
    global _LAST_OPT_FAIL
    _LAST_OPT_FAIL = ""
    if keep_basis != "and_not" or _abc_path() is None:
        return False
    import analysis as an
    import transforms as tr

    work = design.clone()
    work.ensure_index()
    before = an.max_comb_depth_full(work)
    recipes = [
        ["dch"],
        ["resyn2", "balance", "dch"],
        ["dc2", "dch"],
    ]
    start = time.perf_counter()
    seen_roots = set()
    for _ in range(max_roots):
        if time.perf_counter() - start > timeout:
            break
        root = _endpoint_root(work)
        if not root or root in seen_roots:
            break
        seen_roots.add(root)
        cone = _scalar_cone_comb(work, root)
        if cone.total_gate_count() < 8:
            break
        cone_before = an.cone_depth(cone, root)
        best_cone = None
        best_key = None
        for recipe in recipes:
            for map_area in (False, True):
                if time.perf_counter() - start > timeout:
                    break
                cand_cone = _abc_map_cone(
                    cone, keep_basis, recipe, map_area,
                    max(10, min(60, timeout)))
                if cand_cone is None:
                    continue
                if not all(g.type in ("and", "not", "buf")
                           for g in cand_cone.gates.values()):
                    continue
                cone_after = an.cone_depth(cand_cone, root)
                if cone_after >= cone_before:
                    continue
                key = (cone_after, cand_cone.total_gate_count())
                if best_cone is None or key < best_key:
                    best_cone = cand_cone
                    best_key = key
            if keep_basis == "and_not" and not map_area:
                cand_cone = _abc_map_cone(
                    cone, keep_basis, recipe, False,
                    max(10, min(60, timeout)), use_andnot_macros=True)
                if cand_cone is not None and all(
                        g.type in ("and", "not", "buf")
                        for g in cand_cone.gates.values()):
                    cone_after = an.cone_depth(cand_cone, root)
                    if cone_after < cone_before:
                        key = (cone_after, cand_cone.total_gate_count())
                        if best_cone is None or key < best_key:
                            best_cone = cand_cone
                            best_key = key
        if best_cone is None:
            break
        _splice_cone(work, root, best_cone)
        tr.collapse_inverter_pairs(work)
        tr.merge_duplicates(work, functional=False)
        if dff_q_placeholder_leaks(work) or _has_comb_cycle(work):
            return False
        if an.max_comb_depth_full(work) < before:
            break

    if an.max_comb_depth_full(work) >= before:
        return False
    design.module = work.module
    design.port_order = work.port_order
    design.inputs = work.inputs
    design.outputs = work.outputs
    design.wires = work.wires
    design.gates = work.gates
    design.mark_dirty()
    design.ensure_index()
    return True


_ABC_MAX_GATES = 20000   # skip generic ABC on very large designs (time/memory safety)
_ABC_MAX_MAPPED_DEPTH_GATES = 60000
_LAST_OPT_FAIL = ""


def abc_optimize(design: Design, metric: str = "depth",
                 keep_basis: Optional[str] = None, timeout: int = 90,
                 cone_net: Optional[str] = None, prefer_map: bool = True,
                 map_area: bool = True,
                 recipe: Optional[List[str]] = None) -> bool:
    """Optimize `design`'s combinational logic with ABC, in place.

    Extracts the combinational view (DFF.Q->__q PI, DFF.D->__d PO), runs ABC,
    parses the result, and splices the optimized logic back around the original
    DFFs.  Returns True if a (re-verified by the caller) candidate was produced.
    Caller (optimize.optimize) re-checks equivalence + cost and reverts if not
    an improvement, so a wrong splice is harmless (no-op).

    Skips (returns False -> pure-Python fallback) on very large designs, and
    bounds ABC's runtime, so it can never time out or exhaust memory on the
    300 s-per-request budget."""
    global _LAST_OPT_FAIL
    _LAST_OPT_FAIL = ""
    abc = _abc_path()
    if abc is None:
        _LAST_OPT_FAIL = "abc binary not found"
        return False
    design.ensure_index()
    dffs = [g for g in design.gates.values() if g.is_dff]
    comb_count = sum(1 for g in design.gates.values() if not g.is_dff)

    # Whole-design mapping through a small genlib is much cheaper and more
    # predictable than the generic assign/AIG splice path.  For depth, the
    # unit-delay genlib aligns ABC delay with our gate-level depth.  For gates,
    # `map -a` gives a true area-oriented candidate over the full primitive
    # library instead of another depth-biased AIG rewrite.
    genlib_txt = _genlib_text(keep_basis)
    use_map = (prefer_map and metric in ("depth", "gates") and cone_net is None
               and genlib_txt is not None)
    max_gates = _ABC_MAX_MAPPED_DEPTH_GATES if use_map else _ABC_MAX_GATES
    if comb_count > max_gates:
        _LAST_OPT_FAIL = "comb gate count {} exceeds cap {}".format(
            comb_count, max_gates)
        return False

    tmp = tempfile.mkdtemp(prefix="cada_opt_")
    try:
        in_v = os.path.join(tmp, "in.v")
        out_v = os.path.join(tmp, "out.v")
        abc_view, abc_name_back = _safe_comb_view(design)
        vw.write_file(abc_view, in_v)
        # Whole-design mapping -> technology mapping against a unit-delay genlib,
        # which aligns ABC's delay/area objectives with our gate-level metrics.
        # The genlib is restricted to keep_basis, so the mapped output uses ONLY
        # the allowed gates -- basis-safe.  Used only for whole-design metrics
        # (cone_net None); cone-scoped or unknown-basis requests fall back to
        # the generic path.
        if use_map:
            lib = os.path.join(tmp, "unit.genlib")
            with open(lib, "w") as fh:
                fh.write(genlib_txt)
            mid = "; ".join(_expand_recipe(recipe)) if recipe else "dch"
            map_cmd = "map -a" if map_area else "map"
            script = ("read_verilog {iv}; strash; {mid}; read_library {lib}; "
                      "{map_cmd}; write_verilog {ov}").format(
                          iv=in_v, mid=mid, lib=lib, map_cmd=map_cmd, ov=out_v)
        else:
            script = _abc_opt_script(in_v, out_v, metric, recipe=recipe)
        proc = subprocess.run([abc, "-q", script], cwd=tmp, timeout=timeout, check=False,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if not os.path.isfile(out_v):
            msg = ((proc.stdout or b"") + (proc.stderr or b"")).decode(
                "utf-8", "replace").strip().replace("\n", " ")
            _LAST_OPT_FAIL = "abc produced no output" + (": " + msg[:160] if msg else "")
            return False
        with open(out_v, "r", errors="replace") as fh:
            text = fh.read()
        opt = parse_mapped_verilog(text) if use_map else parse_abc_verilog(text)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # rename boundary nets back: __q_<inst> -> the DFF's Q net
    qren = {"__q_" + ff.name: ff.out for ff in dffs}
    qnets = {ff.out for ff in dffs}

    def rb(net: str) -> str:
        net = abc_name_back.get(net, net)
        return qren.get(net, net)

    spliced = Design()
    spliced.module = design.module
    spliced.port_order = list(design.port_order)
    spliced.inputs = dict(design.inputs)
    spliced.outputs = dict(design.outputs)
    spliced.wires = {}

    # optimized combinational gates (rewire __q ports back to Q nets).  Skip any
    # gate that would drive a DFF.Q net (a registered output's qbuf): the DFF
    # itself drives those nets, so emitting the buf would create a self-loop.
    for g in opt.gates.values():
        out = rb(g.out)
        if out in qnets:
            continue
        ins = [rb(f) for f in g.fanin]
        if out in ins:                       # defensive: drop any self-loop
            continue
        ng = Gate(g.type, g.name)
        ng.out = out
        ng.fanin = ins
        spliced.gates[ng.name] = ng
    # original DFFs, with D reconnected to the optimized __d_<inst> net
    for ff in dffs:
        ng = Gate("dff", ff.name)
        ng.out = ff.out
        ng.fanin = ["__d_" + ff.name]
        ng.ck, ng.rn, ng.sn = ff.ck, ff.rn, ff.sn
        spliced.gates[ff.name] = ng

    spliced.rebuild_index()

    # SAFETY: never commit a combinationally-cyclic splice (it would make depth
    # analysis recurse without bound).  If cyclic, abandon the ABC result.
    leaks = dff_q_placeholder_leaks(spliced)
    if leaks:
        _LAST_OPT_FAIL = "spliced result leaked DFF.Q placeholder(s): " + \
            ", ".join(leaks[:8])
        return False
    if _has_comb_cycle(spliced):
        _LAST_OPT_FAIL = "spliced result has a combinational cycle"
        return False

    design.module = spliced.module
    design.inputs = spliced.inputs
    design.outputs = spliced.outputs
    design.wires = spliced.wires
    design.gates = spliced.gates
    design.mark_dirty()
    design.ensure_index()

    if keep_basis:
        import transforms as tr      # lazy: avoid import cycle
        tr.remap_to_basis(design, keep_basis, None, None, prefer_abc=False)
    return True


def _parse_abc_stat_line(out: str) -> str:
    for line in out.splitlines():
        low = line.lower()
        if "lev" in low or "delay" in low:
            return " ".join(line.split())
    return ""


def abc_synthesize_truth_andnot(input_nets: List[str], truth: int,
                                output_net: str,
                                recipe: Optional[List[str]] = None,
                                timeout: int = 30) -> Optional[Design]:
    """Synthesize a small truth table into exact-expanded AND/NOT gates.

    `truth` uses the same bit order as funceq's exhaustive vectors: bit `pat`
    corresponds to input i = (pat >> i) & 1.  The returned cone uses the
    caller's `input_nets` and drives `output_net`.
    """
    global _LAST_OPT_FAIL
    _LAST_OPT_FAIL = ""
    abc = _abc_path()
    if abc is None:
        _LAST_OPT_FAIL = "abc binary not found"
        return None
    if len(input_nets) > 16:
        _LAST_OPT_FAIL = "truth-table support too large"
        return None
    _selftest_andnot_macro_templates()

    safe_inputs = ["sl_i{}".format(i) for i in range(len(input_nets))]
    safe_out = "sl_o"
    tmp = tempfile.mkdtemp(prefix="cada_truth_")
    try:
        in_v = os.path.join(tmp, "in.blif")
        out_v = os.path.join(tmp, "out.v")
        lib = os.path.join(tmp, "andnot_macro.genlib")
        with open(in_v, "w") as fh:
            fh.write(".model top\n")
            if safe_inputs:
                fh.write(".inputs {}\n".format(" ".join(safe_inputs)))
            else:
                fh.write(".inputs\n")
            fh.write(".outputs {}\n".format(safe_out))
            fh.write(".names {} {}\n".format(" ".join(safe_inputs), safe_out)
                     if safe_inputs else ".names {}\n".format(safe_out))
            total = 1 << len(safe_inputs)
            local_mask = (1 << total) - 1
            table = truth & local_mask
            for pat in range(total):
                if (table >> pat) & 1:
                    if safe_inputs:
                        bits = "".join(
                            "1" if ((pat >> i) & 1) else "0"
                            for i in range(len(safe_inputs)))
                        fh.write("{} 1\n".format(bits))
                    else:
                        fh.write("1\n")
            fh.write(".end\n")
        with open(lib, "w") as fh:
            fh.write(_andnot_macro_genlib_text())
        mid = "; ".join(_expand_recipe(recipe or ["dch -f"]))
        script = ("read_blif {iv}; strash; {mid}; read_library {lib}; "
                  "map; write_verilog {ov}").format(
                      iv=in_v, mid=mid, lib=lib, ov=out_v)
        try:
            proc = subprocess.run([abc, "-q", script], cwd=tmp, timeout=timeout,
                                  check=False, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE)
        except OSError as exc:
            _LAST_OPT_FAIL = "truth-table ABC failed: {}".format(exc)
            return None
        if not os.path.isfile(out_v):
            msg = ((proc.stdout or b"") + (proc.stderr or b"")).decode(
                "utf-8", "replace").strip().replace("\n", " ")
            _LAST_OPT_FAIL = "truth-table ABC produced no output" + (
                ": " + msg[:160] if msg else "")
            return None
        with open(out_v, "r", errors="replace") as fh:
            opt, _ = parse_andnot_macro_verilog(fh.read())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    name_map = {safe: real for safe, real in zip(safe_inputs, input_nets)}
    name_map[safe_out] = output_net
    out = _rename_design_bits(opt, name_map)
    out.inputs = {n: (None, None) for n in input_nets}
    out.outputs = {output_net: (None, None)}
    out.port_order = list(input_nets) + [output_net]
    if output_net not in out.driver:
        if truth & 1:
            g = Gate("not", "tt_const1")
            g.out = output_net
            g.fanin = [CONST0]
        else:
            g = Gate("and", "tt_const0")
            g.out = output_net
            g.fanin = [CONST0, CONST0]
        out.gates[g.name] = g
    out.rebuild_index()
    return out


def abc_optimize_andnot_macros(design: Design, timeout: int = 90,
                               recipe: Optional[List[str]] = None,
                               map_area: bool = False,
                               flow: str = "map") -> Optional[Dict[str, object]]:
    """Diagnostic AND/NOT mapper path using exact `an_*` macro expansion.

    Unlike `abc_optimize(... keep_basis="and_not")`, this path never feeds the
    mapped macro netlist into the generic basis remapper.  ABC maps into custom
    macro cells, the parser expands those exact templates into AND/NOT, then the
    normal DFF-boundary splice is applied.  Returns mapping statistics on
    success and mutates `design` in place.
    """
    global _LAST_OPT_FAIL
    _LAST_OPT_FAIL = ""
    abc = _abc_path()
    if abc is None:
        _LAST_OPT_FAIL = "abc binary not found"
        return None
    design.ensure_index()
    comb_count = sum(1 for g in design.gates.values() if not g.is_dff)
    if comb_count > _ABC_MAX_MAPPED_DEPTH_GATES:
        _LAST_OPT_FAIL = "comb gate count {} exceeds cap {}".format(
            comb_count, _ABC_MAX_MAPPED_DEPTH_GATES)
        return None

    dffs = [g for g in design.gates.values() if g.is_dff]
    tmp = tempfile.mkdtemp(prefix="cada_anmap_")
    try:
        in_v = os.path.join(tmp, "in.v")
        out_v = os.path.join(tmp, "out.v")
        lib = os.path.join(tmp, "andnot_macro.genlib")
        abc_view, abc_name_back = _safe_comb_view(design)
        vw.write_file(abc_view, in_v)
        with open(lib, "w") as fh:
            fh.write(_andnot_macro_genlib_text())
        mid = "; ".join(_expand_recipe(recipe)) if recipe else "dch -f"
        map_cmd = "map -a" if map_area else "map"
        if flow == "map":
            tail = "{map_cmd}".format(map_cmd=map_cmd)
            script = ("read_verilog {iv}; strash; {mid}; read_library {lib}; "
                      "{tail}; print_stats; write_verilog {ov}").format(
                          iv=in_v, mid=mid, lib=lib, tail=tail, ov=out_v)
        elif flow == "speedup":
            script = ("read_verilog {iv}; strash; {mid}; read_library {lib}; "
                      "map; speedup; map; print_stats; write_verilog {ov}").format(
                          iv=in_v, mid=mid, lib=lib, ov=out_v)
        elif flow == "nf":
            script = ("read_verilog {iv}; strash; read_library {lib}; "
                      "&get; {mid_amp}; &nf; &put; print_stats; "
                      "write_verilog {ov}").format(
                          iv=in_v, lib=lib,
                          mid_amp="; ".join(
                              "&" + cmd if not cmd.startswith("&") else cmd
                              for cmd in _expand_recipe(recipe or ["dch -f"])),
                          ov=out_v)
        else:
            _LAST_OPT_FAIL = "unknown AND/NOT macro flow {}".format(flow)
            return None
        try:
            proc = subprocess.run([abc, "-q", script], cwd=tmp, timeout=timeout,
                                  check=False, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE)
        except OSError as exc:
            _LAST_OPT_FAIL = "AND/NOT macro ABC failed: {}".format(exc)
            return None
        abc_out = ((proc.stdout or b"") + (proc.stderr or b"")).decode(
            "utf-8", "replace")
        if not os.path.isfile(out_v):
            msg = abc_out.strip().replace("\n", " ")
            _LAST_OPT_FAIL = "AND/NOT macro ABC produced no output" + (
                ": " + msg[:160] if msg else "")
            return None
        with open(out_v, "r", errors="replace") as fh:
            text = fh.read()
            if flow == "nf" and not _abc_pi_po_names_ok(text, abc_view):
                _LAST_OPT_FAIL = "AND/NOT macro nf port remap mismatch"
                return None
            opt, cell_counts = parse_andnot_macro_verilog(text)
        if flow == "nf":
            opt = _rename_design_bits(opt, _abc_pi_po_name_map(abc_view))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    qren = {"__q_" + ff.name: ff.out for ff in dffs}
    qnets = {ff.out for ff in dffs}

    def rb(net: str) -> str:
        net = abc_name_back.get(net, net)
        return qren.get(net, net)

    spliced = Design()
    spliced.module = design.module
    spliced.port_order = list(design.port_order)
    spliced.inputs = dict(design.inputs)
    spliced.outputs = dict(design.outputs)
    spliced.wires = {}
    for g in opt.gates.values():
        out = rb(g.out)
        if out in qnets:
            continue
        ins = [rb(f) for f in g.fanin]
        if out in ins:
            continue
        ng = Gate(g.type, g.name)
        ng.out = out
        ng.fanin = ins
        spliced.gates[ng.name] = ng
    for ff in dffs:
        ng = Gate("dff", ff.name)
        ng.out = ff.out
        ng.fanin = ["__d_" + ff.name]
        ng.ck, ng.rn, ng.sn = ff.ck, ff.rn, ff.sn
        spliced.gates[ff.name] = ng
    spliced.rebuild_index()
    leaks = dff_q_placeholder_leaks(spliced)
    if leaks:
        _LAST_OPT_FAIL = "AND/NOT macro splice leaked DFF.Q placeholder(s): " + \
            ", ".join(leaks[:8])
        return None
    if _has_comb_cycle(spliced):
        _LAST_OPT_FAIL = "AND/NOT macro splice has a combinational cycle"
        return None

    design.module = spliced.module
    design.inputs = spliced.inputs
    design.outputs = spliced.outputs
    design.wires = spliced.wires
    design.gates = spliced.gates
    design.mark_dirty()
    design.ensure_index()
    stats: Dict[str, object] = {
        "cell_counts": cell_counts,
        "abc_stats": _parse_abc_stat_line(abc_out),
        "map_area": map_area,
        "recipe": list(recipe or ["dch -f"]),
        "flow": flow,
    }
    return stats


def _has_comb_cycle(d: Design) -> bool:
    """True if the design has a combinational cycle (DFFs break cycles, so they
    are treated as boundaries)."""
    d.ensure_index()
    color: Dict[str, int] = {}   # net -> 0 visiting, 1 done

    def driver_comb_inputs(net):
        gn = d.driver.get(net)
        if gn is None:
            return None
        g = d.gates.get(gn)
        if g is None or g.is_dff:
            return None
        return g.fanin

    for start in list(d.driver):
        if color.get(start) == 1:
            continue
        stack = [(start, False)]
        while stack:
            net, done = stack.pop()
            if done:
                color[net] = 1
                continue
            if color.get(net) == 1:
                continue
            if color.get(net) == 0:
                return True
            color[net] = 0
            stack.append((net, True))
            ins = driver_comb_inputs(net)
            if ins:
                for f in ins:
                    if color.get(f) != 1:
                        stack.append((f, False))
    return False
