"""
capabilities.py - L3 named capabilities = thin PRESETS over the L2 basis.

This is the incremental-migration layer (docs/ARCHITECTURE.md D2): each of the
current 61 tools is re-expressed as a one-line composition of primitives, so the
"fast path" stops being 61 bespoke implementations and becomes presets over one
closed basis.  New phrasings then reuse the same primitives via the planner.

This first batch re-bases 4 analysis tools and is proven (tests/test_capability_
rebase.py) to reproduce the legacy analysis.py results -- matching the value
exactly on all 40 designs, and the chosen object whenever the extremum is unique.
Where the extremum ties, the preset is DETERMINISTIC (argmax tie-breaks by name),
whereas the legacy tool iterated a set and picked an arbitrary winner -- a strict
improvement, not a regression.
"""
from __future__ import annotations

from typing import List, Tuple

import primitives as p
from netlist import Design


def highest_fanout_pi(d: Design) -> Tuple[str, int]:
    """Which primary input has the highest fanout -> (pi, fanout)."""
    fmap = p.metric_map(d, "fanout", p.all_pi(d))
    if not fmap:
        return ("", -1)
    where = p.argmax(fmap)
    return (where, fmap[where])


def deepest_output(d: Design) -> Tuple[str, int]:
    """Which output bit has the deepest fan-in cone -> (po, depth)."""
    dmap = p.metric_map(d, "depth", p.all_po(d))
    if not dmap:
        return ("", -1)
    where = p.argmax(dmap)
    return (where, dmap[where])


def largest_fanin_output(d: Design) -> Tuple[str, int]:
    """Which output has the largest fan-in cone (most gates) -> (po, gates)."""
    cmap = p.metric_map(d, "cone_gates", p.all_po(d))
    if not cmap:
        return ("", -1)
    where = p.argmax(cmap)
    return (where, cmap[where])


def dffs_by_clock(d: Design, clk: str) -> List[str]:
    """All flip-flops driven by clock net `clk`."""
    groups = p.group_by(p.all_dff(d), lambda g: p.dff_pin_net(d, g, "ck"))
    return sorted(groups.get(clk, []))


# --------------------------------------------------------------------------
# state / history presets (ARCHITECTURE.md §3.8).  These take the session `ctx`
# (duck-typed: needs .design, .last_pre, .snapshots) and formalize the old
# per-tool `last_value` bookkeeping as an objective diff.
# --------------------------------------------------------------------------
def delta_of_last_edit(ctx) -> dict:
    """Change-set of the most recent committed transform; all-zero if no edit
    yet.  'how many gates were removed/added by the operation just performed'
    becomes delta_of_last_edit(ctx)['n_removed'] / ['n_added'] -- and
    'how many BUF gates were added' = ['added_by_type'].get('buf', 0)."""
    cur = getattr(ctx, "design", None)
    pre = getattr(ctx, "last_pre", None) or cur
    if cur is None:
        return p.delta(__EMPTY, __EMPTY)
    return p.delta(pre, cur)


def snapshot(ctx, name: str) -> None:
    """Save the current design under `name` (state/history)."""
    if getattr(ctx, "design", None) is None:
        raise ValueError("no design to snapshot")
    ctx.snapshots[name] = ctx.design.clone()


def restore(ctx, name: str) -> None:
    """Restore the design previously saved under `name`."""
    if name not in getattr(ctx, "snapshots", {}):
        raise ValueError("no snapshot named {!r}".format(name))
    ctx.design = ctx.snapshots[name].clone()


__EMPTY = Design()   # module-level empty design for the no-edit delta case
