"""
netlist.py  -  Internal representation of a flat gate-level netlist.

This is the single source of truth shared by every other module.  The
design is parsed once into a `Design` object; analysis and transformation
modules read/mutate this object and the Verilog writer serialises it back.

Key modelling decisions (see Problem-A spec + Q&A):
  * One module only, flat, no hierarchy.
  * Primitive gates: and/or/nand/nor/xor/xnor  (2-input, 1-output)
                     not/buf                   (1-input, 1-output)
  * Flip-flop:       dff(.RN, .SN, .CK, .D, .Q)  (Q19/Q12: RN active-low
                     reset, SN active-low set).  For *combinational*
                     reasoning (Q21.2 / Q30) we treat DFF.Q like a primary
                     input (a source) and DFF.D like a primary output
                     (a sink).  CK/RN/SN are loads (fanout sinks, Q29).
  * A "net" is a single bit.  Buses declared as `[msb:lsb]` are expanded
    into bit-nets named  "name[i]".  Scalars keep their plain name.
  * Constants are the two special nets "1'b0" and "1'b1".
  * Single-driver assumption: every net is driven by exactly one gate
    output, or is a PI / DFF.Q / constant.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

# ---------------------------------------------------------------------------
# Gate type tables
# ---------------------------------------------------------------------------
COMB_2IN = {"and", "or", "nand", "nor", "xor", "xnor"}
COMB_1IN = {"not", "buf"}
COMB_TYPES = COMB_2IN | COMB_1IN
ALL_TYPES = COMB_TYPES | {"dff"}

CONST0 = "1'b0"
CONST1 = "1'b1"
CONSTS = {CONST0, CONST1}


def is_const(net: str) -> bool:
    return net in CONSTS


class Gate:
    """A single primitive-gate or DFF instance."""

    __slots__ = ("type", "name", "out", "fanin", "ck", "rn", "sn")

    def __init__(self, gtype: str, name: str):
        self.type: str = gtype          # one of ALL_TYPES
        self.name: str = name           # instance name, e.g. "g12"
        self.out: str = ""              # output net (Q for dff)
        self.fanin: List[str] = []      # combinational input nets
        # DFF-only control pins (None for combinational gates)
        self.ck: Optional[str] = None
        self.rn: Optional[str] = None
        self.sn: Optional[str] = None

    @property
    def is_dff(self) -> bool:
        return self.type == "dff"

    def all_input_nets(self) -> List[str]:
        """Every net this instance *reads* (for fanout / load counting)."""
        if self.is_dff:
            pins = list(self.fanin)  # D
            for p in (self.ck, self.rn, self.sn):
                if p is not None:
                    pins.append(p)
            return pins
        return list(self.fanin)

    def __repr__(self) -> str:
        return "<Gate {} {} out={} in={}>".format(
            self.type, self.name, self.out, self.fanin
        )


class Design:
    """A complete flat netlist."""

    def __init__(self) -> None:
        self.module: str = "top"
        # ordered list of port names exactly as they appear in module(...)
        self.port_order: List[str] = []
        # declarations: name -> (direction, msb, lsb)  ; scalar -> msb=lsb=None
        self.inputs: Dict[str, Tuple[Optional[int], Optional[int]]] = {}
        self.outputs: Dict[str, Tuple[Optional[int], Optional[int]]] = {}
        self.wires: Dict[str, Tuple[Optional[int], Optional[int]]] = {}
        # instance name -> Gate
        self.gates: Dict[str, Gate] = {}

        # ---- derived indices (rebuilt by rebuild_index) ----
        self.driver: Dict[str, str] = {}          # net -> gate instance name
        self.loads: Dict[str, List[str]] = {}     # net -> [gate names reading it]
        self.pi_bits: Set[str] = set()            # expanded PI bit nets
        self.po_bits: Set[str] = set()            # expanded PO bit nets
        self._dirty = True

    # ------------------------------------------------------------------ #
    # bus expansion helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def expand(name: str, rng: Tuple[Optional[int], Optional[int]]) -> List[str]:
        """Expand a declared name+range into its bit-net names."""
        msb, lsb = rng
        if msb is None:
            return [name]
        lo, hi = (lsb, msb) if msb >= lsb else (msb, lsb)
        return ["{}[{}]".format(name, i) for i in range(lo, hi + 1)]

    @staticmethod
    def base_name(net: str) -> str:
        """'n3[23]' -> 'n3' ; 'n5' -> 'n5'."""
        b = net.find("[")
        return net[:b] if b >= 0 else net

    # ------------------------------------------------------------------ #
    # index construction
    # ------------------------------------------------------------------ #
    def rebuild_index(self) -> None:
        """Recompute driver / loads / PI / PO maps.  Call after any edit."""
        self.driver = {}
        self.loads = {}
        # primary input / output bit sets
        self.pi_bits = set()
        for nm, rng in self.inputs.items():
            self.pi_bits.update(self.expand(nm, rng))
        self.po_bits = set()
        for nm, rng in self.outputs.items():
            self.po_bits.update(self.expand(nm, rng))

        for g in self.gates.values():
            if g.out:
                self.driver[g.out] = g.name
            for net in g.all_input_nets():
                self.loads.setdefault(net, []).append(g.name)
        # make sure constant/PI nets have a load entry if used
        self._dirty = False

    def ensure_index(self) -> None:
        if self._dirty:
            self.rebuild_index()

    def mark_dirty(self) -> None:
        self._dirty = True

    # ------------------------------------------------------------------ #
    # net classification
    # ------------------------------------------------------------------ #
    def net_kind(self, net: str) -> str:
        """Return 'const' | 'pi' | 'dffq' | 'gate' | 'pi_or_float'."""
        self.ensure_index()
        if is_const(net):
            return "const"
        if net in self.pi_bits:
            return "pi"
        drv = self.driver.get(net)
        if drv is not None:
            g = self.gates[drv]
            return "dffq" if g.is_dff else "gate"
        return "pi_or_float"   # undriven net (floating, Q5.6) -> treat as source

    def is_source(self, net: str) -> bool:
        """A combinational *source*: PI, constant, DFF.Q, or floating net."""
        k = self.net_kind(net)
        return k in ("const", "pi", "dffq", "pi_or_float")

    # ------------------------------------------------------------------ #
    # name allocation for transforms
    # ------------------------------------------------------------------ #
    # Verilog puts net names and instance names in ONE module-scope
    # namespace, so a fresh identifier must dodge both.  A single shared
    # counter guarantees new_net() and new_inst() can never hand out the
    # same string even when callers pass the same hint (`_emit` does).
    _uid_seq = 0

    def _ident_taken(self, cand: str) -> bool:
        """True if `cand` already names a net *or* an instance."""
        return (cand in self.gates or cand in self.driver
                or cand in self.wires or cand in self.inputs
                or cand in self.outputs)

    def _new_ident(self, hint: str) -> str:
        while True:
            self._uid_seq += 1
            cand = "{}_{}".format(hint, self._uid_seq)
            if not self._ident_taken(cand):
                return cand

    def new_net(self, hint: str = "nx") -> str:
        """Allocate a fresh scalar wire name not used anywhere."""
        cand = self._new_ident(hint)
        self.wires[cand] = (None, None)
        return cand

    def new_inst(self, hint: str = "u") -> str:
        """Allocate a fresh instance name not used anywhere.

        Reserved in `wires` is wrong for an instance, so we only bump the
        shared counter; the caller registers it in `gates` immediately.
        """
        return self._new_ident(hint)

    # ------------------------------------------------------------------ #
    # basic stats
    # ------------------------------------------------------------------ #
    def gate_type_counts(self) -> Dict[str, int]:
        counts = {t: 0 for t in ["and", "or", "not", "nand",
                                 "nor", "xor", "xnor", "buf", "dff"]}
        for g in self.gates.values():
            counts[g.type] = counts.get(g.type, 0) + 1
        return counts

    def total_gate_count(self) -> int:
        return len(self.gates)

    def clone(self) -> "Design":
        """Deep-ish copy used to snapshot the original design (Q&A: compare
        current vs originally-loaded netlist)."""
        d = Design()
        d.module = self.module
        d.port_order = list(self.port_order)
        d.inputs = dict(self.inputs)
        d.outputs = dict(self.outputs)
        d.wires = dict(self.wires)
        for name, g in self.gates.items():
            ng = Gate(g.type, g.name)
            ng.out = g.out
            ng.fanin = list(g.fanin)
            ng.ck, ng.rn, ng.sn = g.ck, g.rn, g.sn
            d.gates[name] = ng
        d.rebuild_index()
        return d
