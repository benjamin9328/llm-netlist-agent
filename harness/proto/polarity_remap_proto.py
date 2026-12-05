#!/usr/bin/env python3
"""
polarity_remap_proto.py - diagnostic prototype for AND/NOT polarity remapping.

This harness does not change the production engine.  It extracts the current
critical endpoint cone from a testcase and rebuilds that cone using only AND and
NOT while memoizing both positive and negative phases of each net.  The goal is
to measure whether polarity sharing can reduce the AND/NOT depth beyond ABC's
technology mapping on cases such as test28/test29.

Run:
    python harness/polarity_remap_proto.py test28 test29
"""
from __future__ import annotations

import os
import random
import sys
import time
from typing import Dict, List, Tuple

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
SRC = os.path.join(ROOT, "cada1043", "src")
sys.path.insert(0, SRC)

from netlist import Design, Gate, CONST0, CONST1, is_const  # noqa: E402
from verilog_reader import parse_file  # noqa: E402
import analysis as an  # noqa: E402
import funceq as fe  # noqa: E402


def _endpoint_net(d: Design, where: str) -> str:
    if where.startswith("flip-flop ") and where.endswith(".D"):
        ff = where[len("flip-flop "):-2]
        return d.gates[ff].fanin[0]
    if where.startswith("output "):
        return where[len("output "):]
    return where


class PolarityBuilder:
    def __init__(self, src: Design) -> None:
        self.src = src
        self.dst = Design()
        self.dst.module = "cone"
        self.dst.inputs = {}
        self.dst.outputs = {"out": (None, None)}
        self.dst.wires = {}
        self.memo: Dict[Tuple[str, int], str] = {}
        self.active: Dict[Tuple[str, int], str] = {}
        self.struct: Dict[Tuple[str, Tuple[str, ...]], str] = {}
        self.inv_of: Dict[str, str] = {}
        self.seq = 0

    def _new_net(self, hint: str = "p") -> str:
        while True:
            self.seq += 1
            n = "__pol_{}{}".format(hint, self.seq)
            if n not in self.dst.inputs and n not in self.dst.outputs and n not in self.dst.wires:
                self.dst.wires[n] = (None, None)
                return n

    def _add(self, typ: str, out: str, ins: List[str]) -> str:
        g = Gate(typ, "__pol_g{}".format(len(self.dst.gates)))
        g.out = out
        g.fanin = list(ins)
        self.dst.gates[g.name] = g
        return out

    def _and(self, a: str, b: str) -> str:
        if a == CONST0 or b == CONST0:
            return CONST0
        if a == CONST1:
            return b
        if b == CONST1:
            return a
        ins = tuple(sorted((a, b)))
        key = ("and", ins)
        if key not in self.struct:
            self.struct[key] = self._add("and", self._new_net("a"), list(ins))
        return self.struct[key]

    def _not(self, x: str) -> str:
        if x == CONST0:
            return CONST1
        if x == CONST1:
            return CONST0
        if x in self.inv_of:
            return self.inv_of[x]
        key = ("not", (x,))
        if key not in self.struct:
            out = self._add("not", self._new_net("n"), [x])
            self.struct[key] = out
            self.inv_of[x] = out
            self.inv_of[out] = x
        return self.struct[key]

    def _source(self, net: str) -> str:
        if is_const(net):
            return net
        if net not in self.dst.inputs:
            self.dst.inputs[net] = (None, None)
        return net

    def phase(self, net: str, inv: int = 0) -> str:
        key = (net, inv)
        if key in self.memo:
            return self.memo[key]
        if key in self.active:
            raise ValueError("combinational recursion while rebuilding {} phase {}".format(net, inv))
        self.active[key] = ""
        g = an.comb_driver_gate(self.src, net)
        if g is None:
            pos = self._source(net)
            val = self._not(pos) if inv else pos
            self.memo[key] = val
            self.active.pop(key, None)
            return val

        t = g.type
        ins = list(g.fanin)

        if t == "buf":
            val = self.phase(ins[0], inv)
        elif t == "not":
            val = self.phase(ins[0], 1 - inv)
        elif t == "and":
            val = self._and(self.phase(ins[0], 0), self.phase(ins[1], 0)) if not inv else \
                self._not(self._and(self.phase(ins[0], 0), self.phase(ins[1], 0)))
        elif t == "nand":
            # NAND's negative phase is the plain AND, avoiding an explicit NOT
            # when a downstream NAND/NOR consumes the inverted polarity.
            val = self._and(self.phase(ins[0], 0), self.phase(ins[1], 0)) if inv else \
                self._not(self._and(self.phase(ins[0], 0), self.phase(ins[1], 0)))
        elif t == "or":
            # a|b = ~(~a & ~b)
            neg = self._and(self.phase(ins[0], 1), self.phase(ins[1], 1))
            val = neg if inv else self._not(neg)
        elif t == "nor":
            neg = self._and(self.phase(ins[0], 1), self.phase(ins[1], 1))
            val = self._not(neg) if inv else neg
        elif t == "xor":
            val = self._xor(ins[0], ins[1], inv)
        elif t == "xnor":
            val = self._xor(ins[0], ins[1], 1 - inv)
        else:
            raise ValueError("unsupported gate type " + t)

        self.memo[key] = val
        self.active.pop(key, None)
        return val

    def _xor(self, a: str, b: str, inv: int) -> str:
        # XOR = (a & ~b) | (~a & b); OR is emitted as De Morgan.
        t1 = self._and(self.phase(a, 0), self.phase(b, 1))
        t2 = self._and(self.phase(a, 1), self.phase(b, 0))
        neg_or = self._and(self._not(t1), self._not(t2))
        xor = self._not(neg_or)
        return self._not(xor) if inv else xor

    def build(self, root: str) -> Design:
        out = self.phase(root, 0)
        if out == "out":
            pass
        elif is_const(out):
            self._add("buf", "out", [out])
        else:
            self._add("buf", "out", [out])
        self.dst.rebuild_index()
        return self.dst


