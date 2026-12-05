"""
optimize.py  -  Equivalence-guarded optimization passes.

The contest scores optimization testcases by  cost_min / cost  (Q8/Q9/Q23,
cost defined per-prompt -- in the released set it is "maximum logic depth"
or "depth of the cone of X").  A solution only counts if it is functionally
equivalent and obeys any structural constraint stated in the prompt
(Q21.4).  So this module is deliberately *safe*:

  * it only applies provably-correct rewrites (from transforms.py) plus
    associative-tree balancing (and/or/xor are associative+commutative),
  * it never leaves the requested gate basis (basis-preserving passes only),
  * it self-checks equivalence against a snapshot and reverts unless the
    prompt's objective-specific acceptance policy improves primary or safe
    secondary cost ("report original if already optimal").

For top-tier optimization scores a bundled ABC binary is the recommended
backend (Q10/Q15 allow third-party binaries); `abc_optimize` is the hook
for that and is used automatically when an `abc`/`abc.exe` is found.
"""

from __future__ import annotations

import csv
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable, List, Optional, Set, Tuple

from netlist import Design, Gate, CONST0, CONST1, is_const
import analysis as an
import transforms as tr
import funceq as fe
import verilog_reader as vr
import verilog_writer as vw
from response_budget import AdvancedDeadlineExceeded

_ASSOC = {"and", "or", "xor"}


# --------------------------------------------------------------------------
# associative-tree balancing  (depth reduction, equivalence-preserving)
# --------------------------------------------------------------------------
def balance_assoc(d: Design) -> int:
    """Rebalance single-fanout chains of the same associative/commutative
    operator into balanced trees.  A linear chain of n gates (depth n)
    becomes a balanced tree of depth ceil(log2(n+1))."""
    d.ensure_index()
    improved = 0
    for name in list(d.gates.keys()):
        g = d.gates.get(name)
        if g is None or g.type not in _ASSOC:
            continue
        leaves, internal = _gather_cluster(d, g)
        if len(internal) <= 1 or len(leaves) <= 2:
            continue
        y = g.out
        gtype = g.type
        for gn in internal:
            if gn in d.gates:
                del d.gates[gn]
        _build_balanced(d, gtype, leaves, y)
        improved += 1
    d.mark_dirty()
    d.ensure_index()
    return improved


def _gather_cluster(d: Design, g: Gate) -> Tuple[List[str], Set[str]]:
    """Collect the leaf nets and the internal same-type single-fanout gates
    that can be merged into one balanced tree rooted at g."""
    T = g.type
    leaves: List[str] = []
    internal: Set[str] = {g.name}
    stack = list(g.fanin)
    while stack:
        f = stack.pop()
        drv = d.driver.get(f)
        pg = d.gates.get(drv) if drv is not None else None
        if pg is not None and drv not in internal:
            single_fanout = len(d.loads.get(f, ())) == 1 and f not in d.po_bits
            if pg.type == T and not pg.is_dff and single_fanout:
                internal.add(drv)
                stack.extend(pg.fanin)
                continue
        leaves.append(f)
    return leaves, internal


def _build_balanced(d: Design, gtype: str, leaves: List[str],
                    y: str) -> None:
    def build(items: List[str]) -> str:
        if len(items) == 1:
            return items[0]
        if len(items) == 2:
            return tr._emit(d, gtype, [items[0], items[1]], gtype[:3])
        mid = len(items) // 2
        left = build(items[:mid])
        right = build(items[mid:])
        return tr._emit(d, gtype, [left, right], gtype[:3])

    # build all but the final op, then drive y with the top gate
    if len(leaves) == 2:
        tr._add(d, gtype, y, [leaves[0], leaves[1]], gtype[:3])
        return
    mid = len(leaves) // 2
    left = build(leaves[:mid])
    right = build(leaves[mid:])
    tr._add(d, gtype, y, [left, right], gtype[:3])


# --------------------------------------------------------------------------
# cost metrics
# --------------------------------------------------------------------------
def cost_depth(d: Design, cone_net: Optional[str] = None) -> int:
    if cone_net is not None:
        return an.cone_depth(d, cone_net)
    # full combinational depth: PO bits AND DFF.D pins.  Using max_depth_overall
    # (PO side only) reads ~0 on fully-registered designs, which blinds the
    # optimizer and its never-regress guard to the real register-feeding critical
    # path -- the cost the grader actually measures.
    return an.max_comb_depth_full(d)


def cost_gates(d: Design) -> int:
    return d.total_gate_count()


_DEPTH_GATE_GROWTH_FACTOR = 4
_DEPTH_GATE_GROWTH_ABS_FLOOR = 2000


def _depth_gate_growth_ok(before_gates: int, after_gates: int) -> bool:
    """Depth optimization may trade area for shorter critical paths, but the
    trade must be bounded so neutral/weak depth rewrites cannot explode size."""
    limit = max(before_gates * _DEPTH_GATE_GROWTH_FACTOR,
                before_gates + _DEPTH_GATE_GROWTH_ABS_FLOOR)
    return after_gates <= limit


def _accept_candidate(metric: str, cone_net: Optional[str],
                      before_cost: int, after_cost: int,
                      before_gates: int, after_gates: int) -> bool:
    """Objective-specific commit policy.

    Gate/area requests must reduce gate count.  Depth requests primarily
    optimize depth and may increase gates only within a fixed budget; if depth
    ties, accept only a secondary gate-count reduction and reject gate growth.
    Cone-depth requests follow the same rule on the target cone metric.
    """
    if metric == "gates":
        return after_cost < before_cost and after_gates < before_gates
    if metric == "depth":
        if after_cost < before_cost:
            return _depth_gate_growth_ok(before_gates, after_gates)
        if after_cost == before_cost:
            return after_gates < before_gates
        return False
    return after_cost < before_cost


# allowed combinational gate types per requested output basis; DFFs are checked
# separately by callers.  A contest prompt saying "only NAND and NOT" does not
# permit BUF in the committed netlist, even if ABC uses buffers internally.
_BASIS_ALLOWED = {
    "and_not":  {"and", "not"},
    "nand_not": {"nand", "not"},
    "nor_not":  {"nor", "not"},
    # "only AND, OR and NOT" -- a three-gate basis, wider than and_not.
    "and_or_not": {"and", "or", "not"},
}


def _basis_ok(d: Design, keep_basis: Optional[str],
              cone_net: Optional[str]) -> bool:
    """True iff the result honours the required gate basis: every combinational
    gate (in the cone if cone_net is set, else design-wide) is an allowed type.
    Unknown / no basis -> not enforced here."""
    allowed = _BASIS_ALLOWED.get(keep_basis)
    if allowed is None:
        return True
    if cone_net is not None:
        names = an.fanin_cone_gates(d, cone_net)
        gates = [d.gates[n] for n in names if n in d.gates]
    else:
        gates = list(d.gates.values())
    return all(g.is_dff or g.type in allowed for g in gates)


def _black_box_candidate_valid(reference: Design, candidate: Design,
                               keep_basis: Optional[str],
                               basis_scope: Optional[str],
                               verification_timeout: Optional[float] = None
                               ) -> bool:
    """Strict commit gate for ABC-derived candidates.

    Formal CEC alone is insufficient if a generated DFF.Q boundary placeholder
    leaked into the live design: rebuilding a combinational view can otherwise
    mask the bad connection by declaring that same placeholder as a PI.  Check
    the live boundary first, then require both a proof and an independent
    bit-parallel comparison.
    """
    import abc_io
    if abc_io.dff_q_placeholder_leaks(candidate):
        return False
    if not _basis_ok(candidate, keep_basis, basis_scope):
        return False
    formal = fe.design_equivalent(
        reference, candidate,
        abc_timeout=(120 if verification_timeout is None
                     else max(1, int(verification_timeout))))
    if formal.status != "equal" or not formal.proven:
        return False
    sanity = fe.design_equivalent(reference, candidate, use_abc=False)
    return sanity.status == "equal"


def _budget_soft_expired(response_budget) -> bool:
    return bool(response_budget is not None
                and response_budget.soft_expired())


def _budget_candidate_timeout(response_budget, spec, requested: float,
                              gate_count: int,
                              cleanup_reserve_s: float = 8.0
                              ) -> Optional[float]:
    if response_budget is None:
        return requested
    return response_budget.candidate_timeout(
        requested, _spec_expected_seconds(spec), gate_count,
        cleanup_reserve_s=cleanup_reserve_s)


