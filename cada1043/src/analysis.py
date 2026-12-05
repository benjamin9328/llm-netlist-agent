"""
analysis.py  -  Deterministic structural analysis of a Design.

Everything here is *exact* graph reasoning over the combinational netlist.
Sequential elements (DFF) are boundaries: DFF.Q is a source, DFF.D a sink
(Q21.2 / Q30 -> combinational depth only).  Depth is measured in gate
levels; sources have depth 0; an empty net adds no depth (Q33).

The functions return plain Python data (ints / lists / dicts); turning that
into natural-language answers is the agent/tools layer's job.
"""

from __future__ import annotations

import sys
from typing import Dict, List, Optional, Set, Tuple

from netlist import Design, Gate, is_const, CONST0, CONST1

sys.setrecursionlimit(1_000_000)

# Path enumeration is exponential; cap counting/materialisation here so a
# pathological design cannot exhaust time/memory.  Callers report the count as
# a lower bound ("at least N") once this cap is hit, rather than a wrong exact
# number -- A21.3 wants every path literally, but never a silent truncation.
PATH_COUNT_CAP = 10_000_000


# --------------------------------------------------------------------------
# net / gate lookup helpers
# --------------------------------------------------------------------------
def comb_driver_gate(d: Design, net: str) -> Optional[Gate]:
    """Combinational driver of `net`, or None if it is a source
    (PI / const / DFF.Q / floating)."""
    drv = d.driver.get(net)
    if drv is None:
        return None
    g = d.gates[drv]
    return None if g.is_dff else g


def resolve_gate(d: Design, ident: str) -> Optional[Gate]:
    """Resolve an identifier that may be an instance name or an output net."""
    if ident in d.gates:
        return d.gates[ident]
    drv = d.driver.get(ident)
    if drv is not None:
        return d.gates[drv]
    return None


def net_exists(d: Design, net: str) -> bool:
    """Return whether *net* is a real connected or declared design net."""
    if not net:
        return False
    if is_const(net):
        return True
    d.ensure_index()
    if net in d.driver or net in d.loads or net in d.pi_bits or net in d.po_bits:
        return True
    for declarations in (d.inputs, d.outputs, d.wires):
        if net in declarations:
            return True
        base = Design.base_name(net)
        if base in declarations and net in Design.expand(base, declarations[base]):
            return True
    return False


def all_nets(d: Design) -> List[str]:
    """All real bit nets, including declared floating wires, deterministically."""
    d.ensure_index()
    nets = set(d.pi_bits) | set(d.po_bits) | set(d.driver) | set(d.loads)
    for declarations in (d.inputs, d.outputs, d.wires):
        for name, rng in declarations.items():
            nets.update(Design.expand(name, rng))
    return sorted(n for n in nets if not is_const(n))


# --------------------------------------------------------------------------
# fan-in cone
# --------------------------------------------------------------------------
def fanin_cone_gates(d: Design, net: str) -> Set[str]:
    """Set of *gate instance names* in the combinational fan-in cone of net
    (stops at PIs / consts / DFF.Q)."""
    d.ensure_index()
    seen: Set[str] = set()
    stack = [net]
    visited_nets: Set[str] = set()
    while stack:
        n = stack.pop()
        if n in visited_nets:
            continue
        visited_nets.add(n)
        g = comb_driver_gate(d, n)
        if g is None:
            continue
        if g.name not in seen:
            seen.add(g.name)
            for f in g.fanin:
                if f not in visited_nets:
                    stack.append(f)
    return seen


def fanin_cone_nets(d: Design, net: str) -> Set[str]:
    d.ensure_index()
    visited: Set[str] = set()
    stack = [net]
    while stack:
        n = stack.pop()
        if n in visited:
            continue
        visited.add(n)
        g = comb_driver_gate(d, n)
        if g is not None:
            for f in g.fanin:
                stack.append(f)
    return visited


