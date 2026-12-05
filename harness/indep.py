"""
indep.py - Independent, zero-dependency gate-level Verilog verifier.

This module is DELIBERATELY independent of cada1043/src so it can cross-check
that implementation without circular reasoning. It provides:

  * parse(text)            -> Netlist               (its own narrow parser)
  * Netlist.gate_counts()  -> {type: n}             (independent structural recompute)
  * Netlist.port_bits()    -> (pi_bits, po_bits)
  * Netlist.direct_loads(net) -> [pin descriptors]  (fanout, Q29 semantics)
  * equiv(a, b)            -> EquivResult            (combinational equivalence, Q30)

Contest netlist syntax (confirmed across all 40 public testcases) is narrow:
  - one flat top module; gate types and/or/nand/nor/xor/xnor (2-in,1-out),
    not/buf (1-in,1-out), dff (named pins .RN .SN .CK .D .Q);
  - output pin listed first on combinational gates (positional);
  - constants only 1'b0 / 1'b1, only on dff pins;
  - bit-selects name[i]; buses only declared with [hi:lo]; no concat/assign/
    comments/params/generate/multi-line instances.

Combinational-equivalence semantics (QA Q21.2 / Q30):
  - DFF.Q is a primary-input-like source; DFF.D is a primary-output-like sink;
  - compare PO bits and DFF.D nets as functions of (PI bits, DFF.Q nets);
  - only combinational equivalence around DFF boundaries is required.
"""

from __future__ import annotations

import random
import re
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

sys.setrecursionlimit(200000)

GATES_2IN = {"and", "or", "nand", "nor", "xor", "xnor"}
GATES_1IN = {"buf", "not"}
COMB_GATES = GATES_2IN | GATES_1IN
CONST0 = "1'b0"
CONST1 = "1'b1"


def _natkey(name: str):
    """Natural sort key (n2 < n10), used to emit prover views with a canonical,
    deterministic port/DFF order."""
    return [(int(t) if t.isdigit() else t)
            for t in re.split(r"(\d+)", name)]


class ParseError(Exception):
    pass


@dataclass
class Gate:
    gtype: str
    name: str
    out: str
    ins: List[str]


@dataclass
class Dff:
    name: str
    rn: str
    sn: str
    ck: str
    d: str
    q: str


