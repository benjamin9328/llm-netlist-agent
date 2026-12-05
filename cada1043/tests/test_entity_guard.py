#!/usr/bin/env python3
"""Regression tests for pre-dispatch entity argument validation/repair."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import entity_guard  # noqa: E402
import router  # noqa: E402
import tools  # noqa: E402
from agent import Agent  # noqa: E402
from mock_llm import MockLLM  # noqa: E402
from netlist import Design, Gate  # noqa: E402


def _scalar(names):
    return {name: (None, None) for name in names}


def _add(design, kind, name, out, fanin):
    gate = Gate(kind, name)
    gate.out = out
    gate.fanin = list(fanin)
    design.gates[name] = gate


def _design():
    design = Design()
    design.inputs = _scalar(["a", "b"])
    design.outputs = _scalar(["n3", "n4"])
    design.wires = _scalar(["n1", "n2"])
    _add(design, "and", "g0", "n1", ["a", "b"])
    _add(design, "not", "g1", "n2", ["n1"])
    _add(design, "buf", "g2", "n3", ["n2"])
    _add(design, "buf", "g3", "n4", ["n1"])
    design.rebuild_index()
    return design


def main():
    failures = []

    def check(label, condition, detail=""):
        print("[{}] {}{}".format("PASS" if condition else "FAIL", label,
                                 " -- " + detail if detail else ""))
        if not condition:
            failures.append(label)

    ctx = tools.Context()
    ctx.design = _design()

    repaired = entity_guard.validate_or_repair(
        "Compute the maximum logic depth of the fanin cone of output n3.",
        "cone_depth", {"net": "the"}, ctx)
    check("single valid net mention repairs bad router arg",
          repaired == {"net": "n3"}, repr(repaired))

    repaired = entity_guard.validate_or_repair(
        "Compute the combinational depth from input a to output n4.",
        "depth_between", {"src": "the", "dst": "output"}, ctx)
    check("ordered from-to phrase repairs two net args",
          repaired == {"src": "a", "dst": "n4"}, repr(repaired))

    try:
        entity_guard.validate_or_repair(
            "Compare the cones of n3 and n4.", "cone_depth", {"net": "the"}, ctx)
        ambiguous = False
    except entity_guard.RepairNeeded:
        ambiguous = True
    check("ambiguous valid mentions do not guess", ambiguous)

    llm = MockLLM({
        "A deterministic router selected": (
            "text", '{"tool":"cone_depth","args":{"net":"n4"}}')
    })
    ag = Agent(ctx, llm=llm, mode="router_first")
    repaired = ag._validate_or_repair_entities(
        "Compare the cones of n3 and n4.", "cone_depth", {"net": "the"})
    check("selective LLM repair resolves ambiguous invalid entity",
          repaired == {"net": "n4"} and llm.calls, repr(repaired))

    wrong_tool_llm = MockLLM({
        "A deterministic router selected": (
            "text", '{"tool":"fanin_cone_count","args":{"net":"n4"}}')
    })
    wrong_tool_ag = Agent(ctx, llm=wrong_tool_llm, mode="router_first")
    try:
        wrong_tool_ag._validate_or_repair_entities(
            "Compare the cones of n3 and n4.", "cone_depth", {"net": "the"})
        blocked = False
    except tools.ToolError:
        blocked = True
    check("LLM repair cannot change the selected tool",
          blocked and len(wrong_tool_llm.calls) == 1)

    ghost_llm = MockLLM({
        "A deterministic router selected": (
            "text", '{"tool":"cone_depth","args":{"net":"ghost"}}')
    })
    ghost_ag = Agent(ctx, llm=ghost_llm, mode="router_first")
    try:
        ghost_ag._validate_or_repair_entities(
            "Compare the cones of n3 and n4.", "cone_depth", {"net": "the"})
        blocked = False
    except tools.ToolError:
        blocked = True
    check("LLM repair cannot introduce an unknown entity", blocked)

    valid_arg_llm = MockLLM({
        "A deterministic router selected": (
            "text", '{"tool":"depth_between","args":{"src":"b","dst":"n4"}}')
    })
    valid_arg_ag = Agent(ctx, llm=valid_arg_llm, mode="router_first")
    repaired = valid_arg_ag._validate_or_repair_entities(
        "Compute depth from a to n4.", "depth_between",
        {"src": "a", "dst": "the"})
    check("LLM repair cannot alter already-valid args",
          repaired == {"src": "a", "dst": "n4"}, repr(repaired))

    hallucinated_llm = MockLLM({
        "A deterministic router selected": (
            "text", '{"tool":"cone_depth","args":{"net":"n3"}}')
    })
    hallucinated_ag = Agent(ctx, llm=hallucinated_llm, mode="router_first")
    try:
        hallucinated_ag._validate_or_repair_entities(
            "Compute the depth of that cone.", "cone_depth", {"net": "that"})
        blocked = False
    except tools.ToolError:
        blocked = True
    check("LLM repair must use an entity mentioned in the request", blocked)

    router_only_llm = MockLLM({
        "A deterministic router selected": (
            "text", '{"tool":"cone_depth","args":{"net":"n4"}}')
    })
    router_only_ag = Agent(ctx, llm=router_only_llm, mode="router_only")
    try:
        router_only_ag._validate_or_repair_entities(
            "Compare the cones of n3 and n4.", "cone_depth", {"net": "the"})
        blocked = False
    except tools.ToolError:
        blocked = True
    check("router_only mode never calls LLM repair",
          blocked and len(router_only_llm.calls) == 0)

    rename_args = entity_guard.validate_or_repair(
        "Rename wire n1 to renamed_sig. Ensure functional equivalence is preserved.",
        "rename_net", {"old": "n1", "new": "renamed_sig"}, ctx)
    check("rename target without digits is accepted as a new identifier",
          rename_args == {"old": "n1", "new": "renamed_sig"}, repr(rename_args))

    tools.dispatch("rename_net", rename_args, ctx)
    readonly_args = entity_guard.validate_or_repair(
        "Which gates are connected to net renamed_sig?",
        "gates_connected_to_net", {"net": "renamed_sig"}, ctx)
    check("renamed no-number signal is accepted after mutation",
          readonly_args == {"net": "renamed_sig"}, repr(readonly_args))

    original_route_with_confidence = router.route_with_confidence
    try:
        router.route_with_confidence = lambda _request: (
            ("cone_depth", {"net": "the"}), "strong")
        integration_ctx = tools.Context()
        integration_ctx.design = _design()
        integration_ag = Agent(integration_ctx, llm=None, mode="router_first")
        answer = integration_ag.handle(
            "Compute the maximum logic depth of the fanin cone of output n3.")
    finally:
        router.route_with_confidence = original_route_with_confidence
    check("Agent.handle integrates router decision repair before dispatch",
          "cone of n3" in answer and "gate levels" in answer, answer)

    if failures:
        print("\nFAILED:", ", ".join(failures))
        sys.exit(1)
    print("\nAll entity guard tests passed.")


if __name__ == "__main__":
    main()
