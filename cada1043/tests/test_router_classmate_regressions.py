#!/usr/bin/env python3
"""Regression locks ported from the classmate working-tree router."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import router  # noqa: E402


CASES = [
    ("Convert all XNOR gates into NAND-only implementations, and do not disturb any other gate type.", "decompose", None),
    ("Because XNOR cells are unavailable in the target library, convert each of them into a NOR-only construction. Every other cell type is available, so those instances should stay as they are.", "decompose", None),
    ("Of the gates you just listed, how many belong to the fan-in cone of n333?", "fanin_cone_count", {"net": "n333"}),
    ("Report the deepest combinational path from an input to a register data pin.", "max_pi_to_dff_d", None),
    ("Compute the largest fanout present in the design at this point.", "max_fanout", {"net": None}),
    ("Restructure for minimum depth while preserving the NOR-only basis.", "optimize", None),
    ("Verify whether removing net n831 would sever every input-to-output route.", "is_cut", {"wire": "n831"}),
    ("Provide the gate population of the current netlist, split by primitive type.", "count_gates_by_type", None),
    ("What's the worst register-to-register depth here?", "max_reg_to_reg_depth", None),
    ("List the output ports whose logic depth exceeds 6 levels.", "outputs_depth_gt", {"k": 6}),
    ("List the registers clocked by net n796.", "dffs_by_clock", {"clk": "n796"}),
    ("Which gates are shared between the fan-in cones of n276 and n263?", "shared_fanin", {"a": "n276", "b": "n263"}),
    ("Is output n10 affected at all by input n6?", "depends_on", {"out": "n10", "in": "n6"}),
    ("Report gate g180's type and pins, and say whether it lies on a critical path.", "gate_info", {"gate": "g180"}),
    ("Has anything changed since we loaded the file?", "equivalent_to_original", None),
    ("Please determine the worst-case level count on any route from n220 to n319.", "depth_between", {"src": "n220", "dst": "n319"}),
    ("Instance g2381 should be labelled core_and0 from here on.", "rename_gate", {"old": "g2381", "new": "core_and0"}),
    ("Relabel net n1755 as sel_int across the design.", "rename_net", {"old": "n1755", "new": "sel_int"}),
    ("Enumerate the AND instances present in this design.", "list_gates_of_type", {"type": "and"}),
    ("On the present netlist, are there any floating pins left?", "floating_check", None),
    ("Does g21 sit on a worst-case route?", "gate_on_max_depth_path", {"gate": "g21"}),
    ("Point me at the deepest output bit.", "deepest_output", None),
    ("Report whether n63 is functionally constant 0.", "always_constant", {"net": "n63", "want": 0}),
    ("Does n227 ever change value?", "always_constant", {"net": "n227"}),
    ("Re-express the whole design over a NOR/NOT basis.", "remap_basis", None),
    ("Rewrite every XNOR gate as a NOR-only network, leaving other gate types alone.", "decompose", None),
    ("Fold the redundant inverter pairs into wires.", "collapse_inverters", None),
    ("Combine functionally equivalent gates into a single instance each.", "merge_duplicates", None),
    ("Give every load of n56 its own dedicated buffer.", "dedicated_buffers", {"net": "n56"}),
    ("Simplify the AND gates that hold a constant 0 on one pin by folding it through.", "propagate_constants", {"type": "and", "value": 0}),
    ("Kill the logic no output cares about; preserve equivalence.", "sweep_dangling", None),
    ("Hold every net to 21 sinks, adding as few gates as possible.", "limit_fanout", {"max_load": 21}),
    ("This block sits on the critical path of the whole chip -- everything else is negotiable, so give me the shallowest version you can build.", "optimize", None),
    ("Minimise the longest register-to-register combinational depth.", "optimize", None),
    ("List all register-to-register paths in this design.", "reg_to_reg_paths", None),
    ("List the instances that g161 feeds directly.", "immediate_successors", {"gate": "g161"}),
    ("Report the first-level fanout gates of g266.", "immediate_successors", {"gate": "g266"}),
    ("Which instances does g5 feed directly?", "immediate_successors", None),
    ("How many gates does g12 drive directly?", "gates_driven_by", {"gate": "g12"}),
]


NEGATIVE_CASES = [
    ("Net n45058 is overloaded: buffer it so that 6 sinks is its limit. Make sure nothing changes functionally.", "equivalent_to_original"),
    ("Simplify any gate whose pin is wired to a fixed level. Make sure nothing changes functionally.", "gate_info"),
    ("g919 becomes addr_or.", "rename_net"),
    ("g919 becomes addr_or.", "rename_gate"),
    ("Insert a buffer on everything g5 drives directly.", "immediate_successors"),
    ("Remove the gates g9 feeds directly.", "immediate_successors"),
    ("How many sinks does instance g37 feed?", "gates_driven_by"),
    ("The depth becomes larger after optimization.", "rename_net"),
    ("Reduce the critical path depth. Make sure nothing changes.", "gate_on_max_depth_path"),
    ("Is this circuit already built from only NAND and NOT?", "remap_basis"),
    ("The NAND/NOT basis is preferred for this library.", "remap_basis"),
    ("The XNOR replacement introduced how many new NOR gates?", "decompose"),
    ("Cut the depth of the deduplicated design.", "merge_duplicates"),
    ("Constant folding removed how many AND gates in the end?", "propagate_constants"),
    ("Buffer the overloaded net n5 so it drives at most 4 loads.", "dedicated_buffers"),
    ("Give the fanout of n174 and indicate whether it breaches a limit of 8 loads.", "limit_fanout"),
]


def main():
    failures = []
    for prompt, expected_tool, expected_args in CASES:
        got = router.route(prompt)
        if not got or got[0] != expected_tool:
            failures.append((prompt, expected_tool, got))
            continue
        for key, value in (expected_args or {}).items():
            if got[1].get(key) != value:
                failures.append((prompt, expected_args, got))
                break

    for prompt, forbidden_tool in NEGATIVE_CASES:
        got = router.route(prompt)
        if got and got[0] == forbidden_tool:
            failures.append((prompt, "not " + forbidden_tool, got))

    if failures:
        print("FAILURES ({}):".format(len(failures)))
        for failure in failures:
            print("  ", failure)
        sys.exit(1)
    print("classmate router regressions pass: {} positive, {} negative".format(
        len(CASES), len(NEGATIVE_CASES)))


if __name__ == "__main__":
    main()