@dataclass
class Netlist:
    module: str = ""
    # base name -> list of bit indices (None entry means scalar)
    inputs: Dict[str, List[Optional[int]]] = field(default_factory=dict)
    outputs: Dict[str, List[Optional[int]]] = field(default_factory=dict)
    gates: List[Gate] = field(default_factory=list)
    dffs: List[Dff] = field(default_factory=list)

    # ---- derived (filled by _index) ----
    driver: Dict[str, int] = field(default_factory=dict)   # net -> gate index
    _indexed: bool = False

    # -------- structural recompute (independent answers) --------

    def gate_counts(self) -> Dict[str, int]:
        counts = {g: 0 for g in sorted(COMB_GATES)}
        counts["dff"] = 0
        for g in self.gates:
            counts[g.gtype] = counts.get(g.gtype, 0) + 1
        counts["dff"] = len(self.dffs)
        return counts

    def port_bits(self) -> Tuple[List[str], List[str]]:
        return _expand(self.inputs), _expand(self.outputs)

    def all_pin_uses(self) -> List[Tuple[str, str]]:
        """Every sink pin in the design as (driven_net, pin_kind), for fanout.
        pin_kind in gate-input / dff-D / dff-CK / dff-RN / dff-SN / PO."""
        uses: List[Tuple[str, str]] = []
        for g in self.gates:
            for s in g.ins:
                uses.append((s, "gate-in"))
        for d in self.dffs:
            uses.append((d.d, "dff-D"))
            uses.append((d.ck, "dff-CK"))
            uses.append((d.rn, "dff-RN"))
            uses.append((d.sn, "dff-SN"))
        for po in _expand(self.outputs):
            uses.append((po, "PO"))
        return uses

    def direct_loads(self, net: str) -> List[str]:
        """Sink pins driven by `net` (Q29 fanout semantics: gate inputs, DFF
        D/CK/RN/SN, PO connections). Returns human-readable pin descriptors."""
        net = _canon(net)
        loads: List[str] = []
        for g in self.gates:
            for i, s in enumerate(g.ins):
                if s == net:
                    loads.append(f"{g.name}.in{i} ({g.gtype})")
        for d in self.dffs:
            for pin, val in (("D", d.d), ("CK", d.ck), ("RN", d.rn), ("SN", d.sn)):
                if val == net:
                    loads.append(f"{d.name}.{pin} (dff)")
        for po in _expand(self.outputs):
            if po == net:
                loads.append(f"PO {po}")
        return loads

    # -------- independent structural analysis (for cross-validation) --------

    def fanout(self, net: str) -> int:
        """Sink-pin count of `net` (Q29: gate inputs incl repeats, DFF
        D/CK/RN/SN, PO connection)."""
        return len(self.direct_loads(net))

    def _comb_loads(self) -> Dict[str, List[int]]:
        cl = getattr(self, "_cl", None)
        if cl is not None:
            return cl
        cl = {}
        for idx, g in enumerate(self.gates):
            for s in g.ins:
                cl.setdefault(s, []).append(idx)
        self._cl = cl
        return cl

    def fanin_cone_gate_count(self, net: str) -> int:
        self._index()
        seen: Set[int] = set()
        vis: Set[str] = set()
        stack = [net]
        while stack:
            n = stack.pop()
            if n in vis:
                continue
            vis.add(n)
            gi = self.driver.get(n)
            if gi is None:
                continue
            if gi not in seen:
                seen.add(gi)
                stack.extend(self.gates[gi].ins)
        return len(seen)

    def fanout_cone_gate_count(self, net: str) -> int:
        """Transitive fan-out: count reachable gate instances.

        DFFs reached through D/CK/RN/SN pins count as terminal gates, but
        traversal does not cross through DFF.Q.
        """
        self._index()
        cl = self._comb_loads()
        dl: Dict[str, List[int]] = {}
        for idx, dff in enumerate(self.dffs):
            for s in (dff.d, dff.ck, dff.rn, dff.sn):
                dl.setdefault(s, []).append(idx)
        seen: Set[int] = set()
        seen_dff: Set[int] = set()
        vis: Set[str] = set()
        stack = [net]
        while stack:
            n = stack.pop()
            if n in vis:
                continue
            vis.add(n)
            for gi in cl.get(n, ()):
                if gi not in seen:
                    seen.add(gi)
                    stack.append(self.gates[gi].out)
            for di in dl.get(n, ()):
                seen_dff.add(di)
        return len(seen) + len(seen_dff)

    def depth_map(self) -> Dict[str, int]:
        """net -> longest gate-count path from a source (PI/const/DFF.Q/float);
        sources are 0, every gate (incl buf/not) adds 1 (matches spec Fig.4)."""
        dm = getattr(self, "_dm", None)
        if dm is not None:
            return dm
        self._index()
        memo: Dict[str, int] = {}
        for g0 in self.gates:
            start = g0.out
            if start in memo:
                continue
            stack = [(start, False)]
            while stack:
                n, done = stack.pop()
                if n in memo:
                    continue
                gi = self.driver.get(n)
                if gi is None:
                    memo[n] = 0
                    continue
                if done:
                    memo[n] = 1 + max((memo.get(f, 0) for f in self.gates[gi].ins),
                                      default=0)
                else:
                    stack.append((n, True))
                    for f in self.gates[gi].ins:
                        if f not in memo:
                            stack.append((f, False))
        self._dm = memo
        return memo

    def comb_depth(self, net: str) -> int:
        return self.depth_map().get(net, 0)

    def max_comb_depth(self) -> int:
        dm = self.depth_map()
        targets = list(_expand(self.outputs))
        targets += [d.d for d in self.dffs if d.d not in (CONST0, CONST1)]
        return max((dm.get(t, 0) for t in targets), default=0)

    def path_count(self, src: str, dst: str, cap: int = 10_000_000) -> int:
        """Number of distinct combinational paths src->dst (DAG path count)."""
        cl = self._comb_loads()
        memo: Dict[str, int] = {}

        def cnt(n: str) -> int:
            if n == dst:
                return 1
            if n in memo:
                return memo[n]
            memo[n] = 0
            t = 0
            for gi in cl.get(n, ()):  # comb gates reading n
                t += cnt(self.gates[gi].out)
                if t >= cap:
                    t = cap
                    break
            memo[n] = t
            return t

        return cnt(src)

    def to_comb_verilog(self) -> str:
        """Emit a purely combinational Verilog of this design with the DFF
        boundary cut: each DFF.Q becomes input __q_<inst>, each DFF.D becomes
        output __d_<inst> (Q30).  Independent of the engine's writer -- used to
        feed an external prover (Yosys/ABC) a netlist with no flip-flops."""
        self._index()
        qmap = {d.q: "__q_" + d.name for d in self.dffs}

        def rm(n):
            return qmap.get(n, n)

        # infer bus widths from every referenced bit-select  base[idx]
        width: Dict[str, int] = {}
        bit_re = re.compile(r"^(.+)\[(\d+)\]$")

        def note(n):
            m = bit_re.match(n)
            if m:
                b, i = m.group(1), int(m.group(2))
                width[b] = max(width.get(b, -1), i)

        pin_nets = []
        for g in self.gates:
            pin_nets.append(g.out)
            pin_nets.extend(g.ins)
        for d in self.dffs:
            pin_nets.append(rm(d.d))
        for n in pin_nets:
            note(rm(n))
        for nm, bits in {**self.inputs, **self.outputs}.items():
            for b in bits:
                if b is not None:
                    width[nm] = max(width.get(nm, -1), b)

        # canonical (natural-sorted) port order so two designs align positionally
        sdffs = sorted(self.dffs, key=lambda d: _natkey(d.name))
        qports = ["__q_" + d.name for d in sdffs]
        dports = ["__d_" + d.name for d in sdffs]

        def decl(kw, names):
            out = []
            for nm in names:
                if nm in width:
                    out.append("  {} [{}:0] {};".format(kw, width[nm], nm))
                else:
                    out.append("  {} {};".format(kw, nm))
            return out

        # bases of PI/PO (declared as buses/scalars), plus __q/__d scalars
        in_bases = sorted(self.inputs.keys(), key=_natkey)
        out_bases = sorted(self.outputs.keys(), key=_natkey)
        lines = ["module top_comb(" + ", ".join(
            in_bases + out_bases + qports + dports) + ");"]
        lines += decl("input", in_bases)
        lines += ["  input __q_{};".format(d.name) for d in sdffs]
        lines += decl("output", out_bases)
        lines += ["  output __d_{};".format(d.name) for d in sdffs]

        # internal wires: driven comb-gate outputs not already a port base
        port_bases = set(in_bases) | set(out_bases)
        wire_bases = {}
        for g in self.gates:
            b = bit_re.match(g.out)
            base = b.group(1) if b else g.out
            if base not in port_bases and base not in (CONST0, CONST1):
                wire_bases[base] = width.get(base, None)
        for base, w in wire_bases.items():
            if w is not None:
                lines.append("  wire [{}:0] {};".format(w, base))
            else:
                lines.append("  wire {};".format(base))

        for g in self.gates:
            args = [g.out] + [rm(f) for f in g.ins]
            lines.append("  {} {}({});".format(g.gtype, g.name, ", ".join(args)))
        for d in self.dffs:
            lines.append("  buf __dbuf_{}(__d_{}, {});".format(d.name, d.name, rm(d.d)))
            if d.q in set(_expand(self.outputs)):
                lines.append("  buf __qbuf_{}({}, __q_{});".format(d.name, d.q, d.name))
        lines.append("endmodule")
        return "\n".join(lines) + "\n"

    def to_seq_verilog(self) -> str:
        """Emit a SEQUENTIAL Verilog of this design: combinational gates as
        primitive instances, and each DFF modelled behaviourally as a register
        (posedge CK, async active-low RN reset->0, async active-low SN set->1).
        Primary I/O ports are preserved exactly, so two designs sharing the same
        PI/PO can be compared by a sequential prover (ABC dsec / Yosys
        equiv_induct) even when their DFF instance SETS differ (e.g. a dead FF
        was swept).  Unlike to_comb_verilog this keeps real flip-flops, so it
        proves SEQUENTIAL equivalence, not just the comb boundary."""
        self._index()

        width: Dict[str, int] = {}
        bit_re = re.compile(r"^(.+)\[(\d+)\]$")

        def note(n):
            m = bit_re.match(n)
            if m:
                b, i = m.group(1), int(m.group(2))
                width[b] = max(width.get(b, -1), i)

        refs: List[str] = []
        for g in self.gates:
            refs.append(g.out)
            refs.extend(g.ins)
        for d in self.dffs:
            refs.extend([d.d, d.q, d.ck, d.rn, d.sn])
        for n in refs:
            note(n)
        for nm, bits in {**self.inputs, **self.outputs}.items():
            for b in bits:
                if b is not None:
                    width[nm] = max(width.get(nm, -1), b)

        in_bases = sorted(self.inputs.keys(), key=_natkey)
        out_bases = sorted(self.outputs.keys(), key=_natkey)

        def decl(kw, names):
            out = []
            for nm in names:
                if nm in width:
                    out.append("  {} [{}:0] {};".format(kw, width[nm], nm))
                else:
                    out.append("  {} {};".format(kw, nm))
            return out

        lines = ["module top_seq(" + ", ".join(in_bases + out_bases) + ");"]
        lines += decl("input", in_bases)
        lines += decl("output", out_bases)

        # internal wire bases: gate outputs and DFF.Q nets that are not PI/PO
        port_bases = set(in_bases) | set(out_bases)
        wire_bases: Dict[str, Optional[int]] = {}

        def add_wire(net):
            m = bit_re.match(net)
            base = m.group(1) if m else net
            if base not in port_bases and base not in (CONST0, CONST1):
                wire_bases.setdefault(base, width.get(base, None))

        for g in self.gates:
            add_wire(g.out)
        for d in self.dffs:
            add_wire(d.q)
        for base, w in wire_bases.items():
            if w is not None:
                lines.append("  wire [{}:0] {};".format(w, base))
            else:
                lines.append("  wire {};".format(base))

        # one state register per DFF
        for d in self.dffs:
            lines.append("  reg __ff_{};".format(d.name))

        # combinational gate instances
        for g in self.gates:
            lines.append("  {} {}({});".format(
                g.gtype, g.name, ", ".join([g.out] + g.ins)))

        # each DFF.Q net is driven by its state register
        for d in self.dffs:
            lines.append("  buf __qbuf_{}({}, __ff_{});".format(d.name, d.q, d.name))

        def _is_net(tok: str) -> bool:
            return tok not in (CONST0, CONST1)

        for d in self.dffs:
            sens = ["posedge {}".format(d.ck)]
            if _is_net(d.rn):
                sens.append("negedge {}".format(d.rn))
            if _is_net(d.sn):
                sens.append("negedge {}".format(d.sn))
            lines.append("  always @({}) begin".format(" or ".join(sens)))
            # constant RN/SN fold out: !(1'b1) is always false, branch is dead.
            lines.append("    if (!{}) __ff_{} <= 1'b0;".format(d.rn, d.name))
            lines.append("    else if (!{}) __ff_{} <= 1'b1;".format(d.sn, d.name))
            lines.append("    else __ff_{} <= {};".format(d.name, d.d))
            lines.append("  end")

        lines.append("endmodule")
        return "\n".join(lines) + "\n"

    # -------- combinational model for equivalence --------

    def _index(self) -> None:
        if self._indexed:
            return
        self.driver = {}
        for idx, g in enumerate(self.gates):
            if g.out in self.driver:
                raise ParseError(f"multiple drivers for net {g.out!r}")
            self.driver[g.out] = idx
        self._indexed = True

    def comb_outputs(self) -> Set[str]:
        """Nets to compare: PO bits + DFF.D nets (excluding constants)."""
        outs = set(_expand(self.outputs))
        for d in self.dffs:
            if d.d not in (CONST0, CONST1):
                outs.add(d.d)
        return {o for o in outs if o not in (CONST0, CONST1)}

    def _output_cone(self) -> Set[str]:
        """All nets in the transitive fanin of comb_outputs (combinational,
        stopping at sources). Excludes dangling logic that feeds no output."""
        self._index()
        seen: Set[str] = set()
        stack = list(self.comb_outputs())
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            gi = self.driver.get(n)
            if gi is not None:
                stack.extend(self.gates[gi].ins)
        return seen

    def free_inputs(self) -> Set[str]:
        """Combinational free variables that actually affect an output: nets in
        the output cone that are undriven (PI bits, DFF.Q, output-feeding floats).
        Dangling/unreferenced nets are excluded so dangling removal is a no-op
        for equivalence; declared PI bits feeding an output are always kept."""
        cone = self._output_cone()
        free = {n for n in cone
                if n not in self.driver and n not in (CONST0, CONST1)}
        return free

    def sources(self) -> Set[str]:
        """Back-compat alias used by selftest: free combinational inputs."""
        return self.free_inputs()

    def _topo_order(self) -> List[int]:
        """Evaluation order of gate indices; raises on combinational cycle."""
        self._index()
        order: List[int] = []
        state: Dict[int, int] = {}  # gate idx -> 0 visiting / 1 done
        for start in range(len(self.gates)):
            if state.get(start) == 1:
                continue
            stack = [(start, False)]
            while stack:
                gi, processed = stack.pop()
                if processed:
                    state[gi] = 1
                    order.append(gi)
                    continue
                if state.get(gi) == 1:
                    continue
                if state.get(gi) == 0:
                    raise ParseError("combinational cycle detected")
                state[gi] = 0
                stack.append((gi, True))
                for s in self.gates[gi].ins:
                    di = self.driver.get(s)
                    if di is not None and state.get(di) != 1:
                        stack.append((di, False))
        return order