def _budget_verification_timeout(response_budget,
                                 gate_count: int) -> Optional[float]:
    if response_budget is None:
        return 120.0
    return response_budget.verification_timeout(gate_count)


def _record_verification(response_budget, elapsed: float) -> None:
    if response_budget is not None:
        response_budget.record_verification(elapsed)


def _refinement_candidate_sane(reference: Design, candidate: Design,
                               keep_basis: Optional[str],
                               basis_scope: Optional[str]) -> bool:
    """Cheap guard used before replacing an already verified portfolio result.

    The final commit gate still performs formal CEC.  This early check exists
    so a bad optional refinement rolls back only to the prior safe candidate,
    instead of forcing the entire optimization request back to its input.
    """
    import abc_io
    if abc_io.dff_q_placeholder_leaks(candidate):
        return False
    if not _basis_ok(candidate, keep_basis, basis_scope):
        return False
    return fe.design_equivalent(
        reference, candidate, use_abc=False).status == "equal"


def _apply_local_basis_constraint(d: Design, keep_basis: Optional[str],
                                  basis_cone: Optional[str]) -> bool:
    """Remap only a non-empty fan-in basis scope after unrestricted ABC.

    A whole-design ABC rewrite may erase an internal cone root.  Such a
    candidate is unusable: treating the missing root as an empty cone would
    make the hard constraint pass vacuously.  Source boundaries remain valid
    roots; every other target must still have a combinational driver.
    """
    if keep_basis is None or basis_cone is None:
        return True
    d.ensure_index()
    sources = set(d.pi_bits) | {
        g.out for g in d.gates.values() if g.is_dff and g.out
    }
    if basis_cone not in sources and basis_cone not in d.driver:
        return False
    tr.remap_to_basis(d, keep_basis, cone_net=basis_cone,
                      only_types=None, prefer_abc=False)
    return _basis_ok(d, keep_basis, basis_cone)


# --------------------------------------------------------------------------
# top-level optimize entry
# --------------------------------------------------------------------------
# Multi-fidelity ABC recipe search (BORROW-3 / ORFS-agent): instead of one fixed
# ABC flow, try several AIG-optimization recipes, rank ALL by a CHEAP proxy (our
# gate-level cost on the read-back design), then run the EXPENSIVE full check
# (equivalence + basis) only on the best candidate(s).  Bounded by a soft time
# budget so it stays within the 300 s/request limit.  recipe = the command seq
# inserted between `strash` and the write/map in abc_io.abc_optimize.
_LONG_DC2_DCH_RECIPE = [
    "dc2", "dch", "balance", "dc2", "dch", "balance",
]
_ANDNOT_K8_RECIPE = [
    "dc2", "dch -f", "st", "if -g -K 8", "st", "dch -f",
]
# Stacked LUT decomposition for the AND/NOT macro path.  An offline beam search
# over the netlist the engine actually hands to optimize() for test28 (depth 130
# on ~49k gates, i.e. AFTER the prompt's AND/NOT remap) found the chain
# if-K6 >> if-K8 >> if-K8; folding it into ONE recipe and appending `dch -f`
# measured better than the chain itself -- depth 44 vs 46 -- in half the time,
# because a single call avoids two macro-expansion round trips.  Reference
# points on that same netlist: this recipe 44, the chain 46, the existing
# `if -g -K 8` + `dch -f` repeated three times by the loop below 47, one pass of
# it 57.  Gate count lands at 45846, BELOW the 48878 it starts from, so the
# depth/area growth guard is not in play.
_ANDNOT_K6K8K8_RECIPE = [
    "st", "if -g -K 6", "st",
    "st", "if -g -K 8", "st",
    "st", "if -g -K 8", "st",
    "dch -f",
]

# LUT-mapping depth recipes for the UNCONSTRAINED whole-design depth path.
# `if -g -K*` was previously reachable only from the and_not macro backend, so a
# request without a basis constraint never saw it.  An offline 37-netlist beam
# search (4 rounds, beam 3) found that 23/37 best chains start with `if -g -K 8`
# and that its hit rate RISES with design size (25% / 33% / 43% over the
# <2k / 2k-20k / >=20k gate buckets).  Each entry below is one winning chain
# flattened into a single recipe, so one ABC call reproduces a multi-round shape.
# A single-round portfolio using these reaches depth 946 over the same 37 cases
# versus 929 for the full 4-round beam -- 98.7% of the benefit without any
# structural change.  Kept separate from _DEPTH_RECIPES on purpose: that list
# also feeds the an_macro and cone-scoped pools, neither of which was measured.
_IF_K8 = ["st", "if -g -K 8", "st"]
_IF_K6 = ["st", "if -g -K 6", "st"]
_IFK8_DEPTH_RECIPES = [
    _IF_K8 + _IF_K8 + ["dch"],          # 13/37 wins -- most frequent winner
    _IF_K8 + _IF_K8 + _IF_K8,           # 9/37, incl. the 4 largest drops
    _IF_K8 + ["dch"],                   # 8/37
    _IF_K8 + _IF_K6 + ["dch"],          # 5/37
    _IF_K8 + _IF_K8 + ["resyn2rs"],     # ties on depth, lower gate count
]

_DEPTH_RECIPES = [
    ["dch"],
    ["resub", "balance"],
    ["dch", "if -K 2", "balance"],
    ["resyn2"],
    ["resyn2", "balance", "dch"],
    _LONG_DC2_DCH_RECIPE,
]
_GATE_RECIPES = [
    _LONG_DC2_DCH_RECIPE,
    ["dch", "resyn2", "resyn2", "balance"],
    ["dc2"],
    ["dch", "resyn2"],
    ["dc2", "dc2"],
    ["resyn2", "dc2", "resyn2"],
]

# Large whole-design AND/NOT depth cases bypass the normal portfolio and use
# exact macro mapping.  Start with the proven inexpensive baseline, retain one
# timing-oriented flow and one structurally different LUT decomposition, then
# try the requested longer dc2/dch/balance sequence.  Recipes that repeatedly
# exhausted their ABC allowance without producing a candidate are not kept in
# the contest-time path.
_CRITICAL_MACRO_RECIPES = [
    (["dch -f"], "speedup"),
    (_LONG_DC2_DCH_RECIPE, "map"),
    (["dch -f"], "map"),
    (["st", "if -g -K 6", "st", "dch -f"], "map"),
    # Appended, not reordered: designs that reach this path are exactly the ones
    # _prefer_critical_cone_only selects (and_not, >20k gates, depth <= 160), so
    # test28 lands here rather than in the candidate portfolio.  Measured on the
    # netlist optimize() actually receives for it (depth 130 / 48878 gates):
    # this recipe 44, the single `if -g -K 6` entry above 57.  `_spec_expected_seconds`
    # scores it at 16 s (measured 15.2 s), and the four entries above it total
    # ~80 s of the 180 s critical budget, so it is reached with room to spare.
    (_ANDNOT_K6K8K8_RECIPE, "map"),
]


def _lex_cost(des: Design, measure: Callable) -> Tuple[int, int]:
    return (measure(des), cost_gates(des))


def _try_critical_variants(raw: Design, clean: Optional[Design],
                           measure: Callable,
                           accept: Callable[[Design, str], bool]
                           ) -> Optional[str]:
    """Verify at most the best useful raw/clean form in the normal case.

    Deterministic cleanup can improve the secondary gate-count objective
    without changing depth.  Rank that form cheaply before proof: when it is
    strictly better, try it first and fall back to the raw mapper output only
    if validation rejects it.  A non-improving cleanup is never worth a second
    proof.  ``accept`` owns the incumbent comparison and formal validation.
    """
    variants = [("raw", raw)]
    if clean is not None and _lex_cost(clean, measure) < _lex_cost(raw, measure):
        variants = [("clean", clean), ("raw", raw)]
    for variant, cand in variants:
        if accept(cand, variant):
            return variant
    return None


def _prefer_critical_cone_only(metric: str, eff_basis: Optional[str],
                               cone_net: Optional[str],
                               basis_cone: Optional[str],
                               before_cost: int,
                               before_gates: int) -> bool:
    """Large whole-design AND/NOT remaps can be hurt by the generic ABC
    portfolio before critical-cone resynthesis runs.  On these designs, a
    direct critical-cone candidate is slower but can yield a lower depth."""
    return (metric == "depth" and eff_basis == "and_not"
            and cone_net is None and basis_cone is None
            and before_gates > 20000 and before_cost <= 160)