# --------------------------------------------------------------------------
# fan-out cone (transitive successors)
# --------------------------------------------------------------------------
def fanout_cone_gates(d: Design, net: str,
                      include_dff_terminals: bool = True) -> Set[str]:
    """All gate instances reachable forward from `net`.

    When include_dff_terminals is true, DFF instances reached through D/CK/RN/SN
    pins are included as terminal gates, but traversal does not cross through
    DFF.Q into the next cycle.  Logic-cone callers can set it false to keep the
    cone purely combinational.
    """
    d.ensure_index()
    seen: Set[str] = set()
    stack = [net]
    visited_nets: Set[str] = set()
    while stack:
        n = stack.pop()
        if n in visited_nets:
            continue
        visited_nets.add(n)
        for gname in d.loads.get(n, ()):
            g = d.gates[gname]
            if gname in seen:
                continue
            if g.is_dff:
                if include_dff_terminals:
                    seen.add(gname)
                # DFF is a reachable gate endpoint; do not cross Q.
                continue
            seen.add(gname)
            # NB: do NOT pre-mark g.out visited here - the top-of-loop visited
            # check dedups, and pre-marking would skip g.out when popped,
            # truncating the transitive cone to immediate successors.
            stack.append(g.out)
    return seen


def reachable_gates(d: Design, net: str) -> Set[str]:
    """'all gates reachable from X' -> transitive fanout gate set."""
    return fanout_cone_gates(d, net)


def is_comb_source(d: Design, net: str) -> bool:
    """A combinational SOURCE: a primary input or a DFF.Q output (treated as a
    pseudo-PI under the combinational convention, Q30/A21.2)."""
    d.ensure_index()
    drv = d.driver.get(net)
    return (net in d.pi_bits) or (drv is not None and d.gates[drv].is_dff)


def directed_cone_gates(d: Design, net: str) -> Set[str]:
    """Resolve an unqualified 'logic cone of X'.

    Source-like nets (PI / DFF.Q) use the downstream combinational fan-out cone.
    Sink-like nets (combinational PO / DFF.D / internal driven net) use the
    upstream combinational fan-in cone.  DFF terminals are not part of a logic
    cone; explicit fan-out/reachability prompts use fanout_cone_gates() with its
    default DFF-terminal policy.
    """
    d.ensure_index()
    return (fanout_cone_gates(d, net, include_dff_terminals=False)
            if is_comb_source(d, net) else fanin_cone_gates(d, net))


def directed_cone_depth(d: Design, net: str) -> int:
    """Max combinational logic depth of the unqualified logic cone of `net`."""
    d.ensure_index()
    if not is_comb_source(d, net):
        return cone_depth(d, net)
    cone = fanout_cone_gates(d, net, include_dff_terminals=False)
    if not cone:
        return 0
    memo: Dict[str, int] = {}

    def fwd(gname: str) -> int:
        if gname in memo:
            return memo[gname]
        memo[gname] = 1
        best = 1
        for f in d.gates[gname].fanin:
            fdrv = d.driver.get(f)
            if fdrv is not None and fdrv in cone and not d.gates[fdrv].is_dff:
                best = max(best, fwd(fdrv) + 1)
        memo[gname] = best
        return best

    return max(fwd(g) for g in cone)


# --------------------------------------------------------------------------
# immediate fan-out / successors
# --------------------------------------------------------------------------
def direct_loads(d: Design, net: str) -> List[str]:
    """Instance names that read `net` directly (any pin)."""
    d.ensure_index()
    return list(d.loads.get(net, []))


def fanout_count(d: Design, net: str) -> int:
    """Number of sink pins driven by `net` (Q29: every sink pin counts,
    including DFF CK/RN/SN and repeated pins)."""
    d.ensure_index()
    # `loads[net]` holds exactly one entry per sink pin-connection (the index
    # appends once per occurrence in all_input_nets, incl. DFF D/CK/RN/SN and
    # repeated pins), so the pin count is simply its length. Counting via a
    # per-gate rescan would square repeated-pin gates (net tied to both inputs).
    n = len(d.loads.get(net, ()))
    # a net that is also a primary output counts as a load (output connection)
    if net in d.po_bits:
        n += 1
    return n


