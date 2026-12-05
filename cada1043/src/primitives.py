"""
primitives.py - L2 composable BASIS (analysis subset, v1).

A thin, deterministic layer over `netlist.Design` + `analysis.py`. Every function
is pure (no LLM, no I/O, no mutation): it returns a plain Python value (scalar,
list, or dict) that later primitives compose on. This is the substrate the planner
(L4) targets; the LLM only chooses the COMPOSITION, never touches the data.

See docs/ARCHITECTURE.md §3 for the full basis. v1 covers:
  * sources / selectors            (S1, S3)
  * metrics                        (derived from S2 adjacency)
  * relational combinators (glue)  (the composition algebra)

Transforms (T1/T2), functional proofs (F1-F3), state/history and control are
added in later slices; they reuse the existing guarded paths (transforms.py,
funceq.py, abc_io.py) rather than being reimplemented here.

Design intent: most of the 61 current tools become one-line compositions over
these primitives (see the unit tests). New question phrasings become new
compositions, not new tools.
"""
from __future__ import annotations

import operator
from collections import Counter
from typing import Any, Callable, Dict, List, Optional

import analysis as an
import funceq as fe
from netlist import Design, is_const

# --------------------------------------------------------------------------
# sources / selectors  (S1 NODES, S3 ROLE)
# --------------------------------------------------------------------------
def all_gates(d: Design) -> List[str]:
    """Every gate instance name (incl. DFFs)."""
    return sorted(d.gates.keys())


def all_dff(d: Design) -> List[str]:
    """Every DFF instance name."""
    return sorted(g.name for g in d.gates.values() if g.is_dff)


def all_pi(d: Design) -> List[str]:
    """Every primary-input net bit."""
    d.ensure_index()
    return sorted(d.pi_bits)


def all_po(d: Design) -> List[str]:
    """Every primary-output net bit."""
    d.ensure_index()
    return sorted(d.po_bits)


def all_nets(d: Design) -> List[str]:
    """Every signal net (PI/PO/internal/floating), excluding the 1'b0/1'b1
    constants.  This is the domain for net-level metrics."""
    d.ensure_index()
    nets = set(d.pi_bits) | set(d.po_bits)
    for g in d.gates.values():
        if g.out:
            nets.add(g.out)
        for n in g.all_input_nets():
            nets.add(n)
    return sorted(n for n in nets if not is_const(n))


def dff_pin_net(d: Design, gname: str, pin: str) -> Optional[str]:
    """The net on a DFF instance's pin ('ck'|'rn'|'sn'|'d'|'q'); None if absent.
    Used as a group_by key (e.g. group DFFs by clock or by reset)."""
    g = d.gates.get(gname)
    if g is None or not g.is_dff:
        return None
    if pin == "d":
        return g.fanin[0] if g.fanin else None
    if pin == "q":
        return g.out or None
    return getattr(g, pin, None)


# --------------------------------------------------------------------------
# metrics  (derived from S2 adjacency; wrap analysis.py, single source of truth)
# --------------------------------------------------------------------------
def fanout(d: Design, net: str) -> int:
    """Sink-pin load count of a net (A29: incl. DFF CK/RN/SN/D + PO)."""
    return an.fanout_count(d, net)


def depth(d: Design, net: str) -> int:
    """Max combinational logic depth of the fan-in cone of a net (A21.2/A33)."""
    return an.cone_depth(d, net)


def cone_gate_count(d: Design, net: str) -> int:
    """Number of gates in the combinational fan-in cone of a net."""
    return len(an.fanin_cone_gates(d, net))


_METRICS: Dict[str, Callable[[Design, str], int]] = {
    "fanout": fanout,
    "depth": depth,
    "cone_gates": cone_gate_count,
}


def metric_map(d: Design, kind: str, domain: List[str]) -> Dict[str, int]:
    """Map each object in `domain` to a metric value -> {obj: value}.
    `kind` in {'fanout','depth','cone_gates'}.  This single primitive, composed
    with the relational combinators below, replaces a whole family of narrow
    'max_fanout / highest_fanout / list_high_fanout / ...' tools."""
    if kind not in _METRICS:
        raise ValueError("unknown metric kind: {}".format(kind))
    f = _METRICS[kind]
    return {x: f(d, x) for x in domain}