def _critical_cone_rounds(design: Design, keep_basis: str,
                          rounds: int = 4,
                          per_round_timeout: int = 45) -> bool:
    import abc_io
    changed = False
    for _ in range(rounds):
        try:
            improved = abc_io.abc_resynthesize_critical_cone(
                design, keep_basis, timeout=per_round_timeout)
        except AdvancedDeadlineExceeded:
            raise
        except Exception:
            improved = False
        if not improved:
            break
        changed = True
        tr.collapse_inverter_pairs(design)
        tr.merge_duplicates(design, functional=False)
    return changed


def _critical_tie_sweep(design: Design, keep_basis: str,
                        max_roots: int = 12) -> bool:
    """Batch-resynthesise all current max-depth endpoints once.

    After several single-root critical-cone rounds, a design may have many
    endpoints tied at the same maximum depth.  Rewriting them one by one with a
    full cleanup after each endpoint is too slow; this helper maps each tied
    cone with a cheap recipe, splices the successful cones, then runs one
    cleanup.  It commits only if the full-design depth drops.
    """
    if keep_basis != "and_not":
        return False
    import abc_io
    before = an.max_comb_depth_full(design)
    dm = an.net_depth_map(design)
    roots = []
    for g in design.gates.values():
        if g.is_dff and g.fanin and dm.get(g.fanin[0], 0) == before:
            roots.append(g.fanin[0])
    for po in design.po_bits:
        if dm.get(po, 0) == before:
            roots.append(po)
    roots = sorted(set(roots))[:max_roots]
    if len(roots) < 2:
        return False

    changed = False
    for root in roots:
        cone = abc_io._scalar_cone_comb(design, root)
        if cone.total_gate_count() < 8:
            continue
        cone_before = an.cone_depth(cone, root)
        cand = abc_io._abc_map_cone(cone, keep_basis, ["dch"], False, 30)
        if cand is None:
            continue
        if not all(g.type in ("and", "not", "buf")
                   for g in cand.gates.values()):
            continue
        if an.cone_depth(cand, root) >= cone_before:
            continue
        abc_io._splice_cone(design, root, cand)
        changed = True

    if not changed:
        return False
    tr.collapse_inverter_pairs(design)
    tr.merge_duplicates(design, functional=False)
    if abc_io._has_comb_cycle(design):
        return False
    return an.max_comb_depth_full(design) < before


def _critical_path_gates(design: Design) -> Tuple[int, str, str, List[Gate], List[str]]:
    design.ensure_index()
    dm = an.net_depth_map(design)
    depth, where = an.max_comb_depth_full_where(design)
    if where.startswith("flip-flop ") and where.endswith(".D"):
        ff = design.gates[where[len("flip-flop "):-2]]
        root = ff.fanin[0]
    elif where.startswith("output "):
        root = where[len("output "):]
    else:
        root = where
    cur = root
    gates: List[Gate] = []
    nets = [cur]
    while True:
        gn = design.driver.get(cur)
        if gn is None:
            break
        g = design.gates[gn]
        if g.is_dff:
            break
        gates.append(g)
        fins = [f for f in g.fanin if not is_const(f)]
        if not fins:
            break
        nxt = max(fins, key=lambda n: dm.get(n, 0))
        if dm.get(nxt, 0) >= dm.get(cur, 0):
            break
        cur = nxt
        nets.append(cur)
    gates.reverse()
    nets.reverse()
    return depth, where, root, gates, nets


def _packed_assign(sources: List[str]) -> Tuple[dict, int]:
    k = len(sources)
    width = 1 << k
    mask = (1 << width) - 1
    assign = {}
    for i, src in enumerate(sources):
        run = 1 << i
        period = run << 1
        word = 0
        pos = run
        while pos < width:
            word |= ((1 << run) - 1) << pos
            pos += period
        assign[src] = word & mask
    return assign, mask


def _slab_cut_inputs(design: Design, root: str, level: int,
                     dm: dict, cone_gates: Set[str]) -> List[str]:
    window = {
        name for name in cone_gates
        if dm.get(design.gates[name].out, 0) >= level
    }
    cut: Set[str] = set()
    for name in window:
        g = design.gates[name]
        for f in g.fanin:
            if is_const(f):
                continue
            drv = design.driver.get(f)
            if drv is not None and drv in window:
                continue
            cut.add(f)
    return sorted(cut)


def _truth_for_cut(design: Design, root: str,
                   cut_inputs: List[str]) -> Tuple[int, int]:
    assign, mask = _packed_assign(cut_inputs)
    vals = fe.simulate(design, [root], assign, mask)
    return vals.get(root, 0) & mask, mask


def _add_output_inverter(cone: Design, tmp_out: str, root: str) -> Design:
    out = cone.clone()
    g = Gate("not", out.new_inst("slab_inv"))
    g.out = root
    g.fanin = [tmp_out]
    out.outputs = {root: (None, None)}
    out.port_order = list(out.inputs) + [root]
    out.gates[g.name] = g
    out.mark_dirty()
    out.ensure_index()
    return out


def _slab_collapse_once(design: Design, cap: int = 16,
                        min_segment_depth: int = 6,
                        max_levels: int = 20,
                        timeout: int = 90) -> bool:
    import abc_io

    design.ensure_index()
    before_key = _lex_cost(design, an.max_comb_depth_full)
    max_depth, _, root, _, _ = _critical_path_gates(design)
    if max_depth < min_segment_depth:
        return False
    cone_gates = an.fanin_cone_gates(design, root)
    if not cone_gates:
        return False
    dm = an.net_depth_map(design)
    root_level = dm.get(root, max_depth)
    levels = []
    for level in range(root_level, 0, -1):
        if root_level - level + 1 < min_segment_depth:
            continue
        cut = _slab_cut_inputs(design, root, level, dm, cone_gates)
        if len(cut) <= cap:
            levels.append((level, cut))
            if len(levels) >= max_levels:
                break
    if not levels:
        return False

    recipes = [
        ["dch -f"],
        ["st", "if -g -K 6", "st", "dch -f"],
        ["st", "if -g -K 8", "st", "dch -f"],
        ["st", "if -g -K 4", "st", "dch -f"],
    ]
    best = None
    best_key = before_key
    start = time.perf_counter()

    for _, cut in levels:
        if time.perf_counter() - start > timeout:
            break
        truth, mask = _truth_for_cut(design, root, cut)
        for recipe in recipes:
            if time.perf_counter() - start > timeout:
                break
            for invert in (False, True):
                if time.perf_counter() - start > timeout:
                    break
                out_name = root if not invert else "__slab_neg_root"
                table = truth if not invert else (truth ^ mask)
                cone = abc_io.abc_synthesize_truth_andnot(
                    cut, table, out_name, recipe=recipe,
                    timeout=max(5, min(20, int(timeout))))
                if cone is None:
                    continue
                if invert:
                    cone = _add_output_inverter(cone, out_name, root)
                cand = design.clone()
                abc_io._splice_cone(cand, root, cone)
                tr.collapse_inverter_pairs(cand)
                tr.merge_duplicates(cand, functional=False)
                tr.sweep_dangling(cand)
                key = _lex_cost(cand, an.max_comb_depth_full)
                if key < best_key:
                    best = cand
                    best_key = key

    if best is None:
        return False
    _restore(design, best)
    return True


def _slab_collapse_rounds(design: Design, rounds: int = 3,
                          timeout: int = 120,
                          max_levels: int = 20) -> bool:
    changed = False
    start = time.perf_counter()
    for _ in range(rounds):
        remaining = timeout - (time.perf_counter() - start)
        if remaining < 10:
            break
        before = _lex_cost(design, an.max_comb_depth_full)
        if not _slab_collapse_once(design, timeout=int(remaining),
                                   max_levels=max_levels):
            break
        if _lex_cost(design, an.max_comb_depth_full) >= before:
            break
        changed = True
    return changed


def _should_try_slab(design: Design) -> bool:
    depth, _, root, _, _ = _critical_path_gates(design)
    if depth <= 0 or not root:
        return False
    try:
        support = len(fe.support_sources(design, [root]))
    except Exception:
        return False
    lb = math.ceil(math.log(max(1, support), 2)) if support > 1 else support
    return depth > 4 * max(1, lb)