# ----------------------------- parsing -----------------------------

_COMMENT_BLOCK = re.compile(r"/\*.*?\*/", re.DOTALL)
_COMMENT_LINE = re.compile(r"//[^\n]*")
_RANGE = re.compile(r"\[\s*(\d+)\s*:\s*(\d+)\s*\]")
_MODULE = re.compile(r"\bmodule\s+(\w+)\s*(?:\((.*?)\))?\s*;", re.DOTALL)
_DECL = re.compile(r"^(input|output|wire)\b(.*)$", re.DOTALL)
_INST = re.compile(r"^(\w+)\s+(\w+)\s*\((.*)\)$", re.DOTALL)
_CONST = re.compile(r"^\d+'b([01])$")


def _canon(pin: str) -> str:
    """Normalize a pin token: collapse spaces, canonicalize constants."""
    pin = pin.strip()
    m = _CONST.match(pin.replace(" ", ""))
    if m:
        return CONST1 if m.group(1) == "1" else CONST0
    return re.sub(r"\s+", "", pin)


def _expand(decls: Dict[str, List[Optional[int]]]) -> List[str]:
    out: List[str] = []
    for base, bits in decls.items():
        for b in bits:
            out.append(base if b is None else f"{base}[{b}]")
    return out


def _parse_decl(kind: str, body: str, into: Dict[str, List[Optional[int]]]) -> None:
    body = body.strip().rstrip(";").strip()
    rng = _RANGE.search(body)
    bits: List[Optional[int]]
    if rng:
        hi, lo = int(rng.group(1)), int(rng.group(2))
        if hi >= lo:
            bits = list(range(lo, hi + 1))
        else:
            bits = list(range(hi, lo + 1))
        body = _RANGE.sub("", body)
    else:
        bits = [None]
    for name in body.split(","):
        name = name.strip()
        if not name:
            continue
        # widen if seen multiple times (port then wire redeclaration)
        prev = into.get(name)
        if prev is None or (prev == [None] and bits != [None]):
            into[name] = list(bits)


