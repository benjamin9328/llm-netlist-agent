"""
verilog_reader_slang.py  -  Industrial-strength gate-level Verilog parser backed
by `slang` (pyslang), a fast, widely-used C++ SystemVerilog front end.

Why: the offline engine cannot pip-install at runtime, but a compiled parser can
be BUNDLED (pyslang ships manylinux wheels -> RHEL8 compatible, PyInstaller can
embed the extension).  Unlike a synthesis tool (Yosys) it does NOT normalise
gates (nand stays nand), so original gate types / instance names / pin
connections are preserved -- exactly what the analysis questions need.

The contest-specific hand parser is faster on native TSRI measurements and is
therefore the default for the constrained official grammar.  This module is the
robustness fallback for an input that the hand parser explicitly rejects, and
can be selected first for diagnostics with ``CADA_USE_SLANG=1``.

Public API mirrors verilog_reader: parse_text(str) / parse_file(path) -> Design.
Raises SlangUnavailable if pyslang can't be imported, VerilogError on a parse
that slang rejects, so the caller can fall back.
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

from netlist import Design, Gate, ALL_TYPES, CONST0, CONST1


class SlangUnavailable(Exception):
    pass


class VerilogError(Exception):
    pass


try:
    import pyslang as _ps
    _SK = _ps.syntax.SyntaxKind
    _HAVE = True
except Exception:                       # pragma: no cover
    _HAVE = False


def available() -> bool:
    return _HAVE


_CONST = re.compile(r"^\d*'b([01])$", re.I)
_NAMED = re.compile(r"\.(\w+)\s*\(\s*(.*?)\s*\)\s*$", re.S)


def _norm(tok: str) -> str:
    tok = tok.strip()
    m = _CONST.match(tok)
    if m:
        return CONST1 if m.group(1) == "1" else CONST0
    return re.sub(r"\s+", "", tok)       # collapse 'name [ i ]' -> 'name[i]'


def _range_of(node) -> Tuple[Optional[int], Optional[int]]:
    """Extract [msb:lsb] from a declaration node's text (None,None if scalar)."""
    m = re.search(r"\[\s*(\d+)\s*:\s*(\d+)\s*\]", str(node))
    if m:
        return int(m.group(1)), int(m.group(2))
    return None, None


def _conn_nets(inst):
    """Ordered connection net names for a primitive gate instance."""
    nets = []
    for c in inst.connections:
        if c.kind == _SK.OrderedPortConnection:
            nets.append(_norm(str(c)))
    return nets


def _named_conns(inst):
    """{PIN: net} for a module (dff) instance."""
    pins = {}
    for c in inst.connections:
        if c.kind == _SK.NamedPortConnection:
            m = _NAMED.match(str(c).strip())
            if m:
                pins[m.group(1)] = _norm(m.group(2))
    return pins


def parse_text(text: str) -> Design:
    if not _HAVE:
        raise SlangUnavailable("pyslang not importable")
    tree = _ps.syntax.SyntaxTree.fromText(text)
    for d in tree.diagnostics:
        if d.isError():
            raise VerilogError("slang parse error: " + str(d))

    # locate the (single) module; root is the ModuleDeclaration itself for a
    # one-module file, else search the compilation unit's top members.
    mod = tree.root
    if mod.kind != _SK.ModuleDeclaration:
        mod = next((m for m in _members(mod)
                    if m.kind == _SK.ModuleDeclaration), None)
    if mod is None:
        raise VerilogError("no module found")

    design = Design()
    try:
        design.module = mod.header.name.valueText
    except Exception:
        pass
    try:
        for p in mod.header.ports.ports:
            nm = re.sub(r"\s+", "", str(p).strip())
            if nm and nm != ",":
                design.port_order.append(nm)
    except Exception:
        pass

    # SHALLOW pass over the module body only (no descent into expressions/tokens
    # -- recursing the full tree of a ~96k-gate design in Python is far too slow).
    for node in _members(mod):
        k = node.kind
        if k == _SK.PrimitiveInstantiation:
            gtype = str(node.type).strip().lower()
            if gtype in ALL_TYPES:
                for inst in node.instances:
                    nets = _conn_nets(inst)
                    if not nets:
                        continue
                    g = Gate(gtype, inst.decl.name.valueText)
                    g.out, g.fanin = nets[0], nets[1:]
                    design.gates[g.name] = g
        elif k == _SK.HierarchyInstantiation:
            if str(node.type).strip().lower() == "dff":
                for inst in node.instances:
                    pins = _named_conns(inst)
                    g = Gate("dff", inst.decl.name.valueText)
                    g.out = pins.get("Q", "")
                    d = pins.get("D", "")
                    g.fanin = [d] if d else []
                    g.ck = pins.get("CK")
                    g.rn = pins.get("RN")
                    g.sn = pins.get("SN")
                    design.gates[g.name] = g
        elif k in (_SK.PortDeclaration, _SK.NetDeclaration, _SK.DataDeclaration):
            _decl(design, node)

    design.rebuild_index()
    return design


def _members(node):
    try:
        return list(node.members)
    except Exception:
        return []


def _decl(design: Design, node) -> None:
    """Fill inputs/outputs/wires from a declaration node."""
    txt = str(node)
    parts = txt.lstrip().split(None, 1)
    kw = parts[0].lower() if parts else ""
    if kw not in ("input", "output", "inout", "wire", "reg", "tri",
                  "supply0", "supply1"):
        return
    rng = _range_of(node)
    names = []

    def grab(n):
        try:
            if n.kind == _SK.Declarator:
                names.append(n.name.valueText)
        except Exception:
            pass
        try:
            for ch in n:
                grab(ch)
        except TypeError:
            pass
    grab(node)
    if not names:    # fallback: identifiers after the (range) in the text
        body = re.sub(r"^\s*\w+\s*(\[\s*\d+\s*:\s*\d+\s*\])?", "", txt)
        names = [n for n in body.replace(";", "").split(",") if n.strip()]
    for nm in names:
        nm = re.sub(r"\s+", "", nm)
        if not nm:
            continue
        if kw in ("input", "inout"):
            design.inputs[nm] = rng
        elif kw == "output":
            design.outputs[nm] = rng
        elif nm not in design.inputs and nm not in design.outputs:
            design.wires[nm] = rng


def parse_file(path: str) -> Design:
    with open(path, "r", errors="replace") as fh:
        return parse_text(fh.read())