def _prefix_chain_rewrite_once(design: Design,
                               side_slack: int = 0,
                               min_len: int = 16) -> bool:
    """Rewrite a single no-external-fanout AND/NOT recurrence chain.

    The chain is represented as one-variable functions and recomposed with a
    balanced tree for the final endpoint.  Intermediate chain values are left
    in place, so external readers keep seeing the original signals.
    """
    design.ensure_index()
    before = an.max_comb_depth_full(design)
    _, _, root, gates, nets = _critical_path_gates(design)
    if len(gates) < min_len or len(nets) != len(gates) + 1:
        return False
    support = 1
    try:
        import funceq as fe
        support = max(1, len(fe.support_sources(design, [root])))
    except Exception:
        pass
    lb = math.ceil(math.log(max(1, support), 2)) if support > 1 else support
    if before <= 4 * max(1, lb):
        return False
    dm = an.net_depth_map(design)

    def valid_segment(start: int) -> bool:
        for i in range(start, len(gates)):
            g = gates[i]
            chain_in = nets[i]
            if g.type == "not":
                if g.fanin != [chain_in]:
                    return False
            elif g.type == "and":
                if chain_in not in g.fanin:
                    return False
                side = g.fanin[1] if g.fanin[0] == chain_in else g.fanin[0]
                if side == chain_in:
                    return False
                if (not is_const(side)) and dm.get(side, 0) > dm.get(chain_in, 0) - side_slack:
                    return False
            else:
                return False
        return True

    start = None
    for i in range(0, len(gates) - min_len + 1):
        if valid_segment(i):
            start = i
            break
    if start is None:
        return False

    seq = [0]

    def add(gtype: str, out: str, fanin: List[str]) -> str:
        name = design.new_inst("pf")
        g = Gate(gtype, name)
        g.out = out
        g.fanin = list(fanin)
        design.gates[g.name] = g
        design.mark_dirty()
        return out

    def new_net() -> str:
        return design.new_net("pf")

    def mk_not(x: str) -> str:
        if x == CONST0:
            return CONST1
        if x == CONST1:
            return CONST0
        return add("not", new_net(), [x])

    def mk_and(a: str, b: str) -> str:
        if a == CONST0 or b == CONST0:
            return CONST0
        if a == CONST1:
            return b
        if b == CONST1:
            return a
        if a == b:
            return a
        return add("and", new_net(), [a, b])

    def mk_mux(sel: str, h0: str, h1: str, out: Optional[str] = None) -> str:
        if h0 == h1:
            if out is None:
                return h0
            if h0 == CONST0:
                return mk_and(CONST0, CONST0) if out is None else add("and", out, [CONST0, CONST0])
            if h0 == CONST1:
                return add("not", out, [CONST0])
            return add("and", out, [h0, h0])
        if sel == CONST0:
            val = h0
        elif sel == CONST1:
            val = h1
        elif h0 == CONST0 and h1 == CONST1:
            val = sel
        elif h0 == CONST1 and h1 == CONST0:
            val = mk_not(sel)
        else:
            ns = mk_not(sel)
            t1 = mk_and(sel, h1)
            t0 = mk_and(ns, h0)
            val = mk_not(mk_and(mk_not(t1), mk_not(t0)))
        if out is None or val == out:
            return val
        if val == CONST0:
            return add("and", out, [CONST0, CONST0])
        if val == CONST1:
            return add("not", out, [CONST0])
        return add("and", out, [val, val])

    pairs: List[Tuple[str, str]] = []
    for i in range(start, len(gates)):
        g = gates[i]
        chain_in = nets[i]
        if g.type == "not":
            pairs.append((CONST1, CONST0))
        else:  # and
            side = g.fanin[1] if g.fanin[0] == chain_in else g.fanin[0]
            pairs.append((CONST0, side))

    old_root_driver = design.driver.get(root)
    if old_root_driver in design.gates:
        del design.gates[old_root_driver]
        design.mark_dirty()

    def compose(left: Tuple[str, str], right: Tuple[str, str]) -> Tuple[str, str]:
        # left: x -> mid, right: mid -> y. Return right(left(x)).
        return (mk_mux(left[0], right[0], right[1]),
                mk_mux(left[1], right[0], right[1]))

    cur_pairs = pairs
    while len(cur_pairs) > 1:
        nxt: List[Tuple[str, str]] = []
        for i in range(0, len(cur_pairs), 2):
            if i + 1 == len(cur_pairs):
                nxt.append(cur_pairs[i])
            else:
                nxt.append(compose(cur_pairs[i], cur_pairs[i + 1]))
        cur_pairs = nxt

    seg_in = nets[start]
    mk_mux(seg_in, cur_pairs[0][0], cur_pairs[0][1], root)
    design.mark_dirty()
    design.ensure_index()
    if an.max_comb_depth_full(design) >= before:
        return False
    tr.sweep_dangling(design)
    return True


def _ordered_candidate_waves(pool, preferred):
    """Return (first_wave, second_wave) without dropping any pool member."""
    first = []
    for spec in preferred:
        if spec in pool and spec not in first:
            first.append(spec)
    second = [spec for spec in pool if spec not in first]
    return first, second


def _candidate_waves(metric: str, keep_basis: Optional[str],
                     cone_net: Optional[str]):
    """(backend, prefer_map, map_area, recipe, flow) candidates to try.

    The first wave contains historically useful, structurally diverse complete
    candidates (backend + mapping mode + recipe).  The second wave preserves
    every remaining candidate for hidden-case coverage.  Current search still
    runs the concatenated waves; the advanced response budget will later use
    this boundary to stop safely after a verified first-wave checkpoint.
    """
    if metric == "depth":
        recipes = _DEPTH_RECIPES
        # whole-design depth: genlib mapping aligns ABC delay with our gate-level
        # depth metric.  Try both pure delay (`map`) and area-recovery (`map -a`)
        # because long NAND/NOR chains can be much deeper after area recovery.
        # Cone-scoped requests use the generic path.
        if cone_net is None:
            pool = ([("abc", True, False, r, "map") for r in recipes] +
                    [("abc", True, True, r, "map") for r in recipes] +
                    [("abc", False, False, r, "map") for r in recipes])
            if keep_basis == "and_not":
                pool += [
                    ("an_macro", True, False, r, "map") for r in recipes
                ]
                pool += [
                    ("an_macro", True, False, ["dch -f"], "map"),
                    ("an_macro", True, False, ["dch -f"], "speedup"),
                    ("an_macro", True, False,
                     ["st", "if -g -K 4", "st", "dch -f"], "map"),
                    ("an_macro", True, False,
                     ["st", "if -g -K 6", "st", "dch -f"], "map"),
                    ("an_macro", True, False,
                     ["st", "if -g -K 8", "st", "dch -f"], "map"),
                    ("an_macro", True, False,
                     _ANDNOT_K8_RECIPE, "map"),
                    ("an_macro", True, False,
                     ["st", "if -g -K 8 -C 32", "st", "dch -f"], "map"),
                    ("an_macro", True, False,
                     ["st", "if -g -K 10 -C 32", "st", "dch -f"], "map"),
                    ("an_macro", True, False,
                     _ANDNOT_K6K8K8_RECIPE, "map"),
                ]
                preferred = [
                    # Existing four are left in place and in order; the stacked
                    # recipe is appended so it joins the first wave without
                    # displacing anything that was already tuned.
                    ("an_macro", True, False,
                     _LONG_DC2_DCH_RECIPE, "map"),
                    ("an_macro", True, False, _ANDNOT_K8_RECIPE, "map"),
                    ("abc", True, False, ["dch"], "map"),
                    ("an_macro", True, False, ["dch -f"], "speedup"),
                    ("an_macro", True, False,
                     _ANDNOT_K6K8K8_RECIPE, "map"),
                ]
            else:
                # Unconstrained whole-design depth: add the LUT-mapping chains
                # (see _IFK8_DEPTH_RECIPES).  Only the pure-delay `map` mode is
                # added -- across 37 measured netlists every winning if-K*
                # candidate used `map`, so `map -a` / no-map variants would cost
                # candidate budget without ever being selected.  Existing
                # candidates are untouched; this branch is the only one the
                # measurement covers (and_not and cone-scoped pools are not).
                pool += [("abc", True, False, r, "map")
                         for r in _IFK8_DEPTH_RECIPES]
                preferred = [
                    # The four entries below were tuned per-case and are
                    # deliberately left in place and in order; the if-K8 chains
                    # are appended after them, so they join the first wave
                    # without displacing anything that was already there.
                    ("abc", True, False, ["dch"], "map"),
                    ("abc", True, True,
                     ["dch", "if -K 2", "balance"], "map"),
                    ("abc", True, False, ["resub", "balance"], "map"),
                    ("abc", True, False,
                     ["resyn2", "balance", "dch"], "map"),
                    ("abc", True, False, _IF_K8 + _IF_K8 + ["dch"], "map"),
                    ("abc", True, False, _IF_K8 + _IF_K8 + _IF_K8, "map"),
                    ("abc", True, False, _IF_K8 + ["dch"], "map"),
                    ("abc", True, False, _IF_K8 + _IF_K6 + ["dch"], "map"),
                ]
            return _ordered_candidate_waves(pool, preferred)
        pool = [("abc", False, False, r, "map") for r in recipes]
        preferred = [
            ("abc", False, False, ["dch"], "map"),
            ("abc", False, False, ["resub", "balance"], "map"),
        ]
        return _ordered_candidate_waves(pool, preferred)

    pool = ([("abc", True, True, r, "map") for r in _GATE_RECIPES] +
            [("abc", True, False, r, "map") for r in _GATE_RECIPES] +
            [("abc", False, False, r, "map") for r in _GATE_RECIPES])
    preferred = [
        ("abc", True, False, _LONG_DC2_DCH_RECIPE, "map"),
        ("abc", True, True, _LONG_DC2_DCH_RECIPE, "map"),
        ("abc", True, False, ["dc2"], "map"),
        ("abc", True, False, ["dch", "resyn2"], "map"),
    ]
    return _ordered_candidate_waves(pool, preferred)


