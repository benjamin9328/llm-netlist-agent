"""
verilog_reader.py  -  Robust gate-level Verilog parser.

Handles exactly the subset defined in Problem-A Section 3.2 (confirmed by
Q2/Q22): the 8 built-in primitive keywords + dff, scalar & bus signals,
1'b0 / 1'b1 constants, explicit instance names (Q1), possibly floating
ports (Q5.6).  No `assign`, no library cells.

The parser is comment- and whitespace-tolerant and never raises on the
released benchmarks; on truly malformed input it raises VerilogError so the
agent can report the failure rather than crash.
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

from netlist import Design, Gate, ALL_TYPES, CONST0, CONST1


class VerilogError(Exception):
    pass


_COMMENT_BLOCK = re.compile(r"/\*.*?\*/", re.S)
_COMMENT_LINE = re.compile(r"//[^\n]*")
_CONST = re.compile(r"^\d*'b([01])$", re.I)
_RANGE = re.compile(r"\[\s*(\d+)\s*:\s*(\d+)\s*\]")
_DECL_KW = ("input", "output", "inout", "wire", "reg", "tri", "supply0",
            "supply1")


def _strip_comments(text: str) -> str:
    text = _COMMENT_BLOCK.sub(" ", text)
    text = _COMMENT_LINE.sub(" ", text)
    return text


def _norm_net(tok: str) -> str:
    """Normalise a connection token to a canonical net name."""
    tok = tok.strip()
    m = _CONST.match(tok)
    if m:
        return CONST1 if m.group(1) == "1" else CONST0
    # collapse internal whitespace inside  name [ idx ]
    tok = re.sub(r"\s+", "", tok)
    return tok


def _split_top_commas(s: str) -> List[str]:
    """Split on commas that are not inside () or []."""
    out, depth, cur = [], 0, []
    for ch in s:
        if ch in "([":
            depth += 1
            cur.append(ch)
        elif ch in ")]":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if cur:
        out.append("".join(cur))
    return [x.strip() for x in out if x.strip()]


def _parse_range(decl_body: str) -> Tuple[Optional[int], Optional[int], str]:
    """Return (msb, lsb, remainder-without-range)."""
    m = _RANGE.search(decl_body)
    if not m:
        return None, None, decl_body
    msb, lsb = int(m.group(1)), int(m.group(2))
    remainder = decl_body[:m.start()] + decl_body[m.end():]
    return msb, lsb, remainder


def parse_file(path: str, budget=None) -> Design:
    if budget is not None:
        budget.ensure_can_start_phase("Verilog file read")
    with open(path, "r", errors="replace") as fh:
        text = fh.read()
    if budget is not None:
        budget.check_hard()
    return parse_text(text, budget=budget)


def parse_text(text: str, budget=None) -> Design:
    """Parse official netlists with the deterministic hand parser by default.

    Native TSRI measurements show that the hand parser is consistently faster
    for the contest's constrained flat primitive-netlist grammar.  If it
    explicitly rejects an input, the bundled industrial ``pyslang`` front end
    remains a robustness fallback.

    ``CADA_USE_SLANG=1`` tries pyslang first for diagnostics.  If pyslang is
    unavailable or rejects the input, the hand parser is still attempted.
    ``CADA_NO_SLANG=1`` disables pyslang completely and takes precedence when
    both variables are set.
    """
    import os
    no_slang = bool(os.environ.get("CADA_NO_SLANG"))
    use_slang = bool(os.environ.get("CADA_USE_SLANG")) and not no_slang

    if use_slang:
        if budget is not None:
            budget.ensure_can_start_phase("pyslang parser")
        try:
            import verilog_reader_slang as _vs
            if _vs.available():
                return _vs.parse_text(text)
        except Exception:
            if budget is not None:
                budget.check_hard()
            pass

    if budget is not None:
        budget.ensure_can_start_phase("hand Verilog parser")
    try:
        return _parse_text_hand(text)
    except VerilogError as hand_error:
        if no_slang:
            raise
        if budget is not None:
            budget.check_hard()
            budget.ensure_can_start_phase("pyslang fallback parser")
        try:
            import verilog_reader_slang as _vs
            if _vs.available():
                return _vs.parse_text(text)
        except Exception:
            if budget is not None:
                budget.check_hard()
        raise hand_error


def _parse_text_hand(text: str) -> Design:
    text = _strip_comments(text)

    # Drop any helper `module dff (...) ... endmodule` definition; we model
    # dff structurally (Q5.4: dff appears as a primitive instance).
    text = re.sub(r"\bmodule\s+dff\b.*?\bendmodule\b", " ", text, flags=re.S)

    mod = re.search(r"\bmodule\b", text)
    if not mod:
        raise VerilogError("no module found")

    design = Design()

    # ---- module header: name + port list -----------------------------
    hdr = re.match(r"\s*module\s+(\w+)\s*\((.*?)\)\s*;",
                   text[mod.start():], re.S)
    if not hdr:
        # module with no port list, e.g. `module top;`
        hdr2 = re.match(r"\s*module\s+(\w+)\s*;", text[mod.start():])
        if not hdr2:
            raise VerilogError("cannot parse module header")
        design.module = hdr2.group(1)
        body_start = mod.start() + hdr2.end()
    else:
        design.module = hdr.group(1)
        design.port_order = [p.strip() for p in
                             _split_top_commas(hdr.group(2)) if p.strip()]
        body_start = mod.start() + hdr.end()

    end = text.find("endmodule", body_start)
    body = text[body_start: end if end >= 0 else len(text)]

    # ---- statements separated by ';' ---------------------------------
    for raw in body.split(";"):
        stmt = raw.strip()
        if not stmt:
            continue
        first = stmt.split(None, 1)[0]
        low = first.lower()
        if low in _DECL_KW:
            _parse_decl(design, low, stmt)
        elif low in ALL_TYPES:
            _parse_instance(design, low, stmt)
        # anything else (timescale, parameter, ...) is ignored on purpose

    design.rebuild_index()
    return design


def _parse_decl(design: Design, kw: str, stmt: str) -> None:
    body = stmt[len(kw):]
    msb, lsb, body = _parse_range(body)
    names = [n.strip() for n in body.split(",") if n.strip()]
    for nm in names:
        nm = re.sub(r"\s+", "", nm)
        if not nm:
            continue
        rng = (msb, lsb)
        if kw == "input":
            design.inputs[nm] = rng
        elif kw == "output":
            design.outputs[nm] = rng
        elif kw in ("wire", "reg", "tri", "supply0", "supply1"):
            # outputs are sometimes also re-declared as wire/reg; keep width
            if nm not in design.inputs and nm not in design.outputs:
                design.wires[nm] = rng
        elif kw == "inout":
            design.inputs[nm] = rng


def _parse_instance(design: Design, gtype: str, stmt: str) -> None:
    # TYPE  INSTNAME ( connections )
    m = re.match(r"\w+\s+(\\?\S+?)\s*\((.*)\)\s*$", stmt, re.S)
    if not m:
        raise VerilogError("cannot parse instance: " + stmt[:80])
    inst = m.group(1).strip()
    conns = m.group(2)

    g = Gate(gtype, inst)

    if gtype == "dff":
        # named pins .RN(..) .SN(..) .CK(..) .D(..) .Q(..)
        pins = dict(re.findall(r"\.(\w+)\s*\(\s*([^)]*?)\s*\)", conns))
        if not pins:
            raise VerilogError("dff without named pins: " + inst)
        g.out = _norm_net(pins.get("Q", ""))
        d = pins.get("D", "")
        g.fanin = [_norm_net(d)] if d else []
        g.ck = _norm_net(pins["CK"]) if "CK" in pins else None
        g.rn = _norm_net(pins["RN"]) if "RN" in pins else None
        g.sn = _norm_net(pins["SN"]) if "SN" in pins else None
    else:
        toks = [_norm_net(t) for t in _split_top_commas(conns)]
        # positional: (output, in1 [, in2])
        if not toks:
            raise VerilogError("empty connection list: " + inst)
        g.out = toks[0]
        g.fanin = toks[1:]

    design.gates[inst] = g