def immediate_successors(d: Design, gate_ident: str) -> List[str]:
    """Gate instances directly driven by the output of a given gate."""
    g = resolve_gate(d, gate_ident)
    if g is None:
        return []
    return direct_loads(d, g.out)


# --------------------------------------------------------------------------
# depth (longest combinational path, measured in gate levels)
# --------------------------------------------------------------------------
def net_depth_map(d: Design) -> Dict[str, int]:
    """depth(net) = longest gate-count path from any source to net."""
    d.ensure_index()
    memo: Dict[str, int] = {}

    def depth(net: str) -> int:
        if net in memo:
            return memo[net]
        g = comb_driver_gate(d, net)
        if g is None:
            memo[net] = 0
            return 0
        memo[net] = 0           # cycle guard (should not happen in comb DAG)
        best = 0
        for f in g.fanin:
            df = depth(f)
            if df > best:
                best = df
        memo[net] = best + 1
        return memo[net]

    # iterative to avoid deep recursion on huge designs
    for net in list(d.driver.keys()):
        if net not in memo:
            _iter_depth(d, net, memo)
    return memo


def _iter_depth(d: Design, start: str, memo: Dict[str, int]) -> None:
    stack = [(start, False)]
    while stack:
        net, processed = stack.pop()
        if net in memo:
            continue
        g = comb_driver_gate(d, net)
        if g is None:
            memo[net] = 0
            continue
        if processed:
            best = 0
            for f in g.fanin:
                best = max(best, memo.get(f, 0))
            memo[net] = best + 1
        else:
            stack.append((net, True))
            for f in g.fanin:
                if f not in memo and comb_driver_gate(d, f) is not None:
                    stack.append((f, False))
                elif f not in memo:
                    memo[f] = 0


def cone_depth(d: Design, net: str) -> int:
    """Maximum logic depth of the fan-in cone of `net`."""
    memo: Dict[str, int] = {}
    _iter_depth(d, net, memo)
    return memo.get(net, 0)


def longest_path_depth(d: Design, src: str, dst: str) -> int:
    """Longest gate-count path that starts at `src` and ends at `dst`.
    Returns -1 if no path src->dst exists."""
    d.ensure_index()
    # forward longest-distance DP from src over the comb DAG
    dist: Dict[str, int] = {src: 0}
    order = _topo_from(d, src)
    for net in order:
        if net not in dist:
            continue
        base = dist[net]
        for gname in d.loads.get(net, ()):
            g = d.gates[gname]
            if g.is_dff:
                continue
            cand = base + 1
            if cand > dist.get(g.out, -1):
                dist[g.out] = cand
    return dist.get(dst, -1)


def _topo_from(d: Design, src: str) -> List[str]:
    """Topological order of nets reachable forward from src (comb only)."""
    order: List[str] = []
    state: Dict[str, int] = {}  # 0=visiting,1=done

    stack = [(src, False)]
    while stack:
        net, processed = stack.pop()
        if processed:
            order.append(net)
            state[net] = 1
            continue
        if state.get(net) == 1:
            continue
        if state.get(net) == 0:
            continue
        state[net] = 0
        stack.append((net, True))
        for gname in d.loads.get(net, ()):
            g = d.gates[gname]
            if g.is_dff:
                continue
            if state.get(g.out) is None:
                stack.append((g.out, False))
    order.reverse()
    return order


def max_depth_overall(d: Design) -> Tuple[int, str]:
    """Max combinational depth over all primary outputs.  Returns (depth, po)."""
    memo: Dict[str, int] = {}
    best, where = 0, ""
    for po in sorted(d.po_bits):
        _iter_depth(d, po, memo)
        dp = memo.get(po, 0)
        if dp > best:
            best, where = dp, po
    return best, where