def _candidate_specs(metric: str, keep_basis: Optional[str],
                     cone_net: Optional[str]
                     ) -> List[Tuple[str, bool, bool, List[str], str]]:
    """Backward-compatible flattened first-wave + second-wave schedule."""
    first, second = _candidate_waves(metric, keep_basis, cone_net)
    return first + second


def _spec_recipe_text(spec) -> str:
    try:
        return " ; ".join(spec[3])
    except Exception:
        return ""


def _spec_map_mode(spec) -> str:
    """Human-readable ABC output mode for benchmark/event diagnostics."""
    if not spec:
        return ""
    try:
        backend, prefer_map, map_area = spec[:3]
        if backend == "an_macro":
            return spec[4] if len(spec) > 4 else "macro-map"
        if not prefer_map:
            return "generic"
        return "map -a" if map_area else "map"
    except Exception:
        return ""


def _spec_expected_seconds(spec) -> float:
    backend = spec[0] if spec else ""
    recipe = _spec_recipe_text(spec)
    flow = spec[4] if len(spec) > 4 else "map"
    if backend != "an_macro":
        return 18.0
    if "-C 64" in recipe or "-K 12" in recipe:
        return 45.0
    if "-C 32" in recipe or "-K 10" in recipe:
        return 30.0
    if flow == "speedup" or "dc2" in recipe:
        return 24.0
    return 16.0


def _spec_timeout_seconds(spec, remaining: Optional[float] = None) -> int:
    base = max(8.0, min(60.0, _spec_expected_seconds(spec)))
    if remaining is not None:
        base = min(base, max(5.0, remaining - 3.0))
    return int(max(5.0, base))


def _log_opt_event(stage: str, spec, timeout: Optional[float],
                   elapsed: Optional[float], status: str,
                   cost=None, secondary=None, note: str = "") -> None:
    path = os.environ.get("CADA_OPT_EVENTS_PATH")
    if not path:
        return
    fields = ["stage", "backend", "map_mode", "recipe", "flow", "timeout_s",
              "elapsed_s", "status", "cost", "secondary", "note"]
    backend = spec[0] if spec else ""
    flow = spec[4] if spec and len(spec) > 4 else ""
    row = {
        "stage": stage,
        "backend": backend,
        "map_mode": _spec_map_mode(spec),
        "recipe": _spec_recipe_text(spec),
        "flow": flow,
        "timeout_s": "" if timeout is None else "{:.3f}".format(float(timeout)),
        "elapsed_s": "" if elapsed is None else "{:.3f}".format(float(elapsed)),
        "status": status,
        "cost": "" if cost is None else str(cost),
        "secondary": "" if secondary is None else str(secondary),
        "note": note,
    }
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        exists = os.path.exists(path) and os.path.getsize(path) > 0
        with open(path, "a", newline="", encoding="utf-8") as fh:
            wr = csv.DictWriter(fh, fieldnames=fields)
            if not exists:
                wr.writeheader()
            wr.writerow(row)
    except Exception:
        pass


def _search_recipes(base: Design, specs: list, run: Callable, measure: Callable,
                    verify: Callable, base_cost, budget_s: float = 180.0,
                    clock: Callable = time.perf_counter,
                    secondary_measure: Optional[Callable] = None,
                    base_secondary=None,
                    response_budget=None) -> Optional[Design]:
    """Multi-fidelity search: run each spec (cheap), rank by proxy cost, then
    full-verify in cost order and return the first valid candidate that beats
    base_cost, or ties it with a better secondary cost when supplied.  Stops
    launching new runs once the soft time budget is hit.
    `run(spec) -> Optional[Design]`, `measure(des) -> cost`, `verify(des) -> bool`."""
    start = clock()
    scored = []
    gate_count = (cost_gates(base)
                  if isinstance(base, Design) else 0)
    for spec in specs:
        elapsed = clock() - start
        if elapsed > budget_s or _budget_soft_expired(response_budget):
            _log_opt_event("portfolio_skip", spec, None, elapsed,
                           "budget_exhausted")
            break                                     # budget: stop launching
        remaining = budget_s - elapsed
        if remaining < _spec_expected_seconds(spec):
            _log_opt_event("portfolio_skip", spec, None, elapsed,
                           "insufficient_remaining",
                           note=json.dumps({"remaining": remaining}))
            continue
        timeout = _spec_timeout_seconds(spec, remaining)
        timeout = _budget_candidate_timeout(
            response_budget, spec, timeout, gate_count)
        if timeout is None:
            _log_opt_event(
                "portfolio_skip", spec, None, elapsed,
                "deadline_reserve",
                note=json.dumps({
                    "remaining": (response_budget.soft_remaining()
                                  if response_budget is not None else None),
                }, sort_keys=True))
            break
        code = getattr(run, "__code__", None)
        t0 = clock()
        cand = run(spec, timeout) if code is None or code.co_argcount >= 2 \
            else run(spec)
        run_elapsed = clock() - t0
        if cand is not None:
            sec = secondary_measure(cand) if secondary_measure else 0
            primary = measure(cand)
            scored.append((primary, sec, spec, cand))
            _log_opt_event("portfolio_run", spec, timeout, run_elapsed,
                           "candidate", primary, sec)
        else:
            _log_opt_event("portfolio_run", spec, timeout, run_elapsed,
                           "no_result")
    scored.sort(key=lambda x: (x[0], x[1]))            # primary, then secondary
    for cost, sec, spec, cand in scored:
        if cost > base_cost:
            _log_opt_event("portfolio_verify", spec, None, None,
                           "stop_cost_worse", cost, sec)
            break                                     # ranked: no further gains
        if cost == base_cost:
            if secondary_measure is None or base_secondary is None \
                    or sec >= base_secondary:
                _log_opt_event("portfolio_verify", spec, None, None,
                               "stop_tie_not_better", cost, sec)
                break
        verify_timeout = _budget_verification_timeout(
            response_budget,
            cost_gates(cand) if isinstance(cand, Design) else gate_count)
        if verify_timeout is None:
            _log_opt_event("portfolio_verify", spec, None, None,
                           "deadline_reserve", cost, sec)
            break
        verify_start = time.perf_counter()
        verify_code = getattr(verify, "__code__", None)
        verified = (verify(cand, verify_timeout)
                    if verify_code is None or verify_code.co_argcount >= 2
                    else verify(cand))
        verify_elapsed = time.perf_counter() - verify_start
        _record_verification(response_budget, verify_elapsed)
        if verified:
            _log_opt_event("portfolio_verify", spec, None, verify_elapsed,
                           "accepted", cost, sec)
            return cand
        _log_opt_event("portfolio_verify", spec, None, verify_elapsed,
                       "rejected", cost, sec)
    return None


