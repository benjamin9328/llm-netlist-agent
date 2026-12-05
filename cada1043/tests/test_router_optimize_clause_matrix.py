#!/usr/bin/env python3
"""Sixty exact routing regressions for optimize clause classification."""

import os
import sys


HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import router  # noqa: E402


def _expected(metric, cone, keep_basis=None, basis_cone=None):
    return ("optimize", {
        "metric": metric,
        "cone": cone,
        "keep_basis": keep_basis,
        "basis_cone": basis_cone,
    })


CASES = []


def _add(prompt, metric, cone, keep_basis=None, basis_cone=None):
    CASES.append((prompt, _expected(metric, cone, keep_basis, basis_cone)))


# 1-12: global objective followed by a local hard-basis constraint.
_add("Reduce the depth of the entire design, but require only n8's cone to remain NAND and NOT.",
     "depth", None, "nand_not", "n8")
_add("Minimize maximum depth across the whole design, but ensure n9's cone remains NOR and NOT only.",
     "depth", None, "nor_not", "n9")
_add("Optimize the full design for depth, except that n10's cone must remain AND and NOT only.",
     "depth", None, "and_not", "n10")
_add("Lower the depth of the overall design while n11's cone remains NAND and NOT only.",
     "depth", None, "nand_not", "n11")
_add("Shorten the critical path of the entire netlist whereas n12's cone remains NOR and NOT only.",
     "depth", None, "nor_not", "n12")
_add("Optimize the whole design for depth subject to n13's cone staying confined to AND and NOT only.",
     "depth", None, "and_not", "n13")
_add("Reduce the gate count of the entire design, but keep n14's cone NAND and NOT only.",
     "gates", None, "nand_not", "n14")
_add("Minimize the final gate count of the whole design provided that n15's cone stays NOR and NOT only.",
     "gates", None, "nor_not", "n15")
_add("Optimize the netlist for area while n16's cone remains AND and NOT only.",
     "gates", None, "and_not", "n16")
_add("Minimize the instance count of the entire design; keep n17's cone NAND and NOT only.",
     "gates", None, "nand_not", "n17")
_add("Reduce the footprint of the full design, but maintain n18's cone as NOR and NOT only.",
     "gates", None, "nor_not", "n18")
_add("Optimize the whole circuit for the fewest gates, except that n19's cone must remain AND and NOT only.",
     "gates", None, "and_not", "n19")
_add("Optimize the whole design for depth with the restriction that n8's cone remains NAND and NOT only.",
     "depth", None, "nand_not", "n8")
_add("Optimize the design for depth, but require n45's cone to be implemented exclusively with NAND and inverter gates.",
     "depth", None, "nand_not", "n45")
_add("Optimize the design for depth, but require n46's cone to be built only from NOR gates and inverters.",
     "depth", None, "nor_not", "n46")
_add("Optimize the design for depth, but require n47's cone to be composed only of AND gates and inversions.",
     "depth", None, "and_not", "n47")
_add("Optimize the design for depth, but require n48's cone to use NOT and NAND primitives only.",
     "depth", None, "nand_not", "n48")

# 13-24: the same semantics in reverse clause order.
_add("Keep only n20's cone NAND and NOT, but require optimizing the entire design for depth.",
     "depth", None, "nand_not", "n20")
_add("Maintain n21's cone as NOR and NOT only while minimizing maximum depth across the whole design.",
     "depth", None, "nor_not", "n21")
_add("Keep n22's cone AND and NOT only; optimize the full design for depth.",
     "depth", None, "and_not", "n22")
_add("Preserve n23's cone as NAND and NOT only whereas the overall design is optimized for depth.",
     "depth", None, "nand_not", "n23")
_add("Keep n24's cone NOR and NOT only provided that the entire netlist is optimized for depth.",
     "depth", None, "nor_not", "n24")
_add("Maintain n25's cone as AND and NOT only, but require reducing the whole design depth.",
     "depth", None, "and_not", "n25")
_add("Keep n26's cone NAND and NOT only while minimizing the final gate count of the whole design.",
     "gates", None, "nand_not", "n26")
_add("Maintain n27's cone as NOR and NOT only; reduce the entire design gate count.",
     "gates", None, "nor_not", "n27")
_add("Keep n28's cone AND and NOT only whereas the full design is optimized for area.",
     "gates", None, "and_not", "n28")
_add("Preserve n29's cone as NAND and NOT only, but require minimizing whole-netlist instance count.",
     "gates", None, "nand_not", "n29")
_add("Keep n30's cone NOR and NOT only provided that the overall design footprint is minimized.",
     "gates", None, "nor_not", "n30")
_add("Maintain n31's cone as AND and NOT only while optimizing the entire circuit for the fewest gates.",
     "gates", None, "and_not", "n31")

# 25-36: optimization and basis constraints refer to different local cones.
_add("Optimize the cone of n32 for depth while the cone of n44 remains NAND and NOT only.",
     "depth", "n32", "nand_not", "n44")
_add("Reduce n33's cone depth, but require n45's cone to remain NOR and NOT only.",
     "depth", "n33", "nor_not", "n45")