def max_comb_depth_full(d: Design) -> int:
    """Max combinational logic depth over ALL endpoints -- every PO bit AND
    every DFF D-pin (combinational paths terminate at a PO or a register input).
    This is the cost the optimizer must minimise: on a fully-registered design
    max_depth_overall (PO side only) is ~0, but the real critical path runs to
    the DFF.D pins, so optimising on the PO side alone is blind."""
    memo: Dict[str, int] = {}
    best = 0
    for po in sorted(d.po_bits):
        _iter_depth(d, po, memo)
        best = max(best, memo.get(po, 0))
    for g in d.gates.values():
        if g.is_dff and g.fanin:
            _iter_depth(d, g.fanin[0], memo)
            best = max(best, memo.get(g.fanin[0], 0))
    return best


def max_comb_depth_full_where(d: Design) -> Tuple[int, str]:
    """Like max_comb_depth_full but also reports the deepest endpoint: an
    'output <po>' or a 'flip-flop <name>.D' (register input).  Used for the
    unqualified 'maximum combinational logic depth in the design' query, whose
    longest combinational path may terminate at a DFF.D, not only a PO."""
    memo: Dict[str, int] = {}
    best, where = 0, ""
    for po in sorted(d.po_bits):
        _iter_depth(d, po, memo)
        dp = memo.get(po, 0)
        if dp > best:
            best, where = dp, "output " + po
    for g in sorted((g for g in d.gates.values() if g.is_dff and g.fanin),
                    key=lambda g: g.name):
        dnet = g.fanin[0]
        _iter_depth(d, dnet, memo)
        dp = memo.get(dnet, 0)
        if dp > best:
            best, where = dp, "flip-flop {}.D".format(g.name)
    return best, where


def max_pi_to_dff_d_depth(d: Design) -> Tuple[int, str]:
    """Max depth from any PI to any DFF D-pin."""
    memo: Dict[str, int] = {}
    best, where = 0, ""
    for g in d.gates.values():
        if g.is_dff and g.fanin:
            dnet = g.fanin[0]
            _iter_depth(d, dnet, memo)
            dp = memo.get(dnet, 0)
            if dp > best:
                best, where = dp, g.name
    return best, where


def outputs_with_depth_gt(d: Design, k: int) -> List[Tuple[str, int]]:
    memo: Dict[str, int] = {}
    out = []
    for po in sorted(d.po_bits):
        _iter_depth(d, po, memo)
        dp = memo.get(po, 0)
        if dp > k:
            out.append((po, dp))
    return out


def outputs_with_cone_size_gt(d: Design, k: int) -> List[Tuple[str, int]]:
    """Primary-output bits whose combinational fan-in has more than *k* gates."""
    out = []
    for po in sorted(d.po_bits):
        size = len(fanin_cone_gates(d, po))
        if size > k:
            out.append((po, size))
    return out


def deepest_output(d: Design) -> Tuple[str, int]:
    memo: Dict[str, int] = {}
    best, where = -1, ""
    for po in sorted(d.po_bits):
        _iter_depth(d, po, memo)
        dp = memo.get(po, 0)
        if dp > best:
            best, where = dp, po
    return where, best


def largest_fanin_output(d: Design) -> Tuple[str, int]:
    best, where = -1, ""
    for po in sorted(d.po_bits):
        sz = len(fanin_cone_gates(d, po))
        if sz > best:
            best, where = sz, po
    return where, best


# --------------------------------------------------------------------------
# reachability / path queries
# --------------------------------------------------------------------------
def path_exists(d: Design, src: str, dst: str,
                avoid_nets: Optional[Set[str]] = None,
                avoid_gates: Optional[Set[str]] = None) -> bool:
    """Is there a combinational path src -> dst avoiding the given nets/gates?"""
    d.ensure_index()
    avoid_nets = avoid_nets or set()
    avoid_gates = avoid_gates or set()
    if src in avoid_nets or dst in avoid_nets:
        return False
    seen = {src}
    stack = [src]
    while stack:
        n = stack.pop()
        if n == dst:
            return True
        for gname in d.loads.get(n, ()):
            g = d.gates[gname]
            if g.is_dff or g.name in avoid_gates:
                continue
            nxt = g.out
            if nxt in avoid_nets or nxt in seen:
                continue
            if nxt == dst:
                return True
            seen.add(nxt)
            stack.append(nxt)
    return src == dst and src not in avoid_nets