def _split_pins(arglist: str) -> List[str]:
    return [a.strip() for a in arglist.split(",") if a.strip()]


def parse(text: str) -> Netlist:
    text = _COMMENT_BLOCK.sub(" ", text)
    text = _COMMENT_LINE.sub(" ", text)

    # drop any embedded dff module definition (module dff ... endmodule)
    text = re.sub(r"\bmodule\s+dff\b.*?\bendmodule\b", " ", text, flags=re.DOTALL)

    nl = Netlist()
    mhead = _MODULE.search(text)
    if not mhead:
        raise ParseError("no module header found")
    nl.module = mhead.group(1)
    body = text[mhead.end():]
    end = body.find("endmodule")
    if end >= 0:
        body = body[:end]

    for stmt in body.split(";"):
        stmt = stmt.strip()
        if not stmt:
            continue
        decl = _DECL.match(stmt)
        if decl:
            kind = decl.group(1)
            if kind == "input":
                _parse_decl(kind, decl.group(2), nl.inputs)
            elif kind == "output":
                _parse_decl(kind, decl.group(2), nl.outputs)
            # 'wire' declarations carry no extra info we need
            continue
        inst = _INST.match(stmt)
        if not inst:
            raise ParseError(f"cannot parse statement: {stmt[:80]!r}")
        gtype, name, arglist = inst.group(1), inst.group(2), inst.group(3)
        if gtype == "dff":
            pins = _parse_dff_pins(arglist)
            nl.dffs.append(Dff(name=name, **pins))
        elif gtype in COMB_GATES:
            pins = [_canon(p) for p in _split_pins(arglist)]
            if gtype in GATES_1IN and len(pins) != 2:
                raise ParseError(f"{gtype} {name}: expected 2 pins, got {pins}")
            if gtype in GATES_2IN and len(pins) != 3:
                raise ParseError(f"{gtype} {name}: expected 3 pins, got {pins}")
            nl.gates.append(Gate(gtype=gtype, name=name, out=pins[0], ins=pins[1:]))
        else:
            raise ParseError(f"unknown gate type {gtype!r} in {name}")
    return nl