def _search_recipe_waves(base: Design, waves: List[list],
                         run: Callable, measure: Callable,
                         verify: Callable, base_cost,
                         budget_s: float = 180.0,
                         clock: Callable = time.perf_counter,
                         secondary_measure: Optional[Callable] = None,
                         base_secondary=None,
                         response_budget=None,
                         checkpoint_callback: Optional[Callable] = None
                         ) -> Optional[Design]:
    """Search each wave and checkpoint its best proven candidate.

    The first wave is verified before any second-wave recipe starts.  If the
    deadline reserve prevents later work, the last returned object is therefore
    already safe to commit.  Without an advanced response budget the behavior
    remains a full two-wave portfolio search.
    """
    started = clock()
    best = None
    incumbent_cost = base_cost
    incumbent_secondary = base_secondary
    for wave_index, specs in enumerate(waves):
        elapsed = clock() - started
        remaining = budget_s - elapsed
        if remaining <= 0 or _budget_soft_expired(response_budget):
            break
        found = _search_recipes(
            base, specs, run, measure, verify,
            base_cost=incumbent_cost,
            budget_s=remaining,
            clock=clock,
            secondary_measure=secondary_measure,
            base_secondary=incumbent_secondary,
            response_budget=response_budget)
        if found is not None:
            best = found
            incumbent_cost = measure(found)
            if secondary_measure is not None:
                incumbent_secondary = secondary_measure(found)
            if checkpoint_callback is not None:
                checkpoint_callback(found)
            elif response_budget is not None and isinstance(found, Design):
                response_budget.set_verified_checkpoint(found.clone())
            _log_opt_event(
                "portfolio_checkpoint", None, None,
                clock() - started, "accepted",
                incumbent_cost, incumbent_secondary,
                note=json.dumps({"wave": wave_index + 1},
                                sort_keys=True))
    return best