def every_path_passes_through(d: Design, src: str, dst: str,
                              node: str) -> Optional[bool]:
    """Does every path src->dst pass through `node` (a net or gate)?
    Returns None if there is no path src->dst at all."""
    if not path_exists(d, src, dst):
        return None
    avoid_nets, avoid_gates = _as_avoid(d, node)
    return not path_exists(d, src, dst, avoid_nets, avoid_gates)


def _as_avoid(d: Design, node: str) -> Tuple[Set[str], Set[str]]:
    """Interpret `node` as either a net or a gate instance to avoid."""
    if node in d.gates:
        return set(), {node}
    return {node}, set()


def is_cut(d: Design, wire: str) -> bool:
    """Is `wire` a cut between *some* PI and *some* PO, i.e. is there a
    PI/source p and PO q such that every path p->q passes through `wire`?"""
    d.ensure_index()
    # "cut between any PRIMARY INPUT and any primary output" (literal): restrict
    # upstream sources to PI bits (a DFF.Q / floating source is not a PI).
    upstream_sources = _sources_reaching(d, wire) & d.pi_bits
    downstream_pos = fanout_to_pos(d, wire)
    if not downstream_pos:
        return False
    for p in upstream_sources:
        for q in downstream_pos:
            if path_exists(d, p, q) and not path_exists(d, p, q, {wire}, set()):
                return True
    return False


def _sources_reaching(d: Design, net: str) -> Set[str]:
    """PIs / DFF.Q / floating sources in the fan-in cone of `net`."""
    nets = fanin_cone_nets(d, net) | {net}
    srcs = set()
    for n in nets:
        if d.is_source(n) and not is_const(n):
            srcs.add(n)
    return srcs


def fanout_to_pos(d: Design, net: str) -> Set[str]:
    pos = set()
    reach_nets = {net}
    stack = [net]
    while stack:
        n = stack.pop()
        if n in d.po_bits:
            pos.add(n)
        for gname in d.loads.get(n, ()):
            g = d.gates[gname]
            if g.is_dff:
                continue
            if g.out not in reach_nets:
                reach_nets.add(g.out)
                stack.append(g.out)
    return pos


def articulation_points(d: Design, src: str, dst: str) -> List[str]:
    """Nets whose removal disconnects src from dst (i.e. lie on every
    src->dst path).  Brute-force but only over the relevant sub-cone."""
    if not path_exists(d, src, dst):
        return []
    cone = (fanin_cone_nets(d, dst) | {dst}) & (
        _forward_nets(d, src) | {src})
    arts = []
    for n in sorted(cone):
        if n in (src, dst):
            continue
        if not path_exists(d, src, dst, {n}, set()):
            arts.append(n)
    return arts


def articulation_gates(d: Design, src: str, dst: str) -> List[str]:
    """Gate instances whose removal disconnects src from dst.

    Q&A A87 asks for articulation points as gates, not nets: "A gate only, not
    a net."  Every primitive here drives exactly one net, so removing a gate is
    the same cut as removing its output, and the gate list is just the driving
    instance of each articulation net.  A net with no combinational driver -- a
    primary input, or a flip-flop Q -- is not a gate and drops out.  The net
    form stays available in `articulation_points`, which optimize/report paths
    still use.
    """
    out = []
    for net in articulation_points(d, src, dst):
        g = comb_driver_gate(d, net)
        if g is not None and g.name not in out:
            out.append(g.name)
    return out


def _forward_nets(d: Design, src: str) -> Set[str]:
    out = set()
    stack = [src]
    while stack:
        n = stack.pop()
        for gname in d.loads.get(n, ()):
            g = d.gates[gname]
            if g.is_dff:
                continue
            if g.out not in out:
                out.add(g.out)
                stack.append(g.out)
    return out