_PIN_NAMED = re.compile(r"\.(\w+)\s*\(\s*([^)]*?)\s*\)")


def _parse_dff_pins(arglist: str) -> Dict[str, str]:
    pins = {}
    for m in _PIN_NAMED.finditer(arglist):
        pins[m.group(1).lower()] = _canon(m.group(2))
    need = {"rn", "sn", "ck", "d", "q"}
    missing = need - set(pins)
    if missing:
        raise ParseError(f"dff missing pins {missing}: {arglist[:80]!r}")
    return {k: pins[k] for k in ("rn", "sn", "ck", "d", "q")}


# ----------------------- combinational equivalence -----------------------

@dataclass
class EquivResult:
    equivalent: Optional[bool]   # True / False / None (needs review)
    proven: bool                 # True if exhaustive; False if random-sim only
    detail: str

    def __bool__(self) -> bool:  # truthy only when proven-or-simulated equal
        return self.equivalent is True


def _apply(gtype: str, a: int, b: int, mask: int) -> int:
    if gtype == "and":
        return a & b
    if gtype == "or":
        return a | b
    if gtype == "nand":
        return (~(a & b)) & mask
    if gtype == "nor":
        return (~(a | b)) & mask
    if gtype == "xor":
        return a ^ b
    if gtype == "xnor":
        return (~(a ^ b)) & mask
    if gtype == "buf":
        return a
    if gtype == "not":
        return (~a) & mask
    raise ParseError(f"cannot evaluate gate type {gtype!r}")


