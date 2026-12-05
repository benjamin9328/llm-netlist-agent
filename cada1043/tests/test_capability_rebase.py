#!/usr/bin/env python3
"""
test_capability_rebase.py - prove the L3 presets (capabilities.py, built over the
L2 basis) reproduce the legacy analysis.py tools (docs/ARCHITECTURE.md D2).

For extremum tools whose legacy implementation iterated a SET with strict '>',
the chosen object is non-deterministic on ties; we therefore require:
  * the VALUE always matches the legacy value (hard assertion), and
  * the chosen object matches whenever the extremum is UNIQUE.
Ties (where the preset is deterministic but legacy was arbitrary) are reported,
not failed -- they are a strict improvement.
dffs_by_clock is deterministic in both and must match exactly.
"""
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import analysis as an              # noqa: E402
import capabilities as cap         # noqa: E402
import primitives as p             # noqa: E402
from verilog_reader import parse_file  # noqa: E402

CASES = os.path.join(HERE, "..", "..", "testcases", "cases")


def _n_at_max(mapping):
    if not mapping:
        return 0
    m = max(mapping.values())
    return sum(1 for v in mapping.values() if v == m)


def main():
    designs = sorted(glob.glob(os.path.join(CASES, "*", "*.v")))
    designs = [d for d in designs if not d.endswith("_out.v")]
    fails, ties = [], []
    for dz in designs:
        label = os.path.basename(os.path.dirname(dz))
        d = parse_file(dz)
        d.ensure_index()

        # --- extremum tools: value must match; identity must match if unique ---
        for name, preset, legacy, kind, domain in (
            ("highest_fanout_pi", cap.highest_fanout_pi, an.highest_fanout_pi,
             "fanout", p.all_pi(d)),
            ("deepest_output", cap.deepest_output, an.deepest_output,
             "depth", p.all_po(d)),
            ("largest_fanin_output", cap.largest_fanin_output,
             an.largest_fanin_output, "cone_gates", p.all_po(d)),
        ):
            pw, pv = preset(d)
            lw, lv = legacy(d)
            if pv != lv:                       # value mismatch = real failure
                fails.append((label, name, "value", pv, lv))
                continue
            mp = p.metric_map(d, kind, domain) if domain else {}
            if _n_at_max(mp) > 1:
                ties.append((label, name, _n_at_max(mp)))
            elif pw != lw:                     # unique max but identity differs
                fails.append((label, name, "identity", pw, lw))

        # --- dffs_by_clock: deterministic both sides, must match exactly ---
        clocks = sorted({g.ck for g in d.gates.values() if g.is_dff and g.ck})
        for clk in clocks:
            if cap.dffs_by_clock(d, clk) != an.dffs_by_clock(d, clk):
                fails.append((label, "dffs_by_clock", clk, "", ""))

    print("checked {} designs".format(len(designs)))
    if ties:
        print("ties where preset is deterministic / legacy was arbitrary "
              "({}):".format(len(ties)))
        for t in ties[:12]:
            print("   ", t)
    if fails:
        print("FAILURES ({}):".format(len(fails)))
        for f in fails[:30]:
            print("  ", f)
        sys.exit(1)
    print("ALL presets reproduce legacy results (value-exact; identity-exact "
          "when unique). D2 re-base OK.")


if __name__ == "__main__":
    main()