def _depth_path_types(d: Design, root: str) -> Dict[str, int]:
    memo = an.net_depth_map(d)
    counts: Dict[str, int] = {}
    n = root
    seen = set()
    while n not in seen:
        seen.add(n)
        g = an.comb_driver_gate(d, n)
        if g is None:
            break
        counts[g.type] = counts.get(g.type, 0) + 1
        if not g.fanin:
            break
        n = max(g.fanin, key=lambda x: memo.get(x, 0))
        if memo.get(n, 0) == 0:
            break
    return counts


def _random_equiv(orig: Design, root: str, cone: Design, rounds: int = 8) -> bool:
    srcs = sorted(set(fe.support_sources(orig, [root])) | set(cone.pi_bits))
    rng = random.Random(0xCADA)
    mask = (1 << 1024) - 1
    for _ in range(rounds):
        assign = {s: rng.getrandbits(1024) for s in srcs}
        vo = fe.simulate(orig, [root], assign, mask).get(root, 0) & mask
        vc = fe.simulate(cone, ["out"], assign, mask).get("out", 0) & mask
        if vo != vc:
            return False
    return True


def run(case: str, equiv_rounds: int = 0) -> None:
    t0 = time.perf_counter()
    d = parse_file(os.path.join(ROOT, "testcases", "cases", case, case + ".v"))
    depth, where = an.max_comb_depth_full_where(d)
    root = _endpoint_net(d, where)
    t1 = time.perf_counter()
    b = PolarityBuilder(d)
    cone = b.build(root)
    t2 = time.perf_counter()
    print("{} build complete gates={} memo={} struct={} time={:.2f}s".format(
        case, cone.total_gate_count(), len(b.memo), len(b.struct), t2 - t1), flush=True)
    cdepth = an.cone_depth(cone, "out")
    t3 = time.perf_counter()
    equiv = "skipped"
    if equiv_rounds > 0:
        equiv = str(_random_equiv(d, root, cone, equiv_rounds))
    t4 = time.perf_counter()
    print("\n{} critical {} depth={} root={}".format(case, where, depth, root))
    print("original path types:", _depth_path_types(d, root))
    print("polarity cone depth={} gates={} counts={} equiv={}".format(
        cdepth, cone.total_gate_count(), cone.gate_type_counts(), equiv))
    print("timing parse+locate={:.2f}s build={:.2f}s depth={:.2f}s equiv={:.2f}s".format(
        t1 - t0, t2 - t1, t3 - t2, t4 - t3))


def main(argv: List[str]) -> int:
    equiv_rounds = 0
    cases: List[str] = []
    i = 0
    while i < len(argv):
        if argv[i] == "--equiv-rounds":
            i += 1
            equiv_rounds = int(argv[i])
        else:
            cases.append(argv[i])
        i += 1
    for case in cases or ["test28", "test29", "test30"]:
        run(case, equiv_rounds)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