def net_count(d: Design) -> int:
    """Number of signal nets (excludes constants)."""
    return len(all_nets(d))


# --------------------------------------------------------------------------
# graph traversal  (S2 adjacency): cones, reachability, paths
# wrap analysis.py so the traversal definitions have a single source of truth.
# --------------------------------------------------------------------------
def fanin_cone(d: Design, net: str) -> List[str]:
    """Gate instances in the combinational fan-in cone of `net` (stops at PI/
    const/DFF.Q)."""
    return sorted(an.fanin_cone_gates(d, net), key=str)


def fanout_cone(d: Design, net: str) -> List[str]:
    """Gate instances reachable forward from `net`; DFFs are terminal."""
    return sorted(an.fanout_cone_gates(d, net), key=str)


def reachable(d: Design, net: str) -> List[str]:
    """Gate instances forward-reachable from `net`; DFFs are terminal."""
    return sorted(an.reachable_gates(d, net), key=str)


def shared_fanin(d: Design, net_a: str, net_b: str) -> List[str]:
    """Gates shared between the fan-in cones of two nets."""
    return sorted(an.shared_fanin(d, net_a, net_b), key=str)


def is_cut(d: Design, net: str) -> bool:
    """Is `net` a cut separating every PI from every PO?"""
    return an.is_cut(d, net)


def articulation_points(d: Design, src: str, dst: str) -> List[str]:
    """Nodes every src->dst path must pass through."""
    return an.articulation_points(d, src, dst)


def path_exists(d: Design, src: str, dst: str,
                avoid: Optional[List[str]] = None) -> bool:
    """Does a combinational path src->dst exist (optionally avoiding nodes)?"""
    av = set(avoid) if avoid else None
    return an.path_exists(d, src, dst, avoid_nets=av, avoid_gates=av)


def every_path_through(d: Design, src: str, dst: str, node: str) -> Optional[bool]:
    """Does every src->dst path pass through `node`? (None if no path)."""
    return an.every_path_passes_through(d, src, dst, node)


def longest_path(d: Design, src: str, dst: str) -> int:
    """Longest combinational gate-depth on any src->dst path (-1 if none)."""
    return an.longest_path_depth(d, src, dst)


def path_count(d: Design, src: str, dst: str) -> int:
    """Exact number of combinational paths src->dst (capped at PATH_COUNT_CAP)."""
    return an.enumerate_paths(d, src, dst, limit=0)[0]


def enumerate_paths(d: Design, src: str, dst: str,
                    limit: Optional[int] = None):
    """(count, paths-as-net-lists).  Large sets should be spilled to file by the
    renderer (A16/A21.3); count is exact even when `limit` truncates the list."""
    return an.enumerate_paths(d, src, dst, limit=limit)


# --------------------------------------------------------------------------
# functional  (F1/F2/F3): wrap funceq -- evaluate, prove, express.
# Includes the two-design by-name miter + counterexample witness (the
# adversarial-found F2 extension, ARCHITECTURE.md §3.4).
# --------------------------------------------------------------------------
def equivalent(d: Design, net_a: str, net_b: str) -> Dict[str, Any]:
    """Are two nets functionally equal for all inputs?
    -> {equal, proven, counterexample}."""
    v = fe.equivalent(d, net_a, net_b)
    return {"equal": v.equal, "proven": v.proven,
            "counterexample": v.counterexample}


def constant(d: Design, net: str) -> Optional[int]:
    """0/1 if `net` is functionally constant, else None (A21.1)."""
    return fe.always_constant(d, net)


def depends(d: Design, out_net: str, in_net: str,
            functional: bool = False) -> bool:
    """Does `out_net` depend on `in_net` (structural; functional if asked)?"""
    return fe.depends_on(d, out_net, in_net, functional=functional)


def boolean_expr(d: Design, net: str):
    """(expression_text, is_let_form) for `net` in primary-input terms."""
    return fe.boolean_expression(d, net)