def optimize(d: Design, metric: str = "depth",
             cone_net: Optional[str] = None,
             keep_basis: Optional[str] = None,
             use_abc: bool = True,
             basis_cone: Optional[str] = None,
             response_budget=None) -> dict:
    """Optimize `d` for the given metric ('depth' | 'gates').

    keep_basis (if set) restricts which passes run so the design never leaves
    {nand,not} / {and,not} / {nor,not}.  basis_cone scopes that basis
    requirement to one fan-in cone (the prompt "... ensuring the cone of X uses
    only NAND/NOT ..."): the cost can still be whole-design or another cone, but
    the basis is enforced inside fanin_cone_gates(basis_cone).  If no
    basis_cone is provided, the basis requirement is design-wide.  If a scoped
    basis cone is empty, the constraint is vacuous and optimization runs
    unconstrained.  Returns a report dict including the before/after cost and
    whether equivalence held."""
    snap = d.clone()
    deadline_reached = False
    checkpoint_verified = False

    def measure(des):
        return cost_depth(des, cone_net) if metric == "depth" \
            else cost_gates(des)

    before = measure(d)
    before_gates = cost_gates(d)

    # Scope the basis requirement.  A basis_cone means keep_basis applies only
    # inside that fan-in cone (the cost may be whole-design or another cone).
    # When the scoped cone is empty the constraint is vacuous -> optimize freely
    # (eff_basis None).  No basis_cone means the basis is design-wide (e.g.
    # "the netlist remains NAND and NOT only").
    eff_basis = keep_basis
    basis_scope = basis_cone
    if keep_basis is not None and basis_cone is not None \
            and len(an.fanin_cone_gates(d, basis_cone)) == 0:
        eff_basis = None
        basis_scope = None
    baseline_basis_valid = _basis_ok(snap, eff_basis, basis_scope)

    # 1. always-safe, basis-preserving cleanups (all O(#gates) per pass)
    tr.collapse_inverter_pairs(d)
    tr.merge_duplicates(d, functional=False)
    tr.sweep_dangling(d)

    if metric == "depth" and eff_basis == "and_not":
        if tr.simplify_and_not_absorption(d):
            tr.collapse_inverter_pairs(d)
            tr.merge_duplicates(d, functional=False)
            tr.sweep_dangling(d)

    # The original snapshot is always a safe rollback checkpoint.  Expensive
    # deterministic cleanup on a very large design can itself consume the
    # search window; never start ABC or CEC after the cooperative stop.
    if _budget_soft_expired(response_budget):
        _restore(d, snap)
        return {
            "metric": metric, "before": before, "after": before,
            "before_gates": before_gates, "after_gates": before_gates,
            "equivalent": True, "reverted": True,
            "deadline_reached": True,
        }

    # 2. depth restructuring via associative-tree balancing.  This is
    #    basis-safe: it only rebalances existing AND/OR/XOR clusters into the
    #    SAME gate type, so a NAND/NOR-only netlist (which has no such gates)
    #    is left untouched, and an AND/NOT netlist stays AND/NOT.
    import abc_io
    have_abc = use_abc and abc_io.abc_available()

    # 2. pure-Python depth restructuring -- only when ABC is NOT available
    #    (ABC's depth optimization below supersedes balance_assoc).
    if metric == "depth" and not have_abc:
        for _ in range(2):
            if balance_assoc(d) == 0:
                break
            tr.merge_duplicates(d, functional=False)
        tr.sweep_dangling(d)

    # 3. ABC backend (best results) -- combinational-view optimization.
    #    Equivalence + cost are re-checked below (and by the dispatch
    #    transaction gate), so a bad result reverts: ABC is a safe best-effort.
    #    For a basis-constrained whole-design depth target, genlib mapping
    #    (`map`/`map -a`) and the generic AIG path can each win, so try all and
    #    keep the lower-cost VALID (equivalent + in-basis) candidate.
    if have_abc:
        base = d.clone()
        used_critical_only = False

        if baseline_basis_valid and _prefer_critical_cone_only(
                metric, eff_basis, cone_net, basis_cone,
                measure(d), cost_gates(d)):
            best_crit = None
            best_crit_cost = measure(d)
            best_crit_gates = cost_gates(d)
            best_crit_spec = None

            def _consider_critical(cand: Design, changed: bool, spec=None,
                                   variant: str = "raw") -> bool:
                nonlocal best_crit, best_crit_cost, best_crit_gates
                nonlocal best_crit_spec, deadline_reached
                if not changed:
                    return False
                ccost = measure(cand)
                cgates = cost_gates(cand)
                if ccost > best_crit_cost or (
                        ccost == best_crit_cost and cgates >= best_crit_gates):
                    return False
                verify_timeout = _budget_verification_timeout(
                    response_budget, cgates)
                if verify_timeout is None:
                    deadline_reached = True
                    _log_opt_event(
                        "critical_verify", spec, None, None,
                        "deadline_reserve", ccost, cgates,
                        note=json.dumps({"variant": variant},
                                        sort_keys=True))
                    return False
                verify_start = time.perf_counter()
                valid = _black_box_candidate_valid(
                    snap, cand, eff_basis, basis_scope,
                    verification_timeout=verify_timeout)
                verify_elapsed = time.perf_counter() - verify_start
                _record_verification(response_budget, verify_elapsed)
                _log_opt_event(
                    "critical_verify", spec, None, verify_elapsed,
                    "accepted" if valid else "rejected", ccost, cgates,
                    note=json.dumps({"variant": variant}, sort_keys=True))
                if not valid:
                    return False
                best_crit = cand.clone()
                best_crit_cost = ccost
                best_crit_gates = cgates
                best_crit_spec = spec
                if response_budget is not None:
                    response_budget.set_verified_checkpoint(
                        best_crit.clone())
                return True

            # Compose the exact AND/NOT macro mapper with the existing
            # critical-cone cleanup.  The large-design heuristic otherwise
            # skips the global candidate portfolio entirely, so macro mapping
            # and critical-cone resynthesis would compete instead of compose.
            crit_start = time.perf_counter()
            crit_budget = 180.0
            for mrecipe, mflow in _CRITICAL_MACRO_RECIPES:
                spec_hint = ("an_macro", True, False, mrecipe, mflow)
                remaining = crit_budget - (time.perf_counter() - crit_start)
                if remaining < _spec_expected_seconds(spec_hint) \
                        or _budget_soft_expired(response_budget):
                    deadline_reached = (
                        deadline_reached
                        or _budget_soft_expired(response_budget))
                    break
                macro = base.clone()
                macro_changed = False
                t0 = time.perf_counter()
                timeout = _spec_timeout_seconds(spec_hint, remaining)
                timeout = _budget_candidate_timeout(
                    response_budget, spec_hint, timeout, cost_gates(base))
                if timeout is None:
                    deadline_reached = True
                    _log_opt_event(
                        "critical_macro", spec_hint, None,
                        time.perf_counter() - crit_start,
                        "deadline_reserve")
                    break
                try:
                    macro_changed = abc_io.abc_optimize_andnot_macros(
                        macro, recipe=mrecipe, map_area=False, flow=mflow,
                        timeout=timeout) is not None
                    ccost = measure(macro) if macro_changed else None
                    cgates = cost_gates(macro) if macro_changed else None
                    _log_opt_event("critical_macro", spec_hint, timeout,
                                   time.perf_counter() - t0,
                                   "candidate" if macro_changed else "no_result",
                                   ccost, cgates)
                    if macro_changed:
                        clean = macro.clone()
                        clean_start = time.perf_counter()
                        tr.collapse_inverter_pairs(clean)
                        tr.merge_duplicates(clean, functional=False)
                        tr.sweep_dangling(clean)
                        clean_elapsed = time.perf_counter() - clean_start
                        clean_cost = measure(clean)
                        clean_gates = cost_gates(clean)
                        _log_opt_event(
                            "critical_cleanup", spec_hint, None, clean_elapsed,
                            "candidate", clean_cost, clean_gates,
                            note=json.dumps({
                                "raw_cost": ccost,
                                "raw_gates": cgates,
                            }, sort_keys=True))
                        _try_critical_variants(
                            macro, clean, measure,
                            lambda cand, variant: _consider_critical(
                                cand, True, spec_hint, variant))
                except AdvancedDeadlineExceeded:
                    raise
                except Exception as exc:
                    _log_opt_event("critical_macro", spec_hint, timeout,
                                   time.perf_counter() - t0, "exception",
                                   note="{}: {}".format(
                                       type(exc).__name__, str(exc)[:240]))
                    macro_changed = False

            if best_crit is None:
                fallback_timeout = 180.0
                if response_budget is not None:
                    fallback_timeout = response_budget.candidate_timeout(
                        180.0, 90.0, cost_gates(base),
                        cleanup_reserve_s=5.0)
                if fallback_timeout is not None:
                    cand = base.clone()
                    changed = _critical_cone_rounds(
                        cand, eff_basis, rounds=4,
                        per_round_timeout=max(
                            5, min(45, int(fallback_timeout / 4))))
                    if changed:
                        _critical_tie_sweep(cand, eff_basis)
                    _consider_critical(cand, changed)
                elif response_budget is not None:
                    deadline_reached = True

            if best_crit is not None:
                _log_opt_event("critical_select", best_crit_spec, None, None,
                               "accepted", best_crit_cost, best_crit_gates,
                               note="python-critical" if best_crit_spec is None else "")
                _restore(d, best_crit)
                checkpoint_verified = True
                # Do not invalidate a proven checkpoint with an optional
                # refinement during a contest-deadline request.  Offline
                # benchmarking retains the former refinement behavior.
                if response_budget is None:
                    post = d.clone()
                    changed = _critical_cone_rounds(
                        d, eff_basis, rounds=1, per_round_timeout=45)
                    if changed:
                        _critical_tie_sweep(d, eff_basis)
                    if (_lex_cost(d, measure) > _lex_cost(post, measure)
                            or not _refinement_candidate_sane(
                                post, d, eff_basis, basis_scope)):
                        _restore(d, post)
                    else:
                        checkpoint_verified = False
                used_critical_only = True

        if not used_critical_only:
            # A basis_cone is a LOCAL hard constraint, not a technology
            # library for the whole design.  Optimize globally with the full
            # primitive library, then remap only that fan-in cone.  Passing
            # eff_basis to ABC here would overconstrain every gate in the
            # netlist and can make the global depth objective substantially
            # worse.
            local_basis = eff_basis is not None and basis_scope is not None
            portfolio_basis = None if local_basis else eff_basis
            first_wave, second_wave = _candidate_waves(
                metric, portfolio_basis, cone_net)

            def _run(spec, timeout):
                backend, prefer_map, map_area, recipe, flow = spec
                cand = base.clone()
                try:
                    if backend == "an_macro":
                        if metric != "depth" or eff_basis != "and_not" \
                                or cone_net is not None:
                            return None
                        macro_started = time.perf_counter()
                        if abc_io.abc_optimize_andnot_macros(
                                cand, recipe=recipe, map_area=map_area,
                                flow=flow, timeout=timeout) is None:
                            return None
                        best_local = cand.clone()
                        best_key = _lex_cost(best_local, measure)
                        cur = cand
                        for _ in range(2):
                            repeat_timeout = timeout
                            if response_budget is not None:
                                # Iterative macro refinement is useful (test29)
                                # but all attempts must share this candidate's
                                # original allowance instead of each receiving
                                # a fresh timeout.
                                repeat_timeout = (
                                    timeout
                                    - (time.perf_counter() - macro_started))
                                if repeat_timeout < 5.0:
                                    break
                                repeat_timeout = _budget_candidate_timeout(
                                    response_budget, spec, repeat_timeout,
                                    cost_gates(cur),
                                    cleanup_reserve_s=8.0)
                                if repeat_timeout is None:
                                    break
                            nxt = cur.clone()
                            if abc_io.abc_optimize_andnot_macros(
                                    nxt, recipe=recipe, map_area=map_area,
                                    flow=flow,
                                    timeout=max(1, int(repeat_timeout))) is None:
                                break
                            key = _lex_cost(nxt, measure)
                            if key < best_key:
                                best_local = nxt.clone()
                                best_key = key
                                cur = nxt
                            else:
                                break
                        cand = best_local
                    else:
                        abc_io.abc_optimize(cand, metric=metric,
                                            keep_basis=portfolio_basis,
                                            cone_net=cone_net,
                                            prefer_map=prefer_map,
                                            map_area=map_area,
                                            recipe=recipe,
                                            timeout=timeout)
                        if local_basis and not _apply_local_basis_constraint(
                                cand, eff_basis, basis_scope):
                            return None
                    return cand
                except AdvancedDeadlineExceeded:
                    raise
                except Exception:
                    return None

            # multi-fidelity: cheap-rank every recipe, full-verify only the best.
            best = _search_recipe_waves(
                base, [first_wave, second_wave], _run, measure,
                verify=lambda c, timeout: _black_box_candidate_valid(
                    snap, c, eff_basis, basis_scope,
                    verification_timeout=timeout),
                # An invalid baseline is not a valid optimization solution.
                # Rank all legal candidates ahead of it even if enforcing the
                # hard basis constraint increases the numerical objective.
                base_cost=measure(d) if _basis_ok(base, eff_basis, basis_scope)
                else math.inf,
                secondary_measure=cost_gates,
                base_secondary=cost_gates(d)
                if _basis_ok(base, eff_basis, basis_scope) else math.inf,
                budget_s=(140.0 if metric == "depth"
                          and eff_basis is not None
                          and cone_net is None else 180.0),
                response_budget=response_budget)
            if best is not None:
                _restore(d, best)
                checkpoint_verified = True

            if metric == "depth" and eff_basis == "and_not" \
                    and basis_scope is None and cone_net is None \
                    and response_budget is None:
                post = d.clone()
                _critical_cone_rounds(
                    d, eff_basis, rounds=1, per_round_timeout=45)
                if (_lex_cost(d, measure) > _lex_cost(post, measure)
                        or not _refinement_candidate_sane(
                            post, d, eff_basis, basis_scope)):
                    _restore(d, post)
                else:
                    checkpoint_verified = False

    if metric == "depth" and eff_basis == "and_not" \
            and basis_scope is None and cone_net is None \
            and response_budget is None:
        if have_abc and _should_try_slab(d):
            cand = d.clone()
            try:
                changed = _slab_collapse_rounds(
                    cand, rounds=1, timeout=20, max_levels=2)
            except Exception:
                changed = False
            if changed and _lex_cost(cand, measure) < _lex_cost(d, measure) \
                    and _black_box_candidate_valid(
                        snap, cand, eff_basis, basis_scope):
                _restore(d, cand)

        for _ in range(2):
            cand = d.clone()
            try:
                changed = _prefix_chain_rewrite_once(cand)
            except Exception:
                changed = False
            if not changed or _lex_cost(cand, measure) >= _lex_cost(d, measure):
                break
            if fe.design_equivalent(snap, cand).status != "equal" \
                    or not _basis_ok(cand, eff_basis, basis_scope):
                break
            _restore(d, cand)

    # ABC optimization is a BLACK-BOX rewrite (not equivalence-preserving by
    # construction), so it must be CONFIRMED equivalent to commit; an
    # 'unknown' verdict reverts.  A basis-constrained request must ALSO stay in
    # the required gate basis -- the never-regress guard checks cost+equivalence
    # but NOT the basis, so emitting a disallowed gate (a hard-requirement
    # violation) would otherwise slip through.  Any exception -> revert.
    try:
        after = measure(d)
        after_gates = cost_gates(d)
        final_verify_start = time.perf_counter()
        if checkpoint_verified:
            # The selected candidate was already proven against `snap` and no
            # later pass modified it.  Repeating CEC here only burns the
            # deadline and cannot increase confidence.
            ok = True
            _log_opt_event(
                "final_verify", None, None, 0.0,
                "checkpoint_reused", after, after_gates,
                note=json.dumps({
                    "metric": metric,
                    "basis": eff_basis,
                    "cone": cone_net,
                    "basis_cone": basis_scope,
                }, sort_keys=True))
        elif _budget_soft_expired(response_budget):
            deadline_reached = True
            ok = False
        elif have_abc:
            verify_timeout = _budget_verification_timeout(
                response_budget, after_gates)
            if verify_timeout is None:
                deadline_reached = True
                ok = False
            else:
                ok = _black_box_candidate_valid(
                    snap, d, eff_basis, basis_scope,
                    verification_timeout=verify_timeout)
                _record_verification(
                    response_budget,
                    time.perf_counter() - final_verify_start)
        else:
            ok = (fe.design_equivalent(snap, d).status == "equal"
                  and _basis_ok(d, eff_basis, basis_scope))
        if not checkpoint_verified:
            _log_opt_event(
                "final_verify", None, None,
                time.perf_counter() - final_verify_start,
                "accepted" if ok else (
                    "deadline_reserve" if deadline_reached else "rejected"),
                after, after_gates,
                note=json.dumps({
                    "metric": metric,
                    "basis": eff_basis,
                    "cone": cone_net,
                    "basis_cone": basis_scope,
                }, sort_keys=True))
    except AdvancedDeadlineExceeded:
        raise
    except Exception as exc:
        elapsed = (time.perf_counter() - final_verify_start
                   if "final_verify_start" in locals() else None)
        _log_opt_event(
            "final_verify", None, None, elapsed, "exception",
            note="{}: {}".format(type(exc).__name__, str(exc)[:240]))
        ok = False
        after = before
        after_gates = before_gates

    basis_repaired = False
    accepted = ok and (not baseline_basis_valid or _accept_candidate(
        metric, cone_net, before, after, before_gates, after_gates))
    if not accepted:
        # revert: keep the original (counts as "already optimal" / safe)
        _restore(d, snap)
        after = before
        after_gates = before_gates
        reverted = True
        # ... except that a baseline which BREAKS the requested basis is not a
        # safe thing to keep.  The prompt states the basis as a hard
        # requirement and section 5 of the spec gives a case no credit at all
        # once one is violated, so a deterministic remap -- worse depth,
        # constraint honoured -- beats handing back the original.  Released
        # case test35 lands here: the cone it must confine to AND/OR/NOT still
        # holds the 86 NAND and 14 NOR gates that the earlier decompose
        # request never touched, and no ABC candidate satisfied the basis, so
        # the written netlist violated the request outright.
        if not baseline_basis_valid and eff_basis is not None:
            # `fallback`, not `snap`, is the reference: _restore aliases
            # d.gates onto snap.gates, so remapping d would corrupt snap and
            # the equivalence check would fault on a gate the remap deleted.
            # fallback is an independent copy of exactly the netlist that
            # would otherwise be written out.
            fallback = d.clone()
            try:
                tr.remap_to_basis(d, eff_basis, cone_net=basis_scope,
                                  only_types=None, prefer_abc=False)
                d.mark_dirty()
                d.ensure_index()
                if (_basis_ok(d, eff_basis, basis_scope)
                        and fe.design_equivalent(fallback, d).equal):
                    after = measure(d)
                    after_gates = cost_gates(d)
                    basis_repaired = True
                else:
                    _restore(d, fallback)
            except AdvancedDeadlineExceeded:
                _restore(d, fallback)
            except Exception:
                _restore(d, fallback)
    else:
        reverted = False

    return {"metric": metric, "before": before, "after": after,
            "before_gates": before_gates, "after_gates": after_gates,
            "equivalent": True, "reverted": reverted,
            "basis_repaired": basis_repaired,
            "deadline_reached": deadline_reached}