_add("Shorten the critical path in n34's cone except that n46's cone must remain AND and NOT only.",
     "depth", "n34", "and_not", "n46")
_add("Keep n47's cone NAND and NOT only while optimizing n35's cone for depth.",
     "depth", "n35", "nand_not", "n47")
_add("Maintain n48's cone as NOR and NOT only; minimize the depth of n36's cone.",
     "depth", "n36", "nor_not", "n48")
_add("Keep n49's cone AND and NOT only whereas n37's cone is optimized for depth.",
     "depth", "n37", "and_not", "n49")
_add("Minimize the gate count of n38's cone while n50's cone remains NAND and NOT only.",
     "gates", "n38", "nand_not", "n50")
_add("Reduce the area of the cone of n39, but ensure n51's cone remains NOR and NOT only.",
     "gates", "n39", "nor_not", "n51")
_add("Optimize n40's cone for gate count subject to n52's cone staying AND and NOT only.",
     "gates", "n40", "and_not", "n52")
_add("Keep n53's cone NAND and NOT only while minimizing the instance count of n41's cone.",
     "gates", "n41", "nand_not", "n53")
_add("Maintain n54's cone as NOR and NOT only; optimize n42's cone for area.",
     "gates", "n42", "nor_not", "n54")
_add("Keep n55's cone AND and NOT only whereas the gate count of n43's cone is minimized.",
     "gates", "n43", "and_not", "n55")

# 37-42: optimization and basis constraints intentionally share one cone.
_add("Optimize n56's cone for depth while keeping it NAND and NOT only.",
     "depth", "n56", "nand_not", "n56")
_add("Reduce the depth of n57's cone, but require it to remain NOR and NOT only.",
     "depth", "n57", "nor_not", "n57")
_add("Keep n58's cone AND and NOT only while optimizing its depth.",
     "depth", "n58", "and_not", "n58")
_add("Minimize the gate count of n59's cone while keeping it NAND and NOT only.",
     "gates", "n59", "nand_not", "n59")
_add("Reduce n60's cone area, but ensure it remains NOR and NOT only.",
     "gates", "n60", "nor_not", "n60")
_add("Keep n61's cone AND and NOT only while optimizing its gate count.",
     "gates", "n61", "and_not", "n61")

# 43-51: a local optimization objective with a design-wide basis constraint.
_add("Optimize n62's cone for depth while the entire design remains NAND and NOT only.",
     "depth", "n62", "nand_not", None)
_add("Reduce n63's cone depth, but require the whole netlist to remain NOR and NOT only.",
     "depth", "n63", "nor_not", None)
_add("Keep the full design AND and NOT only while optimizing n64's cone for depth.",
     "depth", "n64", "and_not", None)
_add("Maintain the entire circuit as NAND and NOT only; shorten the depth of n65's cone.",
     "depth", "n65", "nand_not", None)
_add("Optimize the area of n66's cone while the overall design remains NOR and NOT only.",
     "gates", "n66", "nor_not", None)
_add("Reduce n67's cone gate count, but ensure the whole design stays AND and NOT only.",
     "gates", "n67", "and_not", None)
_add("Keep the entire netlist NAND and NOT only while minimizing the instance count of n68's cone.",
     "gates", "n68", "nand_not", None)
_add("Maintain the full design as NOR and NOT only; optimize n69's cone for area.",
     "gates", "n69", "nor_not", None)
_add("Keep the whole circuit AND and NOT only whereas n70's cone is optimized for gate count.",
     "gates", "n70", "and_not", None)

# 52-60: reporting/equivalence clauses are not basis constraints or scopes.
_add("Optimize the design for depth, but require reporting the final depth afterward.",
     "depth", None)
_add("Reduce the entire design depth while preserving functional equivalence.",
     "depth", None)
_add("Optimize the whole netlist for depth; show the resulting maximum depth.",
     "depth", None)
_add("Minimize the gate count of the full design, but require reporting the final area.",
     "gates", None)
_add("Optimize the overall design for area while maintaining functional equivalence.",
     "gates", None)
_add("Reduce the entire circuit footprint; print the resulting gate count.",
     "gates", None)
_add("Optimize n71's cone for depth, but require reporting its final depth.",
     "depth", "n71")
_add("Minimize the gate count of n72's cone while preserving functional equivalence.",
     "gates", "n72")
_add("Optimize n73's cone for area; tell me its resulting gate count.",
     "gates", "n73")


def main():
    if len(CASES) != 65:
        raise AssertionError("expected 65 cases, got {}".format(len(CASES)))
    prompts = [prompt for prompt, _expected_result in CASES]
    if len(set(prompts)) != len(prompts):
        raise AssertionError("optimize clause matrix contains duplicate prompts")

    failures = []
    for index, (prompt, expected_result) in enumerate(CASES, 1):
        got = router.route(prompt)
        if got != expected_result:
            failures.append((index, prompt, expected_result, got))

    if failures:
        print("FAILURES ({}/60):".format(len(failures)))
        for index, prompt, expected_result, got in failures:
            print("  case {:02d}: {}".format(index, prompt))
            print("    expected: {}".format(expected_result))
            print("    got:      {}".format(got))
        return 1

    print("65/65 optimize clause routing cases passed with exact arguments.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