def equivalent_designs(a: Design, b: Design) -> Dict[str, Any]:
    """Two-design by-name miter (current vs snapshot/original) ->
    {status: equal|differ|unknown, proven, detail}."""
    v = fe.design_equivalent(a, b)
    return {"status": v.status, "proven": v.proven, "detail": v.detail}


# --------------------------------------------------------------------------
# relational combinators (the composition glue / "linear-combination" layer)
# operate on plain dicts (obj->value) and lists; deterministic ordering.
# --------------------------------------------------------------------------
_OPS = {
    ">": operator.gt, ">=": operator.ge,
    "<": operator.lt, "<=": operator.le,
    "==": operator.eq, "!=": operator.ne,
}


def select(mapping: Dict[Any, Any], op: str, k: Any) -> Dict[Any, Any]:
    """Keep entries whose value `op` k holds (op in >,>=,<,<=,==,!=)."""
    if op not in _OPS:
        raise ValueError("unknown op: {}".format(op))
    cmp = _OPS[op]
    return {x: v for x, v in mapping.items() if cmp(v, k)}


def sort_desc(mapping: Dict[Any, Any]) -> List[Any]:
    """Keys sorted by value descending, ties broken by key for determinism."""
    return [x for x, _ in sorted(mapping.items(),
                                 key=lambda kv: (-_num(kv[1]), str(kv[0])))]


def top_k(mapping: Dict[Any, Any], k: int) -> List[Any]:
    """The k keys with the largest values (deterministic tie-break)."""
    return sort_desc(mapping)[:max(0, k)]


def argmax(mapping: Dict[Any, Any]) -> Optional[Any]:
    """The single key with the largest value (deterministic tie-break), or None."""
    ordered = sort_desc(mapping)
    return ordered[0] if ordered else None


def group_by(items: List[Any], keyfn: Callable[[Any], Any]) -> Dict[Any, List[Any]]:
    """Partition `items` into {key: [members]} (members sorted, keys via dict)."""
    out: Dict[Any, List[Any]] = {}
    for it in items:
        out.setdefault(keyfn(it), []).append(it)
    for k in out:
        out[k] = sorted(out[k], key=str)
    return out


def count(x: Any) -> int:
    """Cardinality of a list/dict/set."""
    return len(x)


def keys(mapping: Dict[Any, Any]) -> List[Any]:
    """Keys of a mapping, sorted deterministically."""
    return sorted(mapping.keys(), key=str)


def _num(v: Any) -> float:
    """Sort helper: numeric value or 0."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


# --------------------------------------------------------------------------
# state / history  (ARCHITECTURE.md §3.8) -- object-level diff of two designs.
# Pure: the SESSION state (snapshots, the pre-edit design) lives in the
# orchestration layer; this primitive just diffs two Design objects.  It is the
# objective basis for "how many gates were added/removed/eliminated/merged by the
# operation just performed", replacing per-tool manual counting (last_value).
# --------------------------------------------------------------------------
def delta(a: Design, b: Design) -> Dict[str, Any]:
    """Object-level change-set from design `a` (before) to `b` (after).
    Gates are keyed by instance name; a rename therefore shows as one removed +
    one added (exact rename pairing needs edit provenance, not a structural diff).
    """
    ga = {n: g.type for n, g in a.gates.items()}
    gb = {n: g.type for n, g in b.gates.items()}
    sa, sb = set(ga), set(gb)
    added = sorted(sb - sa, key=str)
    removed = sorted(sa - sb, key=str)
    retyped = sorted((n for n in sa & sb if ga[n] != gb[n]), key=str)
    na, nb = set(all_nets(a)), set(all_nets(b))
    return {
        "added_gates": added,
        "removed_gates": removed,
        "retyped_gates": retyped,
        "added_by_type": dict(Counter(gb[n] for n in added)),
        "removed_by_type": dict(Counter(ga[n] for n in removed)),
        "retyped_by_new_type": dict(Counter(gb[n] for n in retyped)),
        "nets_added": sorted(nb - na, key=str),
        "nets_removed": sorted(na - nb, key=str),
        "n_added": len(added),
        "n_removed": len(removed),
    }