def _restore(d: Design, snap: Design) -> None:
    d.module = snap.module
    d.port_order = snap.port_order
    d.inputs = snap.inputs
    d.outputs = snap.outputs
    d.wires = snap.wires
    d.gates = snap.gates
    d.mark_dirty()
    d.ensure_index()


def _verify_equivalent(orig: Design, cur: Design, patterns: int = 1024,
                       seed: int = 0x1234) -> bool:
    """Random-pattern PO equivalence check (cheap, high-confidence).  The
    transforms used here are identity-preserving by construction, so this is
    a safety net rather than the proof."""
    import random
    rng = random.Random(seed)
    srcs = sorted(set(orig.pi_bits) |
                  {g.out for g in orig.gates.values() if g.is_dff})
    mask = (1 << patterns) - 1
    assign = {s: rng.getrandbits(patterns) for s in srcs}
    pos = sorted(orig.po_bits)
    vo = fe.simulate(orig, pos, assign, mask)
    vc = fe.simulate(cur, pos, assign, mask)
    return all((vo.get(p, 0) & mask) == (vc.get(p, 0) & mask) for p in pos)


# --------------------------------------------------------------------------
# ABC integration (optional, recommended for best optimization scores)
# --------------------------------------------------------------------------
def _abc_available() -> bool:
    return _abc_path() is not None


def _abc_path() -> Optional[str]:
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
            if os.path.exists(local):
                return local
    for cand in ("abc", "abc.exe"):
        local = os.path.join(here, "..", "bin", cand)
        if os.path.exists(local):
            return local
    return None


def abc_optimize(d: Design, metric: str = "depth",
                 keep_basis: Optional[str] = None) -> None:
    """Drive a bundled ABC binary for high-quality depth/area optimization,
    then read the result back.  Equivalence is re-checked by optimize()."""
    abc = _abc_path()
    if abc is None:
        return
    tmp = tempfile.mkdtemp(prefix="cada_abc_")
    try:
        in_v = os.path.join(tmp, "in.v")
        out_v = os.path.join(tmp, "out.v")
        vw.write_file(d, in_v)
        script = _abc_script(in_v, out_v, metric, keep_basis)
        subprocess.run([abc, "-q", script], cwd=tmp,
                       timeout=240, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if os.path.exists(out_v):
            new = vr.parse_file(out_v)
            # ABC may rename internal nets but preserves PI/PO; adopt it
            d.gates = new.gates
            d.wires = new.wires
            d.inputs = new.inputs
            d.outputs = new.outputs
            d.port_order = new.port_order or d.port_order
            d.mark_dirty()
            d.ensure_index()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _abc_script(in_v: str, out_v: str, metric: str,
                keep_basis: Optional[str]) -> str:
    cmds = ["read_verilog {}".format(in_v), "strash"]
    if metric == "depth":
        cmds += ["dch", "if -K 2", "balance", "balance"]
    else:
        cmds += ["dch", "resyn2", "resyn2"]
    # map back to the allowed primitive cells
    if keep_basis in ("nand_not", "and_not"):
        cmds += ["map", "sop"]
    cmds += ["write_verilog {}".format(out_v)]
    return "; ".join(cmds)


def abc_cec(d1: Design, d2: Design) -> Optional[bool]:
    """Combinational equivalence ground truth via a bundled ABC `cec`.

    Returns True (equivalent) / False (not equivalent) / None (no abc binary or
    inconclusive).  RESERVED HOOK: with no `abc` present this always returns
    None and the pure-Python checker (funceq.design_equivalent) is used instead.
    Drop a RHEL8-usable static `abc` at cada1043/bin/abc to activate proof-grade
    checking (Phase 2)."""
    abc = _abc_path()
    if abc is None:
        return None
    tmp = tempfile.mkdtemp(prefix="cada_cec_")
    try:
        v1 = os.path.join(tmp, "a.v")
        v2 = os.path.join(tmp, "b.v")
        vw.write_file(d1, v1)
        vw.write_file(d2, v2)
        proc = subprocess.run([abc, "-q", "cec {} {}".format(v1, v2)], cwd=tmp,
                              timeout=120, check=False,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out = ((proc.stdout or b"") + (proc.stderr or b"")).decode("utf-8", "replace").lower()
        if "not equivalent" in out or "are not equiv" in out:
            return False
        if "are equivalent" in out or "networks are equivalent" in out:
            return True
        return None
    except Exception:
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