# --------------------------------------------------------------------------
# path enumeration
# --------------------------------------------------------------------------
def enumerate_paths(d: Design, src: str, dst: str,
                    limit: Optional[int] = None) -> Tuple[int, List[List[str]]]:
    """Enumerate combinational paths src->dst as lists of net names.
    Returns (total_count, sample_or_full).  If `limit` is given, only the
    first `limit` paths are materialised (count is still exact unless it
    would be astronomically large; we cap counting at 10 million)."""
    d.ensure_index()
    paths: List[List[str]] = []
    count = [0]
    COUNT_CAP = PATH_COUNT_CAP
    cur: List[str] = []

    # restrict to the relevant sub-DAG for efficiency
    relevant = (fanin_cone_nets(d, dst) | {dst}) & (_forward_nets(d, src) | {src})

    def dfs(n: str) -> None:
        if count[0] > COUNT_CAP:
            return
        cur.append(n)
        if n == dst:
            count[0] += 1
            if limit is None or len(paths) < limit:
                paths.append(list(cur))
            cur.pop()
            return
        for gname in d.loads.get(n, ()):
            g = d.gates[gname]
            if g.is_dff:
                continue
            nxt = g.out
            if nxt in relevant:
                dfs(nxt)
        cur.pop()

    if src in relevant or src == dst:
        dfs(src)
    return count[0], paths


def zero_length_paths(d: Design) -> List[str]:
    """PO bits that are directly a PI / source (no gate in between)."""
    d.ensure_index()
    out = []
    for po in sorted(d.po_bits):
        if po in d.pi_bits or is_const(po) or d.driver.get(po) is None:
            if po in d.pi_bits:
                out.append(po)
    return out


# --------------------------------------------------------------------------
# DFF / clock / register queries
# --------------------------------------------------------------------------
def dffs_by_clock(d: Design, clk: str) -> List[str]:
    return sorted(g.name for g in d.gates.values()
                  if g.is_dff and g.ck == clk)


def dff_clock_groups(d: Design) -> List[Tuple[str, List[str]]]:
    """Return the deterministic partition of flip-flops by clock net."""
    groups: Dict[str, List[str]] = {}
    for gate in d.gates.values():
        if gate.is_dff:
            groups.setdefault(gate.ck or "<unconnected>", []).append(gate.name)
    return [(clock, sorted(names)) for clock, names in sorted(groups.items())]


def register_to_register_paths(d: Design,
                               limit: int = 1000) -> List[Tuple[str, str]]:
    """Pairs (src_dff, dst_dff) connected by a purely combinational path
    from src.Q to dst.D."""
    d.ensure_index()
    dff_q = {g.out: g.name for g in d.gates.values() if g.is_dff}
    pairs = []
    for g in d.gates.values():
        if not g.is_dff or not g.fanin:
            continue
        dnet = g.fanin[0]
        srcs = _sources_reaching(d, dnet)
        for s in srcs:
            if s in dff_q:
                pairs.append((dff_q[s], g.name))
                if len(pairs) >= limit:
                    return pairs
    return pairs


def _r2r_path_counts(d: Design) -> Tuple[Dict[str, int], Dict[str, str]]:
    """(paths ending at each net, DFF.Q net -> flip-flop name).

    ``counts[n]`` is the number of distinct combinational paths that start at
    some DFF.Q and end at net ``n``.  Fan-in pins are counted separately -- the
    static-timing convention -- so a gate reading the same net on both of its
    pins sits on two distinct paths.  A net with ``counts[n] == 0`` has no
    flip-flop upstream of it at all, which also makes this an exact prune for
    the enumerator below.
    """
    d.ensure_index()
    dff_q = {g.out: g.name for g in d.gates.values() if g.is_dff}
    counts: Dict[str, int] = {}
    for gate in d.gates.values():
        if not gate.is_dff or not gate.fanin:
            continue
        root = gate.fanin[0]
        if root in dff_q or root in counts:
            continue
        stack: List[Tuple[str, bool]] = [(root, False)]
        while stack:
            net, finished = stack.pop()
            if finished:
                drv = comb_driver_gate(d, net)
                counts[net] = 0 if drv is None else sum(
                    1 if f in dff_q else counts.get(f, 0) for f in drv.fanin)
                continue
            if net in counts or net in dff_q:
                continue
            counts[net] = 0        # cycle guard, replaced on the way back up
            stack.append((net, True))
            drv = comb_driver_gate(d, net)
            if drv is not None:
                for f in drv.fanin:
                    if f not in counts and f not in dff_q:
                        stack.append((f, False))
    return counts, dff_q


