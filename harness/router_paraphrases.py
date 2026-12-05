#!/usr/bin/env python3
"""
router_paraphrases.py  -  Paraphrase robustness test for the deterministic router.

Hidden testcases reuse the public TASK FAMILIES with different wording. The
router is the reliable primary interpreter (LLM is only a fallback), so the more
paraphrases it routes correctly, the less we depend on the small, non-
deterministic eval models.  This lists realistic paraphrases per family with the
expected tool and reports MISSES (routed to None -> would hit the LLM) and
MISROUTES (routed to the WRONG tool -> worse: a wrong answer).

Run:  python harness/router_paraphrases.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "cada1043", "src"))
import router  # noqa: E402

# (prompt, expected_tool)  -- expected_tool None means "acceptable to defer to LLM"
CASES = [
    # --- basic ops ---
    ("This is the beginning of a new testcase. The case name is test99.", "begin_testcase"),
    ("Start of testcase named foo7.", "begin_testcase"),
    ("Read in the design from top.v.", "load_design"),
    ("Load the netlist foo.v from the directory design/netlist/.", "load_design"),
    ("Output the current design to result.v.", "write_design"),
    ("Save the netlist as out.v.", "write_design"),
    ("Dump the design to final.v.", "write_design"),
    # --- gate counts ---
    ("Please count all the gates broken down by gate type.", "count_gates_by_type"),
    ("Report the number of each gate type in the design.", "count_gates_by_type"),
    ("How many gates of each type are there?", "count_gates_by_type"),
    ("What is the total gate count of the design?", "total_gate_count"),
    ("How many gates are there in total?", "total_gate_count"),
    # --- fanin cone size / depth ---
    ("How many gates are in the fanin cone of primary output n15?", "fanin_cone_count"),
    ("How many gates feed output n15?", "fanin_cone_count"),
    ("Compute the maximum logic depth of the fanin cone of output n3.", "cone_depth"),
    ("What is the logic depth of the cone of n3?", "cone_depth"),
    ("What is the maximum logic depth from input n2 to output n12?", "depth_between"),
    ("Determine the longest combinational path depth from n4 to n6.", "depth_between"),
    ("What is the maximum combinational depth in the entire design?", "max_depth_overall"),
    ("What is the deepest combinational path in the whole design?", "max_depth_overall"),
    # --- fanout ---
    ("What is the fanout of primary input n5? List all gates it drives directly.", "fanout"),
    ("How many loads does signal n5 drive?", "fanout"),
    ("Which primary input has the highest fanout?", "highest_fanout_pi"),
    ("Which input pin ends up driving the most gates?", "highest_fanout_pi"),
    # --- gate g0 ---
    ("What type of gate is g0? Report its pin connections.", "gate_info"),
    ("Determine the number of gates driven by g0.", "gates_driven_by"),
    ("Report every gate connected to the output of g0.", "gates_connected_to_output"),
    # --- paths ---
    ("Does every path from input n2 to output n12 pass through gate g0?", "every_path_through"),
    ("Determine whether a combinational path from n0 to n4 exists that does not traverse node n9.", "path_exists_avoiding"),
    ("Is there a path from n0 to n4 avoiding n9?", "path_exists_avoiding"),
    ("List every path originating at primary input n0 and terminating at primary output n10.", "enumerate_paths"),
    ("Find all combinational paths from primary input n2 to primary output n12.", "enumerate_paths"),
    ("List all paths from n2 to n12.", "enumerate_paths"),
    ("Determine whether wire n55 is a cut between any primary input and any primary output.", "is_cut"),
    # --- equivalence / functional ---
    ("Determine whether signals n296 and n269 are functionally equivalent.", "equivalent_signals"),
    ("Check whether internal signals n55 and n51 are functionally equivalent for all inputs.", "equivalent_signals"),
    ("Are signals n1 and n2 equivalent?", "equivalent_signals"),
    ("Verify functional equivalence between the current design and the original loaded netlist.", "equivalent_to_original"),
    ("Is output n16 always 0 regardless of all inputs?", "always_constant"),
    ("Is signal n16 stuck at 1 for every input?", "always_constant"),
    ("Does output n8 depend on input n1?", "depends_on"),
    ("Derive the Boolean equation for output n16 in terms of its primary inputs.", "boolean_expression"),
    ("What Boolean function does output n8 compute in terms of the primary inputs?", "boolean_expression"),
    # --- ports / dff ---
    ("Please list all the primary inputs with their bit widths.", "list_primary_inputs"),
    ("List all primary outputs with their bit widths.", "list_primary_outputs"),
    ("How many primary inputs and primary outputs does this design have?", "count_pi_po"),
    ("List all flip-flops driven by clock n0.", "dffs_by_clock"),
    ("Which output bit has the deepest fanin logic cone?", "deepest_output"),
    # --- transformations ---
    # buffer-insertion scope: 3rd element asserts the gate_only flag is set
    # right (gate => True, signal/net/wire => False, named net => False).
    ("Insert buffers wherever needed so that no gate drives more than 4 loads.", "limit_fanout", {"gate_only": True}),
    ("Add buffer stages so no signal has fanout greater than 8, preserving functionality.", "limit_fanout", {"gate_only": False}),
    ("Add buffers so that no gate output drives more than 4 loads.", "limit_fanout", {"gate_only": True}),
    ("Buffer the design so no logic gate drives more than 4 cells.", "limit_fanout", {"gate_only": True}),
    ("Limit each gate fanout to 4 by inserting buffers.", "limit_fanout", {"gate_only": True}),
    ("Insert buffers so that no net drives more than 4 loads.", "limit_fanout", {"gate_only": False}),
    ("Buffer high-fanout nets so that no wire has more than 4 sinks.", "limit_fanout", {"gate_only": False}),
    ("Insert buffers so that no signal drives more than 4 loads, especially on gate g0.", "limit_fanout", {"gate_only": False}),
    ("Try to insert buffers on the reset signal n1 to reduce its fanout to at most 4 loads per driver.", "limit_fanout", {"net": "n1", "gate_only": False}),
    ("Rename gate g0 to renamed_gate.", "rename_gate"),
    ("Rename wire n74 to renamed_wire.", "rename_net"),
    ("Update the name of signal n440 to renamed_wire throughout the netlist.", "rename_net"),
    ("Find all back-to-back inverter pairs and collapse them into a wire.", "collapse_inverters"),
    ("Find and merge all gate pairs that are functionally equivalent.", "merge_duplicates"),
    ("Remove all dangling gates that do not contribute to any primary output.", "sweep_dangling"),
    ("Trim unused wires and gates.", "sweep_dangling"),
    ("Reduce the critical path depth through restructuring. The cost function is the maximum logic depth; smaller is better.", "optimize"),
    ("Reconstruct the entire netlist using only AND and NOT gates.", "remap_basis"),
    ("Convert the logic cone of n10 to use only NOR and NOT gates.", "remap_basis"),
    ("Decompose all XOR gates in the fanin cone of n15 into AND, OR, and NOT gates.", "decompose"),
    ("Convert every XOR gate to an equivalent 4-NAND circuit.", "decompose"),
    ("Report any AND gates with a constant 0 input in this design.", "gates_with_const"),

    # ===== widened paraphrases (Step 1: shrink the LLM-fallback surface) =====
    # gate counts / total
    ("Give me a breakdown of the gates by type.", "count_gates_by_type"),
    ("Tabulate how many of each gate type there are.", "count_gates_by_type"),
    ("How big is the design in total gate count?", "total_gate_count"),
    # count of a specific type "now" (after a transform)
    ("How many NOT gates are currently in the design?", "count_type_now"),
    ("How many NAND gates are there now?", "count_type_now"),
    ("How many NAND gates are now in the restructured cone of output n8?", "count_type_now"),
    # reg-to-reg
    ("List all register-to-register paths in this design through combinational logic.", "reg_to_reg_paths"),
    ("What is the maximum combinational depth on any register-to-register path?", "max_reg_to_reg_depth"),
    # PI -> DFF.D depth
    ("What is the maximum logic depth from any primary input to any DFF D-pin?", "max_pi_to_dff_d"),
    # outputs deeper than K
    ("How many outputs have a logic depth greater than 4?", "outputs_depth_gt"),
    # zero-length paths
    ("Find all paths of length 0 (direct wire connections from PI to PO).", "zero_length_paths"),
    ("Are there any length-zero paths from a primary input to a primary output?", "zero_length_paths"),
    # articulation points
    ("Find all articulation points in the combinational graph between n2 and n14.", "articulation_points"),
    # symmetry
    ("Check whether the function at n11 is symmetric with respect to inputs n3 and n9[0].", "symmetric"),
    ("Is output n8 symmetric in n3 and n4[0]?", "symmetric"),
    # gate on a maximum-depth path
    ("Determine whether gate g0 lies on any maximum-depth path of the design.", "gate_on_max_depth_path"),
    ("Is g0 on a maximum-depth path?", "gate_on_max_depth_path"),
    # exists pair a,b with NAND(a,b) == target
    ("Does there exist any pair of internal signals (a, b) such that NAND(a, b) is equivalent to n25?", "find_pair"),
    # DFF enable / hold detection
    ("Report the D input logic of the flip-flops to find any enable or hold structures.", "detect_dff_enables"),
    # largest fan-in cone output
    ("Which output has the largest fanin cone?", "largest_fanin_output"),
    # gates connected to a named net
    ("List all gates that now connect to the renamed signal renamed_sig.", "gates_connected_to_net"),
    ("Which gates are connected to net n1289?", "gates_connected_to_net"),
    # shared fan-in cone gates
    ("Report all gates shared between the fanin cones of n16 and n17.", "shared_fanin"),
    # transitive fan-out / reachability (both phrasings -> same tool)
    ("Determine all gates reachable from n2.", "transitive_fanout"),
    ("List downstream gates reachable from n2.", "transitive_fanout"),
    ("How many gates are reachable downstream from primary input n0?", "transitive_fanout"),
    ("What is the transitive fanout of primary input n0? List all gates reachable from n0.", "transitive_fanout"),
    ("Find every gate in the fan-out cone of n2.", "transitive_fanout"),
    # transitive fan-in cone
    ("Compute the fan-in logic cone of output n14 and list all gates that contribute to it.", "transitive_fanin"),
    # dedicated per-load buffers (distinct from a max-fanout limit)
    ("Insert a BUF gate on signal n2 so that each load of n2 is driven through a dedicated buffer.", "dedicated_buffers"),
    ("Add a dedicated buffer for every load of net n2.", "dedicated_buffers"),
    # constant propagation
    ("Simplify the reported NAND gates by propagating their constant inputs.", "propagate_constants"),
    ("Propagate the constant-0 inputs of the reported AND gates.", "propagate_constants"),
    # gates ADDED by a decomposition (new gates_added_of_type tool)
    ("How many NOR gates were added by replacing the XNOR gates?", "gates_added_of_type"),
    ("How many NAND gates were added by replacing the XOR gates?", "gates_added_of_type"),
    ("How many BUF gates were added by the buffer insertion just performed?", "gates_added_of_type"),
    # delta counts of the last op (removed / merged / eliminated)
    ("How many dangling gates were removed?", "last_count"),
    ("How many gates were merged as structural duplicates?", "last_count"),
    ("How many redundant gates were removed?", "last_count"),
    ("How many NAND gates were eliminated by constant propagation?", "last_count"),
    # basis remap / decomposition (harder wording)
    ("Rebuild the whole netlist using only NAND and NOT gates.", "remap_basis"),
    ("Map the design to a NAND-NOT basis while preserving functionality.", "remap_basis"),
    ("Convert every XNOR gate in this design to an equivalent NOR-only circuit.", "decompose"),
    ("Replace all XNOR gates with equivalent NOR-only implementations.", "decompose"),
    # equivalence (harder wording)
    ("Are the two internal signals n55146 and n55104 functionally the same?", "equivalent_signals"),
    ("Confirm the current design is still functionally equivalent to the netlist as last loaded.", "equivalent_to_original"),
    ("Prove that the transformed design is equivalent to the pre-transformation netlist.", "equivalent_to_original"),
    ("After the previous transformation, confirm the design still matches the original netlist.", "equivalent_to_original"),
    # redundancy removal (test38): "redundant" = duplicate -> merge_duplicates (router's convention)
    ("Are there any redundant gates that can be removed without changing functionality? Remove them.", "merge_duplicates"),
]


def main():
    miss, misroute, ok = [], [], 0
    scope_fail = []
    for case in CASES:
        prompt, exp = case[0], case[1]
        want_args = case[2] if len(case) > 2 else None
        got = router.route(prompt)
        tool = got[0] if got else None
        if tool == exp:
            ok += 1
            if want_args:
                args = got[1] if isinstance(got[1], dict) else {}
                for k, v in want_args.items():
                    if bool(args.get(k)) != bool(v) and args.get(k) != v:
                        scope_fail.append((prompt, k, v, args.get(k)))
        elif tool is None:
            miss.append((prompt, exp))
        else:
            misroute.append((prompt, exp, tool))
    if scope_fail:
        print("\nSCOPE MISMATCH ({}) -- right tool, wrong arg (buffer scope):".format(len(scope_fail)))
        for p, k, want, got_v in scope_fail:
            print("  {}={} want {} | {}".format(k, got_v, want, p[:56]))
    n = len(CASES)
    print("router paraphrase coverage: {}/{} correct".format(ok, n))
    if misroute:
        print("\nMISROUTED ({}) -- wrong tool, would give a wrong answer:".format(len(misroute)))
        for p, e, g in misroute:
            print("  want {:22} got {:22} | {}".format(e, g, p[:60]))
    if miss:
        print("\nMISSED ({}) -- routed to None, falls back to LLM:".format(len(miss)))
        for p, e in miss:
            print("  want {:22} | {}".format(e, p[:64]))
    return 1 if (misroute or miss) else 0


if __name__ == "__main__":
    sys.exit(main())
