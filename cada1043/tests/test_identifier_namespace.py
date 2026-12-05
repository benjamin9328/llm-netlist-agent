#!/usr/bin/env python3
"""
test_identifier_namespace.py - net names and instance names share ONE scope.

Verilog resolves nets and module/gate instances in the same module-level
namespace, so `wire buf_1;` plus `buf buf_1(buf_1, x);` is a hard syntax
error in any conforming parser even though our own reader keeps the two in
separate dicts and happily round-trips it.

Design.new_net() and Design.new_inst() used to run off two independent
counters and each checked only its own half of the namespace, so any caller
passing the same hint to both (transforms._emit does exactly that) produced
a colliding pair.  These tests pin the invariant down at three levels:

  1. the allocator never hands out one string for both roles,
  2. a real transform (buffer insertion) emits distinct names,
  3. the serialised Verilog for every public case has no net/instance clash.

Run:  python tests/test_identifier_namespace.py
"""
import glob
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import transforms as tr                    # noqa: E402
import verilog_writer as vw                # noqa: E402
from netlist import Design, Gate           # noqa: E402
from verilog_reader import parse_file      # noqa: E402

CASES = os.path.join(HERE, "..", "..", "testcases", "cases")

_DECL = re.compile(r"^\s*(?:input|output|wire)\s+(?:\[[^\]]*\]\s*)?(.+?);\s*$")
_INST = re.compile(r"^\s*(?:and|or|nand|nor|xor|xnor|not|buf|dff)\s+(\S+?)\s*\(")


def collisions_in_text(text):
    """Return identifiers declared as a net AND used as an instance name."""
    nets, insts = set(), set()
    for line in text.splitlines():
        mi = _INST.match(line)
        if mi:
            insts.add(mi.group(1))
            continue
        md = _DECL.match(line)
        if md:
            for nm in md.group(1).split(","):
                nm = nm.strip()
                if nm:
                    nets.add(Design.base_name(nm))
    return sorted(nets & insts)


def test_allocator_never_collides(fails):
    d = Design()
    d.module = "top"
    d.inputs = {"a": (None, None)}
    d.outputs = {"z": (None, None)}
    d.rebuild_index()

    seen = set()
    for _ in range(200):
        for hint in ("buf", "inv", "u", "cc", "pf"):
            for name in (d.new_net(hint), d.new_inst(hint)):
                if name in seen:
                    fails.append(("allocator", "duplicate identifier " + name))
                seen.add(name)
    # allocated names must also dodge identifiers that already exist
    for reserved in ("a", "z"):
        if reserved in seen:
            fails.append(("allocator", "reused declared port " + reserved))


def test_allocator_dodges_existing(fails):
    """A name already used by a *gate* must not be handed out as a net."""
    d = Design()
    g = Gate("buf", "buf_1")
    g.out, g.fanin = "n_out", ["n_in"]
    d.gates["buf_1"] = g
    d.rebuild_index()
    if d.new_net("buf") == "buf_1":
        fails.append(("allocator", "new_net collided with existing gate buf_1"))

    d2 = Design()
    d2.wires = {"inv_1": (None, None)}
    d2.rebuild_index()
    if d2.new_inst("inv") == "inv_1":
        fails.append(("allocator", "new_inst collided with existing wire inv_1"))


def test_buffer_insertion_emits_clean_verilog(fails):
    """transforms._emit passes ONE hint to both allocators - the original bug."""
    d = Design()
    d.module = "top"
    d.port_order = ["a", "z"]
    d.inputs = {"a": (None, None)}
    d.outputs = {"z": (None, None)}
    for i in range(12):
        g = Gate("buf", "g%d" % i)
        g.out = "z" if i == 0 else "w%d" % i
        g.fanin = ["a"]
        d.gates[g.name] = g
    d.rebuild_index()

    added = tr.limit_fanout(d, 2)
    if not added:
        fails.append(("buffer", "limit_fanout inserted nothing; test is vacuous"))
    bad = collisions_in_text(vw.write_text(d))
    if bad:
        fails.append(("buffer", "net/instance collision: " + ", ".join(bad[:5])))


def test_bit_nets_get_a_bus_declaration(fails):
    """Undeclared bit nets must be re-declared as a bus, not as scalars.

    `wire n10[0];` is an ARRAY declaration in Verilog, so the next bit
    redeclares the same identifier and the file stops parsing.  An ABC
    round-trip can drop a bus declaration while its bit nets survive, which
    is when the writer takes this path.
    """
    d = Design()
    d.module = "top"
    d.port_order = ["a", "z"]
    d.inputs = {"a": (None, None)}
    d.outputs = {"z": (None, None)}
    prev = "a"
    for i in range(4):                       # n10[0..3] driven, "n10" undeclared
        g = Gate("buf", "gb%d" % i)
        g.out, g.fanin = "n10[%d]" % i, [prev]
        d.gates[g.name] = g
        prev = g.out
    gz = Gate("buf", "gz")
    gz.out, gz.fanin = "z", [prev]
    d.gates["gz"] = gz
    d.rebuild_index()

    text = vw.write_text(d)
    scalar_bit = re.search(r"^\s*wire\b[^;]*?\bn10\[\d+\]", text, re.M)
    if scalar_bit:
        fails.append(("bus", "bit name declared as a scalar: %s"
                      % scalar_bit.group(0).strip()))
    if not re.search(r"^\s*wire\s*\[\s*3\s*:\s*0\s*\]\s*n10\s*;", text, re.M):
        fails.append(("bus", "expected 'wire [3:0] n10;' in the written netlist"))
    # and the whole file must still be self-consistent
    bad = collisions_in_text(text)
    if bad:
        fails.append(("bus", "net/instance collision: " + ", ".join(bad[:5])))


def test_public_outputs_clean(fails):
    """Any <case>_out.v left by run_all_offline.py must also be clash-free."""
    outs = sorted(glob.glob(os.path.join(CASES, "*_out.v")))
    for path in outs:
        text = open(path, encoding="utf-8", errors="replace").read()
        bad = collisions_in_text(text)
        if bad:
            fails.append((os.path.basename(path),
                          "net/instance collision: " + ", ".join(bad[:5])))
    return len(outs)


def main():
    fails = []
    test_allocator_never_collides(fails)
    test_allocator_dodges_existing(fails)
    test_buffer_insertion_emits_clean_verilog(fails)
    test_bit_nets_get_a_bus_declaration(fails)
    n_out = test_public_outputs_clean(fails)

    # the reader must still accept everything we just built
    for path in sorted(glob.glob(os.path.join(CASES, "*_out.v")))[:3]:
        try:
            parse_file(path)
        except Exception as exc:                      # noqa: BLE001
            fails.append((os.path.basename(path), "reparse failed: %s" % exc))

    print("identifier namespace: checked allocator + limit_fanout + "
          "%d written netlist(s)" % n_out)
    if n_out == 0:
        print("  NOTE: no <case>_out.v present; run tests/run_all_offline.py "
              "first for full coverage.")
    for where, why in fails:
        print("  FAIL %-16s %s" % (where, why))
    print("identifier namespace: %s" % ("FAIL" if fails else "PASS"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