def _simulate(nl: Netlist, assign: Dict[str, int], mask: int) -> Dict[str, int]:
    """Evaluate every comb output net given source patterns in `assign`."""
    val: Dict[str, int] = dict(assign)
    val[CONST0] = 0
    val[CONST1] = mask
    order = nl._topo_order()
    for gi in order:
        g = nl.gates[gi]
        ins = [val.get(s, 0) for s in g.ins]
        if g.gtype in GATES_1IN:
            val[g.out] = _apply(g.gtype, ins[0], 0, mask)
        else:
            val[g.out] = _apply(g.gtype, ins[0], ins[1], mask)
    return val


def _column(i: int, width: int) -> int:
    """Truth-table column pattern for variable i over `width` rows."""
    pat = 0
    block = 1 << i
    j = 0
    while j < width:
        if (j // block) & 1:
            pat |= (1 << j)
        j += 1
    return pat


def equiv(a: Netlist, b: Netlist, *, random_bits: int = 4096,
          rounds: int = 4, seed: int = 12345) -> EquivResult:
    """Combinational equivalence around PI/PO/DFF boundaries (QA Q30).

    PIs and POs are module ports (stable names). DFFs are matched by INSTANCE
    name, so the check survives renaming of the DFF.Q / DFF.D boundary nets that
    transformations (basis remap, depth opt, rename) routinely produce. Each
    matched DFF contributes one shared state variable (its Q); we then require
    every PO bit and every matched DFF's D-input to be an identical function of
    {PI bits, DFF states, output-feeding floats}.
    """
    pis_a, pis_b = set(_expand(a.inputs)), set(_expand(b.inputs))
    pos_a, pos_b = set(_expand(a.outputs)), set(_expand(b.outputs))
    if pis_a != pis_b:
        d = sorted(pis_a ^ pis_b)[:8]
        return EquivResult(None, False, f"primary-input bit sets differ, e.g. {d}; needs review")
    if pos_a != pos_b:
        d = sorted(pos_a ^ pos_b)[:8]
        return EquivResult(None, False, f"primary-output bit sets differ, e.g. {d}; needs review")

    names_a = {d.name for d in a.dffs}
    names_b = {d.name for d in b.dffs}
    if names_a != names_b:
        d = sorted(names_a ^ names_b)[:8]
        return EquivResult(None, False,
                           f"DFF instance-name sets differ ({len(names_a)} vs {len(names_b)}), "
                           f"e.g. {d}; cannot align state boundary - needs abc cec / manual review")

    a_by = {d.name: d for d in a.dffs}
    b_by = {d.name: d for d in b.dffs}
    qa = {d.q for d in a.dffs}
    qb = {d.q for d in b.dffs}
    # A21.1: undriven/X nets are ignored (read as 0).  Do not align floating
    # net names across designs: rewrites may sweep or rename an output-feeding
    # float, and both simulators should see an unassigned read as 0.
    fa = a.free_inputs() - pis_a - qa
    fb = b.free_inputs() - pis_b - qb

    pis = sorted(pis_a)
    dnames = sorted(names_a)
    pos_list = sorted(pos_a)
    free_ids = ([("pi", n) for n in pis] + [("q", n) for n in dnames])
    nfree = len(free_ids)
    ndff, npo = len(dnames), len(pos_list)

    def _assign(by: Dict[str, Dff], qkey, patterns) -> Dict[str, int]:
        asg = {n: patterns[("pi", n)] for n in pis}
        for nm in dnames:
            asg[by[nm].q] = patterns[("q", nm)]
        return asg

    def _compare(patterns, mask) -> Optional[str]:
        va = _simulate(a, _assign(a_by, "q", patterns), mask)
        vb = _simulate(b, _assign(b_by, "q", patterns), mask)
        for po in pos_list:
            if va.get(po, 0) != vb.get(po, 0):
                return f"PO {po!r}"
        for nm in dnames:
            if va.get(a_by[nm].d, 0) != vb.get(b_by[nm].d, 0):
                return f"DFF {nm} D-input"
        return None

    if nfree <= 18:
        width = 1 << nfree
        mask = (1 << width) - 1
        patterns = {fid: _column(i, width) for i, fid in enumerate(free_ids)}
        bad = _compare(patterns, mask)
        if bad:
            return EquivResult(False, True, f"exhaustive mismatch on {bad}")
        return EquivResult(True, True,
                           f"exhaustive over 2^{nfree} inputs; {npo} POs + {ndff} DFF D-inputs match")

    mask = (1 << random_bits) - 1
    rng = random.Random(seed)
    for r in range(rounds):
        patterns = {fid: rng.getrandbits(random_bits) for fid in free_ids}
        bad = _compare(patterns, mask)
        if bad:
            return EquivResult(False, False, f"random-sim mismatch on {bad} (round {r})")
    total = random_bits * rounds
    return EquivResult(True, False,
                       f"random-sim equal over {total} vectors ({nfree} free: {len(pis)} PI-bits "
                       f"+ {ndff} DFF; floats read as 0: {len(fa)} vs {len(fb)}; "
                       f"comparing {npo} POs + {ndff} DFF "
                       "D-inputs); high-confidence, not a proof")


# convenience -----------------------------------------------------------

def parse_file(path: str) -> Netlist:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return parse(fh.read())


def equiv_files(path_a: str, path_b: str, **kw) -> EquivResult:
    return equiv(parse_file(path_a), parse_file(path_b), **kw)
