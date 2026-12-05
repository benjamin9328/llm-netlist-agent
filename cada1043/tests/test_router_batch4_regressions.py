#!/usr/bin/env python3
"""Regression tests for batch4 routing fuzz failures."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import router  # noqa: E402
import tools  # noqa: E402
from agent import Agent  # noqa: E402
from tools import Context  # noqa: E402


CASES = [
    ("Compute the maximum logic depth of the fanin cone of output n3.",
     ("cone_depth", {"net": "n3"})),
    ("Compute the max logic depth of the fan-in cone of primary output n3.",
     ("cone_depth", {"net": "n3"})),
    ("What is the logic depth of the cone of output n3?",
     ("cone_depth", {"net": "n3"})),
    ("Try to restructure the logic cone of output n8 using only NAND and NOT gates while preserving functional equivalence. Ensure the design functionality does not change.",
     ("remap_basis", {"basis": "nand_not", "cone": "n8",
                      "only_types": None})),
    ("Try to restructure the cone of n8 using only NAND and NOT gates.",
     ("remap_basis", {"basis": "nand_not", "cone": "n8",
                      "only_types": None})),
    ("Remap the entire design to use only NAND and NOT gates.",
     ("remap_basis", {"basis": "nand_not", "cone": None,
                      "only_types": None})),
    ("Perform depth optimization on the combinational logic while ensuring the cone of n11[0] continues to use only NAND and NOT gates. Ensure functional equivalence is preserved. The cost function is the maximum logic depth of the final design; smaller is better.",
     ("optimize", {"metric": "depth", "cone": None,
                   "keep_basis": "nand_not", "basis_cone": "n11[0]"})),
    ("Reduce critical path depth through logic restructuring, ensuring the cone of n10 maintains only NOR and NOT gates. Preserve functional equivalence. Report original if already optimal. The cost function is the maximum logic depth of the final design; smaller is better.",
     ("optimize", {"metric": "depth", "cone": None,
                   "keep_basis": "nor_not", "basis_cone": "n10"})),
    # Three gates named, so the constraint is and_or_not.  This row recorded
    # and_not until 2026-08-27: the neighbours above really do name two gates,
    # this one does not, and reading it as and_not is what left released case
    # test35 at depth 35 -> 35 under real ABC.  The cone already holds OR gates
    # when the optimize request arrives, so the narrower basis marks the
    # baseline invalid and no candidate can ever be committed.
    ("Optimize the logic to minimize maximum path depth, ensuring the cone of n15 contains only AND, OR, and NOT gates. Make sure nothing changes functionally. The cost function is the maximum logic depth of the final design; smaller is better.",
     ("optimize", {"metric": "depth", "cone": None,
                   "keep_basis": "and_or_not", "basis_cone": "n15"})),
    ("Optimize the depth of the cone of n8 while ensuring the cone of n8 maintains only NAND and NOT gates. Preserve functional equivalence. Report original if already optimal. The cost function is the depth of the cone of n8; smaller is better.",
     ("optimize", {"metric": "depth", "cone": "n8",
                   "keep_basis": "nand_not", "basis_cone": "n8"})),
    ("Minimize the critical path depth of the design, ensuring the netlist remains AND and NOT only. Make sure nothing changes functionally. The cost function is the maximum logic depth of the final design; smaller is better.",
     ("optimize", {"metric": "depth", "cone": None,
                   "keep_basis": "and_not", "basis_cone": None})),
    ("Try to insert buffers on the reset signal n1 to reduce its fanout to at most 4 loads. Ensure the design functionality does not change.",
     ("limit_fanout", {"max_load": 4, "net": "n1",
                       "gate_only": False, "optimize_area": False})),
    ("Insert buffers wherever needed so that no signal drives more than 16 loads. Make sure nothing changes functionally. The cost function is the total gate count of the final design; smaller is better.",
     ("limit_fanout", {"max_load": 16, "net": None,
                       "gate_only": False, "optimize_area": True})),
    ("Optimize the cone of n8 for depth while keeping it NAND and NOT only.",
     ("optimize", {"metric": "depth", "cone": "n8",
                   "keep_basis": "nand_not", "basis_cone": "n8"})),
    ("Optimize the depth of the entire design, while the cone of n8 remains NAND and NOT only.",
     ("optimize", {"metric": "depth", "cone": None,
                   "keep_basis": "nand_not", "basis_cone": "n8"})),
    ("Reduce the depth of the entire design, but require only n8's cone to remain NAND and NOT.",
     ("optimize", {"metric": "depth", "cone": None,
                   "keep_basis": "nand_not", "basis_cone": "n8"})),
    ("Reduce the depth of the entire design, but ensure only n8's cone remains NAND and NOT.",
     ("optimize", {"metric": "depth", "cone": None,
                   "keep_basis": "nand_not", "basis_cone": "n8"})),
    ("Reduce the depth of the entire design, except that n8's cone must remain NAND and NOT only.",
     ("optimize", {"metric": "depth", "cone": None,
                   "keep_basis": "nand_not", "basis_cone": "n8"})),
    ("Reduce the depth of n8's cone to improve the overall design depth.",
     ("optimize", {"metric": "depth", "cone": "n8",
                   "keep_basis": None, "basis_cone": None})),
    ("Keep only n8's cone NAND and NOT, but require optimizing the entire design for depth.",
     ("optimize", {"metric": "depth", "cone": None,
                   "keep_basis": "nand_not", "basis_cone": "n8"})),
    ("Keep the entire design NAND and NOT only, while optimizing n8's cone for depth.",
     ("optimize", {"metric": "depth", "cone": "n8",
                   "keep_basis": "nand_not", "basis_cone": None})),
    ("Keep n12's cone NOR and NOT only, while optimizing n8's cone for depth.",
     ("optimize", {"metric": "depth", "cone": "n8",
                   "keep_basis": "nor_not", "basis_cone": "n12"})),
    ("Keep only n8's cone NAND and NOT, while minimizing the final gate count.",
     ("optimize", {"metric": "gates", "cone": None,
                   "keep_basis": "nand_not", "basis_cone": "n8"})),
    ("Optimize the design, but require reporting the final depth after optimization.",
     ("optimize", {"metric": "depth", "cone": None,
                   "keep_basis": None, "basis_cone": None})),
    ("Optimize the cone of n8 for depth while cone n12 remains NAND and NOT only.",
     ("optimize", {"metric": "depth", "cone": "n8",
                   "keep_basis": "nand_not", "basis_cone": "n12"})),
    ("Optimize the cone of n8 for depth while the entire design remains NAND and NOT only.",
     ("optimize", {"metric": "depth", "cone": "n8",
                   "keep_basis": "nand_not", "basis_cone": None})),
    ("Optimize the logic cone of output n14 while ensuring the netlist remains NAND and NOT only. Preserve functional equivalence. Report original if already optimal. The cost function is the depth of the cone of n14; smaller is better.",
     ("optimize", {"metric": "depth", "cone": "n14",
                   "keep_basis": "nand_not", "basis_cone": None})),
    ("Could you the XNOR lowering added how many NOR cells?",
     ("gates_added_of_type", {"gtype": "nor"})),
    ("I'd like you to after isolating n2 loads, BUF delta.",
     ("gates_added_of_type", {"gtype": "buf"})),
    ("Please for this testcase, too many logic levels in the AND-NOT version; clean that up.",
     ("optimize", {"metric": "depth", "keep_basis": "and_not"})),
    ("Could you the AND/inverter form feels too ladder-like; make it more balanced?",
     ("optimize", {"metric": "depth", "keep_basis": "and_not"})),
    ("Please make n8's NAND/NOT cone shorter, confirm behavior, then emit the updated netlist.",
     ("optimize", {"metric": "depth", "cone": "n8", "keep_basis": "nand_not"})),
    ("Could you a NAND with a high side is really an inverter; apply that simplification?",
     ("propagate_constants", {"type": "nand", "value": 1})),
    ("constant-one NAND instances should not stay as NAND cells.",
     ("propagate_constants", {"type": "nand", "value": 1})),
    ("if an OR sees a one input, collapse it accordingly.",
     ("propagate_constants", {"type": "or", "value": 1})),
    ("from the floating-net report, how many open things were there.",
     ("last_count", {})),
    ("make ghost_wire less serial.",
     ("optimize", {"metric": "depth", "cone": "ghost_wire"})),
]


def _contains(got, expected):
    if not got or got[0] != expected[0]:
        return False
    for key, val in (expected[1] or {}).items():
        if got[1].get(key) != val:
            return False
    return True


def main():
    failures = []
    for prompt, expected in CASES:
        got = router.route(prompt)
        if not _contains(got, expected):
            failures.append((prompt, expected, got))

    optimize_schema = next(
        item for item in tools.TOOL_SCHEMAS if item["name"] == "optimize")
    properties = optimize_schema["parameters"].get("properties", {})
    if "basis_cone" not in properties:
        failures.append(("optimize schema", "basis_cone property", properties))
    expected_basis = ["nand_not", "and_not", "nor_not"]
    if properties.get("keep_basis", {}).get("enum") != expected_basis:
        failures.append(("optimize schema", expected_basis,
                         properties.get("keep_basis")))

    ag = Agent(Context(), llm=None, mode="router_only")
    decision, source, meta = ag._arbitrate_llm_router(
        "from the floating-net report, how many open things were there.",
        ("floating_check", {}),
        ("last_count", {}))
    if decision != ("last_count", {}):
        failures.append(("history report count arbitration", ("last_count", {}),
                         decision, source, meta))

    if failures:
        print("FAILURES ({}):".format(len(failures)))
        for item in failures:
            print("  ", item)
        sys.exit(1)
    print("batch4 routing regression prompts route to stable intents/slots.")


if __name__ == "__main__":
    main()
