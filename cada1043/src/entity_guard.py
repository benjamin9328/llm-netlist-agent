"""Pre-dispatch entity validation and argument repair.

This layer deliberately does not choose tools or execute candidates.  It only
checks entity-valued arguments for the already selected tool call and, when the
current request mentions exactly one valid replacement entity, repairs the bad
argument before dispatch.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

import analysis as an
import tools

IDENT = r"[A-Za-z_]\w*(?:\[\d+\])?"

EXISTING_GATE_ARGS = {
    "gates_driven_by": ("gate",),
    "immediate_successors": ("gate",),
    "gates_connected_to_output": ("gate",),
    "gate_info": ("gate",),
    "gate_on_max_depth_path": ("gate",),
    "rename_gate": ("old",),
}

NEW_IDENTIFIER_ARGS = {
    "rename_gate": ("new",),
    "rename_net": ("new",),
}


class RepairNeeded(Exception):
    def __init__(self, tool: str, args: Dict, invalid: List[Dict]):
        super().__init__("entity repair needed")
        self.tool = tool
        self.current_args = dict(args or {})
        self.invalid = invalid


def validate_or_repair(request: str, tool: str, args: Dict, ctx) -> Dict:
    if ctx.design is None:
        return args or {}
    design = ctx.design
    design.ensure_index()

    repaired = dict(args or {})
    invalid = []

    for key in tools._EXISTING_NET_ARGS.get(tool, ()):
        value = _arg_value(repaired, key)
        if not value or an.net_exists(design, value):
            continue
        candidate = _repair_net_arg(request, tool, key, design)
        if candidate is not None:
            repaired[key] = candidate
        else:
            invalid.append({"kind": "net", "arg": key, "value": value})

    for key in EXISTING_GATE_ARGS.get(tool, ()):
        value = _arg_value(repaired, key)
        if not value or value in design.gates:
            continue
        candidate = _repair_gate_arg(request, design)
        if candidate is not None:
            repaired[key] = candidate
        else:
            invalid.append({"kind": "gate", "arg": key, "value": value})

    _validate_new_identifiers(tool, repaired, ctx)

    if invalid:
        raise RepairNeeded(tool, repaired, invalid)
    return repaired


def validate_only(tool: str, args: Dict, ctx) -> Dict:
    if ctx.design is None:
        return args or {}
    design = ctx.design
    design.ensure_index()
    checked = dict(args or {})

    for key in tools._EXISTING_NET_ARGS.get(tool, ()):
        value = _arg_value(checked, key)
        if value and not an.net_exists(design, value):
            raise tools.ToolError("no such net '{}' in the current design".format(value))
    for key in EXISTING_GATE_ARGS.get(tool, ()):
        value = _arg_value(checked, key)
        if value and value not in design.gates:
            raise tools.ToolError("no such gate '{}' in the current design".format(value))
    _validate_new_identifiers(tool, checked, ctx)
    return checked


def describe_candidates(request: str, ctx) -> Dict[str, List[str]]:
    if ctx.design is None:
        return {"nets": [], "gates": []}
    design = ctx.design
    return {
        "nets": _valid_mentions(request, lambda tok: an.net_exists(design, tok)),
        "gates": _valid_mentions(request, lambda tok: tok in design.gates),
    }


def _arg_value(args: Dict, key: str) -> Optional[str]:
    value = args.get(key)
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return None


def _repair_net_arg(request: str, tool: str, key: str, design) -> Optional[str]:
    if tool == "depth_between":
        pair = _extract_ordered_pair(request, design)
        if pair:
            return pair[0] if key == "src" else pair[1] if key == "dst" else None

    local = _keyword_local_net(request, tool, key, design)
    if local is not None:
        return local

    mentions = _valid_mentions(request, lambda tok: an.net_exists(design, tok))
    return mentions[0] if len(mentions) == 1 else None


def _repair_gate_arg(request: str, design) -> Optional[str]:
    mentions = _valid_mentions(request, lambda tok: tok in design.gates)
    return mentions[0] if len(mentions) == 1 else None


def _valid_mentions(request: str, predicate) -> List[str]:
    out = []
    seen = set()
    for match in re.finditer(IDENT, request):
        tok = _clean(match.group(0))
        if tok and tok not in seen and predicate(tok):
            seen.add(tok)
            out.append(tok)
    return out


def _extract_ordered_pair(request: str, design) -> Optional[Tuple[str, str]]:
    patterns = (
        r"\bfrom\s+(?:primary\s+)?(?:input|output)?\s*({id})\s+to\s+"
        r"(?:primary\s+)?(?:input|output)?\s*({id})",
        r"\bbetween\s+(?:primary\s+)?(?:input|output)?\s*({id})\s+and\s+"
        r"(?:primary\s+)?(?:input|output)?\s*({id})",
    )
    for pat in patterns:
        match = re.search(pat.format(id=IDENT), request, re.I)
        if not match:
            continue
        left, right = _clean(match.group(1)), _clean(match.group(2))
        if an.net_exists(design, left) and an.net_exists(design, right):
            return left, right
    return None


def _keyword_local_net(request: str, tool: str, key: str, design) -> Optional[str]:
    patterns = []
    if tool in ("cone_depth", "fanin_cone_count", "transitive_fanin",
                "count_gates_by_type", "count_type_now", "list_gates_of_type"):
        patterns.append(r"\bcone\s+of\s+(?:primary\s+)?(?:output\s+)?({id})")
    if tool in ("fanout", "max_fanout", "transitive_fanout",
                "dedicated_buffers", "limit_fanout"):
        patterns.append(r"\bfan-?out\s+of\s+(?:primary\s+)?(?:input\s+)?({id})")
    if tool == "gates_connected_to_net":
        patterns.append(r"\bconnected\s+to\s+(?:net|wire|signal)?\s*({id})")
    if tool == "dffs_by_clock":
        patterns.append(r"\bclock\s+(?:net|signal)?\s*({id})")
    if tool == "rename_net" and key == "old":
        patterns.append(r"\b(?:wire|signal|net)\s+({id})\s+(?:to|as|into)\b")

    found = []
    for pat in patterns:
        for match in re.finditer(pat.format(id=IDENT), request, re.I):
            tok = _clean(match.group(1))
            if an.net_exists(design, tok) and tok not in found:
                found.append(tok)
    return found[0] if len(found) == 1 else None


def _validate_new_identifiers(tool: str, args: Dict, ctx) -> None:
    if ctx.design is None:
        return
    design = ctx.design
    for key in NEW_IDENTIFIER_ARGS.get(tool, ()):
        value = _arg_value(args, key)
        if not value:
            continue
        if not re.fullmatch(r"[A-Za-z_]\w*", value):
            raise tools.ToolError("'{}' is not a valid Verilog identifier".format(value))
        if value in design.gates or an.net_exists(design, value):
            raise tools.ToolError("'{}' already exists in the current design".format(value))


def _clean(tok: str) -> str:
    return tok.strip().strip(".,;:'\"()")
