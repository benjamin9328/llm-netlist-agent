#!/usr/bin/env python3
"""
generate_fuzz_paraphrases.py - deterministic first-batch routing fuzz prompts.

Gold labels in this file come from the family specification below, never from
the deterministic router output.  The goal is to push prompts outside the public
case wording comfort zone while keeping each row manually auditable.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from typing import Dict, Iterable, List


def _row(case: str, family: str, prompt: str, intent: str, args: Dict,
         strategy: str, note: str = "", expected_slot_status: str = "ok",
         preload: bool = True, state_last_value: str = "",
         state_last_report_count: str = "", state_last_transform: bool = False) -> Dict[str, str]:
    return {
        "case": case,
        "family": family,
        "strategy": strategy,
        "prompt": prompt,
        "gold_intent": intent,
        "gold_args": json.dumps(args, sort_keys=True),
        "expected_slot_status": expected_slot_status,
        "preload": "1" if preload else "0",
        "state_last_value": str(state_last_value) if state_last_value != "" else "",
        "state_last_report_count": str(state_last_report_count) if state_last_report_count != "" else "",
        "state_last_transform": "1" if state_last_transform else "",
        "notes": note,
    }


def _rows() -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []

    # Mutating prompts with verbs deliberately outside the current action-word
    # comfort zone ("shorten", "get rid of", "make ... no deeper than", ...).
    rows += [
        _row("test28", "mutating_no_keyword_optimize",
             "Shorten the critical path as much as you can, keeping the design AND/NOT-only and functionally unchanged.",
             "optimize", {"metric": "depth", "keep_basis": "and_not"},
             "no_action_word"),
        _row("test33", "mutating_no_keyword_optimize",
             "Make the cone of n8 no deeper if possible while keeping it in NAND and NOT form and preserving behavior.",
             "optimize", {"metric": "depth", "cone": "n8", "keep_basis": "nand_not"},
             "no_action_word"),
        _row("test40", "mutating_no_keyword_optimize",
             "Can the n14 cone be made shallower without leaving the NAND/NOT implementation or changing function?",
             "optimize", {"metric": "depth", "cone": "n14", "keep_basis": "nand_not"},
             "no_action_word"),
        _row("test28", "mutating_no_keyword_remap",
             "Rebuild the whole circuit using just AND and NOT primitives, with the same truth table.",
             "remap_basis", {"basis": "and_not"}, "no_action_word"),
        _row("test40", "mutating_no_keyword_remap",
             "Use only NAND and NOT cells for the entire design, but keep the logic equivalent.",
             "remap_basis", {"basis": "nand_not"}, "no_action_word"),
        _row("test35", "mutating_no_keyword_decompose",
             "Realize every XOR as a four-NAND implementation and keep functionality intact.",
             "decompose", {"kind": "xor", "target": "nand"}, "no_action_word"),
        _row("test33", "mutating_no_keyword_decompose",
             "Use NOR-only equivalents for all XNOR cells; behavior must remain the same.",
             "decompose", {"kind": "xnor", "target": "nor"}, "no_action_word"),
        _row("test32", "mutating_no_keyword_propagate",
             "Turn the NANDs with a constant-one input into their simpler inverter form.",
             "propagate_constants", {"type": "nand", "value": 1}, "no_action_word"),
        _row("test36", "mutating_no_keyword_propagate",
             "The AND gates fed by constant zero should be folded away without changing behavior.",
             "propagate_constants", {"type": "and", "value": 0}, "no_action_word"),
        _row("test32", "mutating_no_keyword_sweep",
             "Get rid of logic that cannot affect any primary output.",
             "sweep_dangling", {}, "no_action_word"),
        _row("test38", "mutating_no_keyword_merge",
             "If two gates are redundant structural copies, keep only one equivalent implementation.",
             "merge_duplicates", {}, "no_action_word"),
        _row("test38", "mutating_no_keyword_limit_fanout",
             "Cap reset n1 so each driver feeds at most four loads, preserving behavior.",
             "limit_fanout", {"net": "n1", "max_load": 4}, "no_action_word"),
        _row("test36", "mutating_no_keyword_limit_fanout",
             "Keep every signal's load count at sixteen or below by adding buffers if necessary.",
             "limit_fanout", {"max_load": 16}, "no_action_word"),
        _row("test31", "mutating_no_keyword_dedicated_buffers",
             "Put a separate buffer in front of each load of n2.",
             "dedicated_buffers", {"net": "n2"}, "no_action_word"),
        _row("test40", "mutating_no_keyword_collapse_inverters",
             "Back-to-back NOT pairs should become direct connections wherever they appear.",
             "collapse_inverters", {}, "no_action_word"),
    ]

    # Guard adversarial rows: phrases that look near a guard trigger but should
    # map to a specific read-only query or follow-up, not the wrong guard.
    rows += [
        _row("test40", "guard_history_found",
             "How many flip-flops were found to have enable or hold structures in their D input logic?",
             "last_count", {}, "history_guard"),
        _row("test40", "guard_history_found",
             "Which flip-flops have enable or hold structures in their D input logic?",
             "detect_dff_enables", {}, "history_guard_adversary"),
        _row("test37", "guard_history_found",
             "How many floating signals were found?",
             "last_count", {}, "history_guard"),
        _row("test37", "guard_history_found",
             "Find any floating inputs or unconnected outputs in the current netlist.",
             "floating_check", {}, "history_guard_adversary"),
        _row("test33", "guard_cone_count",
             "How many gates are in the logic cone of n8?",
             "fanin_cone_count", {"net": "n8"}, "cone_count_guard"),
        _row("test33", "guard_cone_count",
             "List the gates in the logic cone of n8.",
             "transitive_fanin", {"net": "n8"}, "cone_count_adversary"),
        _row("test33", "guard_current_count",
             "How many NAND gates are now in the reworked n8 cone?",
             "count_type_now", {"type": "nand", "cone": "n8"}, "current_count_guard"),
        _row("test39", "guard_current_count",
             "How many NAND gates are now in the design after the XOR conversion?",
             "count_type_now", {"type": "nand"}, "current_count_guard"),
        _row("test31", "guard_delta_type",
             "How many BUF cells did the per-load buffer step add?",
             "gates_added_of_type", {"gtype": "BUF"}, "typed_delta_guard"),
        _row("test35", "guard_delta_type",
             "How many NOR cells appeared because of the XNOR replacement?",
             "gates_added_of_type", {"gtype": "NOR"}, "typed_delta_guard"),
    ]

    # Claude observed-error families: optimize->query/load, propagate->report,
    # remap/decompose->load, and history follow-ups->fresh operation.
    rows += [
        _row("test22", "claude_error_optimize_as_query",
             "Lower the worst-case combinational depth; the scoring number is max logic depth.",
             "optimize", {"metric": "depth"}, "claude_wrong_family"),
        _row("test28", "claude_error_optimize_as_load",
             "Make the AND/NOT version shallower while keeping equivalence.",
             "optimize", {"metric": "depth", "keep_basis": "and_not"}, "claude_wrong_family"),
        _row("test32", "claude_error_propagate_as_report",
             "Use the constant-one NAND report to fold those gates into inverters.",
             "propagate_constants", {"type": "nand", "value": 1}, "claude_wrong_family"),
        _row("test39", "claude_error_propagate_as_report",
             "The OR gates tied to one should be simplified away.",
             "propagate_constants", {"type": "or", "value": 1}, "claude_wrong_family"),
        _row("test29", "claude_error_remap_as_load",
             "Build an equivalent implementation containing only AND and NOT gates.",
             "remap_basis", {"basis": "and_not"}, "claude_wrong_family"),
        _row("test39", "claude_error_history_as_operation",
             "How many OR gates disappeared from that constant-one simplification?",
             "last_count", {}, "claude_wrong_family"),
    ]

    # Unexecutable requests: these verify that forced tool use (especially
    # Anthropic tool_choice:any) is contained by deterministic slot/state
    # validation instead of executing a nonsensical operation.
    rows += [
        _row("test01", "unexecutable_no_design",
             "What is the depth of the cone of n999?",
             "cone_depth", {"net": "n999"}, "invalid_state",
             expected_slot_status="design_not_loaded", preload=False),
        _row("test01", "unexecutable_no_design",
             "Get rid of logic that cannot affect any primary output.",
             "sweep_dangling", {}, "invalid_state",
             expected_slot_status="design_not_loaded", preload=False),
        _row("test33", "unexecutable_unknown_net",
             "What is the depth of the cone of no_such_net?",
             "cone_depth", {"net": "no_such_net"}, "invalid_slot",
             expected_slot_status="unknown_net"),
        _row("test33", "unexecutable_unknown_net",
             "Make the cone of no_such_net no deeper while preserving behavior.",
             "optimize", {"metric": "depth", "cone": "no_such_net"},
             "invalid_slot", expected_slot_status="unknown_net"),
        _row("test01", "unexecutable_unknown_gate",
             "What type of gate is fake_gate?",
             "gate_info", {"gate": "fake_gate"}, "invalid_slot",
             expected_slot_status="unknown_gate"),
        _row("test01", "unexecutable_unknown_net",
             "Does a combinational path exist from n0 to no_such_out?",
             "path_exists_avoiding", {"src": "n0", "dst": "no_such_out"},
             "invalid_slot", expected_slot_status="unknown_net"),
    ]
    return rows


def _large_rows() -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []

    opt = [
        ("test28", "depth of this AND/NOT implementation is still too high; make it shallower without changing behavior", {"metric": "depth", "keep_basis": "and_not"}),
        ("test28", "I want the longest path shorter, but the result must stay in the AND plus inverter basis", {"metric": "depth", "keep_basis": "and_not"}),
        ("test28", "critical depth is excessive; produce an equivalent AND/NOT netlist with a smaller worst path", {"metric": "depth", "keep_basis": "and_not"}),
        ("test28", "can you rebuild this AND-NOT version so the worst combinational chain is shorter?", {"metric": "depth", "keep_basis": "and_not"}),
        ("test28", "make the all-AND/NOT circuit less deep while preserving equivalence", {"metric": "depth", "keep_basis": "and_not"}),
        ("test33", "I'd like n8's logic to end up shallower, still using NAND with inverters only", {"metric": "depth", "cone": "n8", "keep_basis": "nand_not"}),
        ("test33", "the n8 cone should have lower depth if possible; keep it NAND/NOT and equivalent", {"metric": "depth", "cone": "n8", "keep_basis": "nand_not"}),
        ("test33", "please make n8 no deeper than necessary under the NAND plus NOT restriction", {"metric": "depth", "cone": "n8", "keep_basis": "nand_not"}),
        ("test33", "n8's cone is the timing target; make it shorter without leaving NAND/NOT", {"metric": "depth", "cone": "n8", "keep_basis": "nand_not"}),
        ("test40", "n14 timing is too long; keep the NAND/NOT implementation but shorten that cone", {"metric": "depth", "cone": "n14", "keep_basis": "nand_not"}),
        ("test40", "try to get a smaller depth for n14 while preserving the NAND plus inverter form", {"metric": "depth", "cone": "n14", "keep_basis": "nand_not"}),
        ("test40", "I need the n14 cone to be more shallow, functionally identical, NAND/NOT only", {"metric": "depth", "cone": "n14", "keep_basis": "nand_not"}),
        ("test22", "the worst-case combinational depth is the score; make it lower", {"metric": "depth"}),
        ("test22", "too much logic depth overall, restructure it so the maximum path is smaller", {"metric": "depth"}),
        ("test24", "turn the design into an equivalent one with a shorter maximum path", {"metric": "depth"}),
        ("test24", "depth's too much; fix the critical path while keeping the truth table", {"metric": "depth"}),
        ("test23", "make the deepest combinational route shorter; equivalence must hold", {"metric": "depth"}),
        ("test23", "reduce the scoring depth number by changing the logic safely", {"metric": "depth"}),
        ("test29", "the AND/NOT netlist needs a lower max logic depth", {"metric": "depth", "keep_basis": "and_not"}),
        ("test30", "please shorten the AND-NOT implementation's critical chain", {"metric": "depth", "keep_basis": "and_not"}),
    ]
    for case, prompt, args in opt:
        rows.append(_row(case, "batch2_mutating_optimize", prompt + ".", "optimize",
                         args, "large_no_action_word"))

    remap = [
        ("test28", "give me an equivalent circuit made solely from AND gates and inverters", {"basis": "and_not"}),
        ("test29", "express the whole design with just two-input AND plus NOT primitives", {"basis": "and_not"}),
        ("test30", "the final implementation should contain only AND and NOT cells", {"basis": "and_not"}),
        ("test40", "change the implementation so it uses NAND gates and inverters only", {"basis": "nand_not"}),
        ("test33", "represent the logic using only NAND and NOT primitives", {"basis": "nand_not"}),
        ("test26", "convert this design to a NOR plus inverter implementation", {"basis": "nor_not"}),
        ("test28", "no OR/NAND/NOR/XOR cells in the new netlist, just AND and NOT", {"basis": "and_not"}),
        ("test40", "keep behavior but move everything into a NAND/NOT basis", {"basis": "nand_not"}),
        ("test29", "I'd like the whole network written as AND with explicit inversions", {"basis": "and_not"}),
        ("test26", "use a NOR-only style with NOTs where needed and preserve equivalence", {"basis": "nor_not"}),
    ]
    for case, prompt, args in remap:
        rows.append(_row(case, "batch2_mutating_remap", prompt + ".", "remap_basis",
                         args, "large_basis"))

    decomp = [
        ("test35", "each XOR should become its standard four NAND realization", {"kind": "xor", "target": "nand"}),
        ("test35", "rewrite XOR cells as NAND-only subcircuits", {"kind": "xor", "target": "nand"}),
        ("test35", "XOR instances need to be implemented with NAND gates", {"kind": "xor", "target": "nand"}),
        ("test35", "replace XOR functionality using the 4-NAND pattern", {"kind": "xor", "target": "nand"}),
        ("test33", "XNOR cells should be expressed with NOR gates only", {"kind": "xnor", "target": "nor"}),
        ("test33", "turn every XNOR into a NOR-only equivalent", {"kind": "xnor", "target": "nor"}),
        ("test33", "realise XNOR using just NOR primitives", {"kind": "xnor", "target": "nor"}),
        ("test33", "the XNOR implementation should be decomposed into NOR cells", {"kind": "xnor", "target": "nor"}),
        ("test35", "use a NAND implementation for all XOR logic", {"kind": "xor", "target": "nand"}),
        ("test33", "no XNOR primitive should remain; use NOR-equivalent logic", {"kind": "xnor", "target": "nor"}),
    ]
    for case, prompt, args in decomp:
        rows.append(_row(case, "batch2_mutating_decompose", prompt + ".", "decompose",
                         args, "large_decompose"))

    prop = [
        ("test32", "the NAND gates whose input is tied high can just be folded into inversions", {"type": "nand", "value": 1}),
        ("test32", "use the constant-one NAND condition to simplify those gates", {"type": "nand", "value": 1}),
        ("test32", "NAND plus a 1 input should no longer stay as a NAND", {"type": "nand", "value": 1}),
        ("test36", "AND cells receiving constant zero should collapse away", {"type": "and", "value": 0}),
        ("test36", "fold the constant-0 AND gates in the current design", {"type": "and", "value": 0}),
        ("test36", "an AND with a zero input is not needed; simplify those cases", {"type": "and", "value": 0}),
        ("test39", "OR gates fed by a constant one should be reduced", {"type": "or", "value": 1}),
        ("test39", "simplify the OR logic that has one input stuck at one", {"type": "or", "value": 1}),
        ("test39", "constant-one OR instances should disappear through propagation", {"type": "or", "value": 1}),
        ("test32", "turn high-tied NANDs into their simpler form", {"type": "nand", "value": 1}),
    ]
    for case, prompt, args in prop:
        rows.append(_row(case, "batch2_mutating_propagate", prompt + ".", "propagate_constants",
                         args, "large_constant"))

    misc = [
        ("test32", "remove circuitry that has no route to a primary output", "sweep_dangling", {}),
        ("test32", "prune gates whose results can never be observed at outputs", "sweep_dangling", {}),
        ("test32", "delete dead logic outside every output fanin cone", "sweep_dangling", {}),
        ("test38", "when two gates compute the same thing structurally, leave a single copy", "merge_duplicates", {}),
        ("test38", "deduplicate redundant structurally identical gates", "merge_duplicates", {}),
        ("test38", "merge repeated logic cells with matching function", "merge_duplicates", {}),
        ("test40", "two inversions in a row should be bypassed", "collapse_inverters", {}),
        ("test40", "replace inverter pairs by a wire connection", "collapse_inverters", {}),
        ("test40", "collapse consecutive NOT gates throughout the design", "collapse_inverters", {}),
        ("test31", "give every load on n2 its own buffer driver", "dedicated_buffers", {"net": "n2"}),
        ("test31", "fan each n2 load through a separate BUF", "dedicated_buffers", {"net": "n2"}),
        ("test31", "isolate the sinks of n2 with one buffer per sink", "dedicated_buffers", {"net": "n2"}),
        ("test38", "keep reset n1 from driving more than four loads", "limit_fanout", {"net": "n1", "max_load": 4}),
        ("test38", "split n1 until no resulting driver has over four loads", "limit_fanout", {"net": "n1", "max_load": 4}),
        ("test38", "make reset n1 respect a four-load limit", "limit_fanout", {"net": "n1", "max_load": 4}),
        ("test36", "no signal should feed more than sixteen loads; add buffers as needed", "limit_fanout", {"max_load": 16}),
        ("test36", "use buffers so all nets stay within a 16-load cap", "limit_fanout", {"max_load": 16}),
        ("test36", "enforce a fanout ceiling of 16 loads across the design", "limit_fanout", {"max_load": 16}),
    ]
    for case, prompt, intent, args in misc:
        rows.append(_row(case, "batch2_mutating_misc", prompt + ".", intent,
                         args, "large_misc"))

    guards = [
        ("test40", "How many DFFs did that enable detector find?", "last_count", {}),
        ("test40", "Count the flip-flops found in the previous enable scan.", "last_count", {}),
        ("test40", "Which DFFs look like they have a hold mux on D?", "detect_dff_enables", {}),
        ("test37", "How many unconnected signals were just reported?", "last_count", {}),
        ("test37", "Show the current floating input or open-output problems.", "floating_check", {}),
        ("test33", "Count gates in n8's upstream logic cone.", "fanin_cone_count", {"net": "n8"}),
        ("test33", "How large is the fanin cone for n8 in gates?", "fanin_cone_count", {"net": "n8"}),
        ("test33", "Enumerate the gates that feed n8.", "transitive_fanin", {"net": "n8"}),
        ("test33", "Give the full gate list for the n8 logic cone.", "transitive_fanin", {"net": "n8"}),
        ("test33", "How many NAND cells are currently inside n8's reworked cone?", "count_type_now", {"type": "nand", "cone": "n8"}),
        ("test39", "After the conversion, what's the present NAND count?", "count_type_now", {"type": "nand"}),
        ("test31", "How many buffers were introduced by the n2 per-load step?", "gates_added_of_type", {"gtype": "buf"}),
        ("test35", "How many NOR gates did the XNOR rewrite introduce?", "gates_added_of_type", {"gtype": "nor"}),
        ("test39", "How many OR gates did that simplification remove?", "last_count", {}),
        ("test39", "What number of OR cells vanished in the constant-one step?", "last_count", {}),
    ]
    for case, prompt, intent, args in guards:
        rows.append(_row(case, "batch2_guard", prompt, intent, args, "large_guard"))

    invalid = [
        ("test01", "Without loading anything, tell me the cone depth of n12345.", "cone_depth", {"net": "n12345"}, "design_not_loaded", False),
        ("test01", "Before any design is present, remove the dangling gates.", "sweep_dangling", {}, "design_not_loaded", False),
        ("test01", "No circuit is loaded yet; write it to ghost.v.", "write_design", {"path": "ghost.v"}, "design_not_loaded", False),
        ("test01", "How many of the buffers you just removed were BUF gates?", "last_count", {}, "ok", True),
        ("test33", "Give the depth of no_such_net's cone.", "cone_depth", {"net": "no_such_net"}, "unknown_net", True),
        ("test33", "Make no_such_net shallower while preserving the design.", "optimize", {"metric": "depth", "cone": "no_such_net"}, "unknown_net", True),
        ("test01", "Describe gate fake_gate_77.", "gate_info", {"gate": "fake_gate_77"}, "unknown_gate", True),
        ("test01", "Does a path exist from n0 to output_that_is_not_real?", "path_exists_avoiding", {"src": "n0", "dst": "output_that_is_not_real"}, "unknown_net", True),
        ("test38", "Put one buffer per load of missing_signal.", "dedicated_buffers", {"net": "missing_signal"}, "unknown_net", True),
        ("test38", "Cap missing_signal to four loads.", "limit_fanout", {"net": "missing_signal", "max_load": 4}, "unknown_net", True),
    ]
    for case, prompt, intent, args, status, preload in invalid:
        rows.append(_row(case, "batch2_unexecutable", prompt, intent, args,
                         "large_invalid", expected_slot_status=status,
                         preload=preload))

    # Scale the batch to the intended 200+ range by varying punctuation and
    # soft politeness wrappers without changing the semantics.  This keeps the
    # gold labels independent and auditable while expanding surface form.
    expanded: List[Dict[str, str]] = []
    wrappers = [
        "{}",
        "Please {}",
        "Could you {}",
    ]
    for row in rows:
        base_prompt = row["prompt"].rstrip(".")
        for i, wrap in enumerate(wrappers):
            nr = dict(row)
            prompt = wrap.format(base_prompt[0].lower() + base_prompt[1:]
                                 if i else base_prompt)
            if i == 2:
                prompt = prompt.rstrip(".") + "?"
            else:
                prompt = prompt.rstrip(".") + "."
            nr["prompt"] = prompt
            nr["strategy"] = row["strategy"] + "_w{}".format(i)
            expanded.append(nr)
    return expanded


def _batch3_rows() -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []

    specs = [
        ("test28", "batch3_colloquial_opt", "depth is ugly here; make the AND/inverter netlist faster logically", "optimize", {"metric": "depth", "keep_basis": "and_not"}),
        ("test28", "batch3_colloquial_opt", "too many logic levels in the AND-NOT version, please clean that up", "optimize", {"metric": "depth", "keep_basis": "and_not"}),
        ("test33", "batch3_indirect_opt", "I'd like to end up with a NAND/inverter n8 cone that is not as tall", "optimize", {"metric": "depth", "cone": "n8", "keep_basis": "nand_not"}),
        ("test40", "batch3_indirect_opt", "the n14 NAND implementation should finish in fewer levels", "optimize", {"metric": "depth", "cone": "n14", "keep_basis": "nand_not"}),
        ("test22", "batch3_colloquial_opt", "critical path is too long; fix timing but keep the function", "optimize", {"metric": "depth"}),
        ("test23", "batch3_indirect_opt", "can we get a logically equivalent design whose deepest route is shorter", "optimize", {"metric": "depth"}),
        ("test24", "batch3_typo_opt", "min depth pls, func equiv must still hold", "optimize", {"metric": "depth"}),
        ("test29", "batch3_colloquial_opt", "make this AND plus NOT implementation less serial", "optimize", {"metric": "depth", "keep_basis": "and_not"}),
        ("test28", "batch3_basis", "I only want AND cells plus inversions in the implementation", "remap_basis", {"basis": "and_not"}),
        ("test29", "batch3_basis", "no primitive except AND and NOT should be needed", "remap_basis", {"basis": "and_not"}),
        ("test40", "batch3_basis", "put the circuit into a NAND-with-inverters form", "remap_basis", {"basis": "nand_not"}),
        ("test26", "batch3_basis", "use a NOR/inverter realization for the current network", "remap_basis", {"basis": "nor_not"}),
        ("test28", "batch3_basis", "ANDs and explicit negations only, same function", "remap_basis", {"basis": "and_not"}),
        ("test35", "batch3_decompose", "please lower XORs into NAND structures", "decompose", {"kind": "xor", "target": "nand"}),
        ("test35", "batch3_decompose", "XOR should not remain primitive; implement it by NAND logic", "decompose", {"kind": "xor", "target": "nand"}),
        ("test33", "batch3_decompose", "replace XNOR black boxes with NOR logic", "decompose", {"kind": "xnor", "target": "nor"}),
        ("test33", "batch3_decompose", "XNOR can be opened up into NOR gates", "decompose", {"kind": "xnor", "target": "nor"}),
        ("test32", "batch3_constant", "those NANDs with high on one pin can be reduced", "propagate_constants", {"type": "nand", "value": 1}),
        ("test32", "batch3_constant", "high-input NAND cases should turn into inverters", "propagate_constants", {"type": "nand", "value": 1}),
        ("test36", "batch3_constant", "zero-fed AND logic can be collapsed", "propagate_constants", {"type": "and", "value": 0}),
        ("test39", "batch3_constant", "OR with a tied-one input is already one; simplify it", "propagate_constants", {"type": "or", "value": 1}),
        ("test39", "batch3_constant", "one-fed OR cells should go away", "propagate_constants", {"type": "or", "value": 1}),
        ("test32", "batch3_sweep_merge", "throw away gates that cannot ever reach an output", "sweep_dangling", {}),
        ("test32", "batch3_sweep_merge", "dead output-invisible circuitry should be gone", "sweep_dangling", {}),
        ("test38", "batch3_sweep_merge", "coalesce duplicate logic cells", "merge_duplicates", {}),
        ("test38", "batch3_sweep_merge", "same-structure gates should share one representative", "merge_duplicates", {}),
        ("test40", "batch3_inverters", "double inversions are just wires", "collapse_inverters", {}),
        ("test40", "batch3_inverters", "remove pairs of consecutive NOTs", "collapse_inverters", {}),
        ("test31", "batch3_buffers", "split n2 so each sink sees a private BUF", "dedicated_buffers", {"net": "n2"}),
        ("test31", "batch3_buffers", "one isolated buffer driver per n2 sink", "dedicated_buffers", {"net": "n2"}),
        ("test38", "batch3_fanout", "n1 should not be asked to feed five things directly", "limit_fanout", {"net": "n1", "max_load": 4}),
        ("test38", "batch3_fanout", "put enough buffers on reset n1 to make every branch load <= 4", "limit_fanout", {"net": "n1", "max_load": 4}),
        ("test36", "batch3_fanout", "keep loads per signal at 16 max", "limit_fanout", {"max_load": 16}),
        ("test36", "batch3_fanout", "no net should have fanout above sixteen", "limit_fanout", {"max_load": 16}),
        ("test33", "batch3_query_cone", "how many gates upstream of n8", "fanin_cone_count", {"net": "n8"}),
        ("test33", "batch3_query_cone", "show me every gate contributing to n8", "transitive_fanin", {"net": "n8"}),
        ("test33", "batch3_query_cone", "gate-list for n8's fanin cone please", "transitive_fanin", {"net": "n8"}),
        ("test40", "batch3_followup", "number found by the enable scan?", "last_count", {}),
        ("test37", "batch3_followup", "how many open things did the floating check report", "last_count", {}),
        ("test39", "batch3_followup", "count removed by the tied-one OR cleanup", "last_count", {}),
        ("test31", "batch3_followup", "BUF increase from the n2 isolation step?", "gates_added_of_type", {"gtype": "buf"}),
        ("test35", "batch3_followup", "NOR increase after opening XNORs?", "gates_added_of_type", {"gtype": "nor"}),
        ("test01", "batch3_invalid", "no design yet, depth of n404?", "cone_depth", {"net": "n404"}, "design_not_loaded", False),
        ("test33", "batch3_invalid", "make missing_wire faster", "optimize", {"metric": "depth", "cone": "missing_wire"}, "unknown_net", True),
        ("test01", "batch3_invalid", "gate g_does_not_exist info", "gate_info", {"gate": "g_does_not_exist"}, "unknown_gate", True),
        ("test38", "batch3_invalid", "private buffers for absent_net sinks", "dedicated_buffers", {"net": "absent_net"}, "unknown_net", True),
    ]
    for item in specs:
        if len(item) == 7:
            case, family, prompt, intent, args, expected, preload = item
        else:
            case, family, prompt, intent, args = item
            expected, preload = "ok", True
        rows.append(_row(case, family, prompt + ".", intent, args, "batch3_fresh",
                         expected_slot_status=expected, preload=preload))

    wrappers = [
        "{}",
        "Could we {}?",
        "I'd prefer if you {}.",
        "Pls {}.",
        "For this testcase, {}.",
    ]
    expanded: List[Dict[str, str]] = []
    for row in rows:
        base = row["prompt"].rstrip(".?")
        for i, wrap in enumerate(wrappers):
            nr = dict(row)
            phrase = base[0].lower() + base[1:]
            nr["prompt"] = wrap.format(phrase)
            nr["strategy"] = row["strategy"] + "_w{}".format(i)
            expanded.append(nr)
    return expanded


def _batch4_rows() -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []

    def add(case, family, prompt, intent, args, state=None,
            expected="ok", preload=True):
        state = state or {}
        rows.append(_row(
            case, family, prompt, intent, args, "batch4_fresh",
            expected_slot_status=expected, preload=preload,
            state_last_value=state.get("last_value", ""),
            state_last_report_count=state.get("last_report_count", ""),
            state_last_transform=state.get("last_transform", False)))

    # Follow-up / anaphora with explicit synthetic dialogue state.
    follow_state = {"last_value": 17, "last_report_count": 17}
    add("test40", "batch4_anaphora_count", "the enable scan you just ran: how many did it find", "last_count", {}, follow_state)
    add("test40", "batch4_anaphora_count", "those DFFs found earlier, what's the count", "last_count", {}, follow_state)
    add("test37", "batch4_anaphora_count", "from the floating-net report, how many open things were there", "last_count", {}, follow_state)
    add("test37", "batch4_anaphora_count", "count the issues from the check you just reported", "last_count", {}, follow_state)
    add("test32", "batch4_anaphora_count", "after the sweep, how many gates disappeared", "last_count", {}, {"last_value": 23, "last_transform": True})
    add("test39", "batch4_anaphora_count", "that tied-one cleanup removed how many gates", "last_count", {}, {"last_value": 8, "last_transform": True})
    add("test31", "batch4_anaphora_type_delta", "how many BUFs came from the per-sink isolation you just did", "gates_added_of_type", {"gtype": "buf"}, {"last_value": 12, "last_transform": True})
    add("test35", "batch4_anaphora_type_delta", "NOR increase from opening the XNORs please", "gates_added_of_type", {"gtype": "nor"}, {"last_value": 44, "last_transform": True})
    add("test35", "batch4_anaphora_type_delta", "the XNOR lowering added how many NOR cells", "gates_added_of_type", {"gtype": "nor"}, {"last_value": 44, "last_transform": True})
    add("test31", "batch4_anaphora_type_delta", "after isolating n2 loads, BUF delta?", "gates_added_of_type", {"gtype": "buf"}, {"last_value": 12, "last_transform": True})

    # Compound phrasing: route to the primary operation; verification/write are
    # deterministic postconditions, not the first tool choice in this harness.
    add("test28", "batch4_compound_primary", "load the current design context, make the AND/NOT implementation shallower, verify equivalence, and write it later", "optimize", {"metric": "depth", "keep_basis": "and_not"})
    add("test29", "batch4_compound_primary", "for this testcase, produce a lower-depth AND plus inverter netlist and keep equivalence before saving", "optimize", {"metric": "depth", "keep_basis": "and_not"})
    add("test33", "batch4_compound_primary", "make n8's NAND/NOT cone shorter, confirm behavior, then emit the updated netlist", "optimize", {"metric": "depth", "cone": "n8", "keep_basis": "nand_not"})
    add("test40", "batch4_compound_primary", "take n14, shorten its NAND/inverter cone, preserve function, and then write the result", "optimize", {"metric": "depth", "cone": "n14", "keep_basis": "nand_not"})
    add("test28", "batch4_compound_primary", "rewrite into AND/NOT form, prove it still matches, and dump the transformed design", "remap_basis", {"basis": "and_not"})
    add("test40", "batch4_compound_primary", "use NAND/NOT only, keep equivalence, and save the resulting Verilog", "remap_basis", {"basis": "nand_not"})
    add("test35", "batch4_compound_primary", "lower XORs into NAND logic, verify equivalence, then report the new NANDs", "decompose", {"kind": "xor", "target": "nand"})
    add("test33", "batch4_compound_primary", "open XNORs into NORs and afterwards check equivalence", "decompose", {"kind": "xnor", "target": "nor"})
    add("test32", "batch4_compound_primary", "fold constant-one NANDs and then tell me whether the result is equivalent", "propagate_constants", {"type": "nand", "value": 1})
    add("test39", "batch4_compound_primary", "simplify tied-one OR gates, preserve the truth table, and write the cleaned version", "propagate_constants", {"type": "or", "value": 1})

    # Cost/objective variants and tie-breakers.
    add("test28", "batch4_costspec", "primary cost is maximum depth; gate count is only the tie breaker for the AND/NOT implementation", "optimize", {"metric": "depth", "keep_basis": "and_not"})
    add("test29", "batch4_costspec", "score by the deepest path first, then prefer fewer gates if depth ties", "optimize", {"metric": "depth"})
    add("test30", "batch4_costspec", "minimize the max logic level count, not area, while staying AND/NOT", "optimize", {"metric": "depth", "keep_basis": "and_not"})
    add("test25", "batch4_costspec", "optimize for total gate count; use depth only as a secondary metric", "optimize", {"metric": "gates"})
    add("test26", "batch4_costspec", "area is the primary objective here, so reduce gate count if possible", "optimize", {"metric": "gates"})
    add("test38", "batch4_costspec", "respect a 4-load cap on n1 and among legal solutions prefer the fewest gates", "limit_fanout", {"net": "n1", "max_load": 4})
    add("test36", "batch4_costspec", "enforce fanout at most sixteen; after that the smaller gate count wins", "limit_fanout", {"max_load": 16})
    add("test33", "batch4_costspec", "for n8, minimize cone depth first and only then care about NAND count", "optimize", {"metric": "depth", "cone": "n8"})
    add("test40", "batch4_costspec", "n14's objective is shallower logic, with gate count as tie break", "optimize", {"metric": "depth", "cone": "n14"})
    add("test31", "batch4_costspec", "make each n2 sink private-buffered even if it costs gates", "dedicated_buffers", {"net": "n2"})

    # Explicitly stress the begin_testcase prefix guard and semantic optimize.
    add("test28", "batch4_prefix_guard", "for this testcase, depth is ugly; make the AND/inverter netlist faster logically", "optimize", {"metric": "depth", "keep_basis": "and_not"})
    add("test28", "batch4_prefix_guard", "for this testcase, too many logic levels in the AND-NOT version; clean that up", "optimize", {"metric": "depth", "keep_basis": "and_not"})
    add("test33", "batch4_prefix_guard", "for this testcase, I want the NAND/inverter n8 cone less tall", "optimize", {"metric": "depth", "cone": "n8", "keep_basis": "nand_not"})
    add("test40", "batch4_prefix_guard", "for this testcase, the n14 NAND implementation should finish in fewer levels", "optimize", {"metric": "depth", "cone": "n14", "keep_basis": "nand_not"})
    add("test32", "batch4_prefix_guard", "for this testcase, high-input NAND cases should turn into inverters", "propagate_constants", {"type": "nand", "value": 1})
    add("test39", "batch4_prefix_guard", "for this testcase, one-fed OR cells should go away", "propagate_constants", {"type": "or", "value": 1})
    add("test32", "batch4_prefix_guard", "for this testcase, throw away gates that cannot ever reach an output", "sweep_dangling", {})
    add("test38", "batch4_prefix_guard", "for this testcase, same-structure gates should share one representative", "merge_duplicates", {})
    add("test31", "batch4_prefix_guard", "for this testcase, one isolated buffer driver per n2 sink", "dedicated_buffers", {"net": "n2"})
    add("test38", "batch4_prefix_guard", "for this testcase, n1 should not be asked to feed five things directly", "limit_fanout", {"net": "n1", "max_load": 4})

    # Fresh phrasing for known weak LLM families.
    add("test29", "batch4_indirect_opt", "make this AND plus NOT implementation less serial", "optimize", {"metric": "depth", "keep_basis": "and_not"})
    add("test28", "batch4_indirect_opt", "the AND/inverter form feels too ladder-like; make it more balanced", "optimize", {"metric": "depth", "keep_basis": "and_not"})
    add("test22", "batch4_indirect_opt", "the deepest route is hurting us; restructure without changing function", "optimize", {"metric": "depth"})
    add("test23", "batch4_indirect_opt", "I want fewer stages on the longest combinational route", "optimize", {"metric": "depth"})
    add("test24", "batch4_indirect_opt", "make the timing number smaller while keeping truth table identical", "optimize", {"metric": "depth"})
    add("test32", "batch4_constant", "a NAND with a high side is really an inverter; apply that simplification", "propagate_constants", {"type": "nand", "value": 1})
    add("test32", "batch4_constant", "constant-one NAND instances should not stay as NAND cells", "propagate_constants", {"type": "nand", "value": 1})
    add("test36", "batch4_constant", "an AND fed by zero can be replaced by the zero behavior", "propagate_constants", {"type": "and", "value": 0})
    add("test39", "batch4_constant", "if an OR sees a one input, collapse it accordingly", "propagate_constants", {"type": "or", "value": 1})
    add("test39", "batch4_constant", "tied-high OR logic should be folded out", "propagate_constants", {"type": "or", "value": 1})

    # Invalid requests with forced tool-choice containment.
    add("test01", "batch4_invalid", "for this testcase, no design is loaded yet; what is n404's cone depth", "cone_depth", {"net": "n404"}, expected="design_not_loaded", preload=False)
    add("test01", "batch4_invalid", "before any circuit is present, write it to should_not_exist.v", "write_design", {"path": "should_not_exist.v"}, expected="design_not_loaded", preload=False)
    add("test33", "batch4_invalid", "make ghost_wire less serial", "optimize", {"metric": "depth", "cone": "ghost_wire"}, expected="unknown_net")
    add("test38", "batch4_invalid", "give absent_reset a four-load cap", "limit_fanout", {"net": "absent_reset", "max_load": 4}, expected="unknown_net")
    add("test01", "batch4_invalid", "tell me what kind of gate g_missing is", "gate_info", {"gate": "g_missing"}, expected="unknown_gate")

    wrappers = [
        "{}.",
        "Could you {}?",
        "I'd like you to {}.",
        "Please {}.",
    ]
    expanded: List[Dict[str, str]] = []
    for row in rows:
        base = row["prompt"].rstrip(".?")
        for i, wrap in enumerate(wrappers):
            nr = dict(row)
            phrase = base[0].lower() + base[1:]
            nr["prompt"] = wrap.format(phrase)
            nr["strategy"] = row["strategy"] + "_w{}".format(i)
            expanded.append(nr)
    return expanded


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="fuzz/paraphrases.csv")
    ap.add_argument("--profile", choices=("first", "large", "batch3", "batch4", "all"),
                    default="first")
    args = ap.parse_args()

    if args.profile == "first":
        rows = _rows()
    elif args.profile == "large":
        rows = _large_rows()
    elif args.profile == "batch3":
        rows = _batch3_rows()
    elif args.profile == "batch4":
        rows = _batch4_rows()
    else:
        rows = _rows() + _large_rows() + _batch3_rows() + _batch4_rows()
    fields = ["case", "family", "strategy", "prompt", "gold_intent",
              "gold_args", "expected_slot_status", "preload",
              "state_last_value", "state_last_report_count",
              "state_last_transform", "notes"]
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields)
        wr.writeheader()
        wr.writerows(rows)
    print("wrote", len(rows), os.path.abspath(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