def _r2r_total(d: Design, counts: Dict[str, int],
               dff_q: Dict[str, str]) -> int:
    total = 0
    for gate in d.gates.values():
        if gate.is_dff and gate.fanin:
            net = gate.fanin[0]
            total += 1 if net in dff_q else counts.get(net, 0)
    return total


def register_to_register_path_count(d: Design) -> int:
    """Number of distinct DFF.Q -> DFF.D combinational paths, self-loops
    included.

    Q&A A73/A75/A79 settle this: the answer is the number of *paths*, not the
    number of (source, sink) flip-flop pairs that `register_to_register_paths`
    returns.  For released case test58 this is 107 where the pair reading gives
    36, and A73 names 107 as correct.
    """
    counts, dff_q = _r2r_path_counts(d)
    return _r2r_total(d, counts, dff_q)


def register_to_register_path_list(
        d: Design, limit: int = 200000) -> Tuple[List[str], int]:
    """(rendered paths, exact total number of paths).

    The enumeration is complete whenever ``len(paths) == total``.  The total
    always comes from the counting pass, so a design with more paths than
    ``limit`` still reports an exact count alongside representative paths
    rather than a silently truncated list (A75 asks for complete enumeration;
    the counting pass is what keeps the answer honest when that is infeasible).
    """
    counts, dff_q = _r2r_path_counts(d)
    total = _r2r_total(d, counts, dff_q)

    paths: List[str] = []
    sinks = sorted((g for g in d.gates.values() if g.is_dff and g.fanin),
                   key=lambda g: g.name)
    for gate in sinks:
        if len(paths) >= limit:
            break
        dnet = gate.fanin[0]
        sink = "{}.D".format(gate.name)
        if dnet in dff_q:
            # Q feeding D with no combinational logic in between.
            paths.append(" -> ".join(
                ["{}.Q".format(dff_q[dnet]), dnet, sink]))
            continue
        if counts.get(dnet, 0) <= 0:
            continue

        def render(frames: List[List], qnet: str) -> str:
            parts = ["{}.Q".format(dff_q[qnet]), qnet]
            for net, gname, _fins, _idx in reversed(frames):
                parts.append(gname)
                parts.append(net)
            parts.append(sink)
            return " -> ".join(parts)

        def frame(net: str) -> List:
            drv = comb_driver_gate(d, net)
            return [net, None if drv is None else drv.name,
                    [] if drv is None else list(drv.fanin), 0]

        frames: List[List] = [frame(dnet)]
        while frames and len(paths) < limit:
            net, gname, fins, idx = frames[-1]
            if gname is None or idx >= len(fins):
                frames.pop()
                continue
            frames[-1][3] += 1
            nxt = fins[idx]
            if nxt in dff_q:
                paths.append(render(frames, nxt))
            elif counts.get(nxt, 0) > 0:
                frames.append(frame(nxt))
    return paths, total


def max_reg_to_reg_depth(d: Design) -> int:
    """Max combinational depth on any DFF.Q -> DFF.D path (= max depth of
    every DFF.D cone, since DFF.Q are sources)."""
    memo: Dict[str, int] = {}
    best = 0
    for g in d.gates.values():
        if g.is_dff and g.fanin:
            _iter_depth(d, g.fanin[0], memo)
            best = max(best, memo.get(g.fanin[0], 0))
    return best


# --------------------------------------------------------------------------
# port / pin reporting
# --------------------------------------------------------------------------
def list_ports(decls: Dict[str, Tuple]) -> List[Tuple[str, int]]:
    """[(name, width)] for a declaration dict."""
    out = []
    for nm, (msb, lsb) in decls.items():
        width = 1 if msb is None else abs(msb - lsb) + 1
        out.append((nm, width))
    return sorted(out)


def highest_fanout_pi(d: Design) -> Tuple[str, int]:
    best, where = -1, ""
    for pi in sorted(d.pi_bits):
        f = fanout_count(d, pi)
        if f > best:
            best, where = f, pi
    return where, best


def highest_fanout_pis(d: Design) -> Tuple[List[str], int]:
    """All primary-input bits tied for maximum fanout, in deterministic order."""
    d.ensure_index()
    vals = [(pi, fanout_count(d, pi)) for pi in sorted(d.pi_bits)]
    if not vals:
        return [], -1
    best = max(f for _, f in vals)
    return [pi for pi, f in vals if f == best], best


def gates_of_type(d: Design, gtype: str) -> List[Gate]:
    return [g for g in d.gates.values() if g.type == gtype]


def constant_nets(d: Design) -> Dict[str, str]:
    """Nets provably forced to a constant by controlling-value propagation
    seeded from literal 1'b0 / 1'b1 ties (O(gates) to fixpoint).  Returns a
    map net -> '0' | '1'.

    A21.1 ('a signal is functionally constant if it provably remains 0/1')
    counts such functionally-constant signals, not just literal ties.  DFF.Q
    is intentionally NOT treated as a constant here: a register output is not a
    constant *input*.  This matches always_constant(), which also treats DFF.Q
    as a free state variable rather than pinning it to the reset snapshot."""
    d.ensure_index()
    const: Dict[str, str] = {}        # net -> '0'/'1'

    def cval(net: str) -> Optional[str]:
        if net == CONST0:
            return "0"
        if net == CONST1:
            return "1"
        return const.get(net)

    def gate_out_const(g: Gate) -> Optional[str]:
        ins = [cval(f) for f in g.fanin]
        t = g.type
        if t == "buf":
            return ins[0]
        if t == "not":
            return None if ins[0] is None else ("1" if ins[0] == "0" else "0")
        if t in ("and", "nand"):
            if any(i == "0" for i in ins):
                return "0" if t == "and" else "1"
            if all(i == "1" for i in ins):
                return "1" if t == "and" else "0"
            return None
        if t in ("or", "nor"):
            if any(i == "1" for i in ins):
                return "1" if t == "or" else "0"
            if all(i == "0" for i in ins):
                return "0" if t == "or" else "1"
            return None
        if t in ("xor", "xnor"):
            if any(i is None for i in ins):
                return None
            par = ins.count("1") & 1
            if t == "xnor":
                par ^= 1
            return "1" if par else "0"
        return None

    changed = True
    while changed:
        changed = False
        for g in d.gates.values():
            if g.is_dff or not g.out or g.out in const:
                continue
            v = gate_out_const(g)
            if v is not None:
                const[g.out] = v
                changed = True
    return const


def gates_with_const_input(d: Design, gtype: str,
                           const_val: Optional[str] = None) -> List[Gate]:
    # A21.1: "constant" includes functionally-constant signals, so a literal
    # 1'b0/1'b1 tie OR a net forced constant by upstream controlling values
    # both qualify as a constant input.
    cmap = constant_nets(d)
    want = None if const_val is None else ("0" if const_val == "1'b0" else "1")
    out = []
    for g in d.gates.values():
        if gtype != "any" and g.type != gtype:
            continue
        for f in g.fanin:
            cv = "0" if f == CONST0 else "1" if f == CONST1 else cmap.get(f)
            if cv is not None and (want is None or cv == want):
                out.append(g)
                break
    return out


def gates_with_input_const1(d: Design) -> List[Gate]:
    return gates_with_const_input(d, "any", "1'b1")


def shared_fanin(d: Design, net_a: str, net_b: str) -> Set[str]:
    return fanin_cone_gates(d, net_a) & fanin_cone_gates(d, net_b)


def pin_report(g: Gate) -> str:
    if g.is_dff:
        return ("dff {}: .RN({}) .SN({}) .CK({}) .D({}) .Q({})".format(
            g.name, g.rn, g.sn, g.ck, g.fanin[0] if g.fanin else "", g.out))
    return "{} {}: out={} in={}".format(g.type, g.name, g.out,
                                        ", ".join(g.fanin))
