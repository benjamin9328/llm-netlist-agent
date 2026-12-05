#!/usr/bin/env python3
"""
test_agent_arbitration.py - offline checks for LLM/router disagreement policy.

These cases guard the two highest-risk disagreement classes:
  * weak LLMs sometimes downgrade explicit transforms to read-only queries;
  * follow-up count questions must never be turned into a mutation.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

from agent import Agent, SYSTEM_PROMPT  # noqa: E402
from mock_llm import MockLLM  # noqa: E402
import router  # noqa: E402
from tools import Context  # noqa: E402


class MissingArgsLLM:
    def __init__(self, correct_on_retry=False):
        self.calls = []
        self.correct_on_retry = correct_on_retry

    def available(self):
        return True

    def complete(self, system, user, schemas):
        self.calls.append(user)
        if self.correct_on_retry and len(self.calls) == 2:
            return ("tool", "rename_net", {"old": "a", "new": "b"})
        return ("tool", "rename_net", {})


def main():
    ag = Agent(Context(), llm=None, mode="router_only")
    failures = []

    prompt_terms = ("uses optimize", "read-only", "uses last_count",
                    "do not repeat the previous transformation")
    if not all(term in SYSTEM_PROMPT for term in prompt_terms):
        failures.append(("small-model-tool-distinctions", SYSTEM_PROMPT, "", {}))

    missing_llm = MissingArgsLLM()
    missing_agent = Agent(Context(), llm=missing_llm, mode="llm_first")
    missing_decision = missing_agent._ask_llm(
        "Please relabel the selected wire.")
    if missing_decision is not None or len(missing_llm.calls) != 2:
        failures.append(("repeated-missing-args-rejected", missing_decision,
                         len(missing_llm.calls), {}))

    corrected_llm = MissingArgsLLM(correct_on_retry=True)
    corrected_agent = Agent(Context(), llm=corrected_llm, mode="llm_first")
    corrected_decision = corrected_agent._ask_llm("Rename a to b.")
    if corrected_decision != ("rename_net", {"old": "a", "new": "b"}) \
            or len(corrected_llm.calls) != 2:
        failures.append(("corrected-required-args-accepted",
                         corrected_decision, len(corrected_llm.calls), {}))

    prompt = (
        "Minimize the critical path depth of the design, ensuring the netlist "
        "remains AND and NOT only. Make sure nothing changes functionally."
    )
    llm_readonly = ("max_depth_overall", {})
    router_mutating = ("optimize", {"objective": "depth", "basis": "and_not"})
    decision, source, meta = ag._arbitrate_llm_router(
        prompt, llm_readonly, router_mutating)
    if decision != router_mutating:
        failures.append(("explicit-mutation", decision, source, meta))
    if source != "router_mutation_confirmed_by_action":
        failures.append(("explicit-mutation-source", source, meta))

    noun_prompt = (
        "Perform depth optimization on the combinational logic while ensuring "
        "the cone of n11[0] continues to use only NAND and NOT gates."
    )
    llm_bad_readonly = ("load_design", {})
    decision, source, meta = ag._arbitrate_llm_router(
        noun_prompt, llm_bad_readonly, router_mutating)
    if decision != router_mutating:
        failures.append(("optimization-noun", decision, source, meta))

    followup = "How many gates were removed?"
    llm_mutating = ("sweep_dangling", {})
    router_readonly = ("last_count", {})
    decision, source, meta = ag._arbitrate_llm_router(
        followup, llm_mutating, router_readonly)
    if decision != router_readonly:
        failures.append(("history-query", decision, source, meta))
    if source != "llm_mutation_blocked_router_readonly":
        failures.append(("history-query-source", source, meta))

    disappeared_followup = (
        "How many OR gates disappeared from that constant-one simplification?"
    )
    decision, source, meta = ag._arbitrate_llm_router(
        disappeared_followup,
        ("gates_added_of_type", {"gtype": "or"}),
        ("last_count", {}))
    if decision != router_readonly:
        failures.append(("history-disappeared", decision, source, meta))
    if source != "readonly_history_router_guard":
        failures.append(("history-disappeared-source", source, meta))

    found_followup = "How many DFFs did that enable detector find?"
    decision, source, meta = ag._arbitrate_llm_router(
        found_followup,
        ("detect_dff_enables", {}),
        ("last_count", {}))
    if decision != router_readonly:
        failures.append(("history-find-followup", decision, source, meta))

    vanished_followup = (
        "What number of OR cells vanished in the constant-one step?"
    )
    decision, source, meta = ag._arbitrate_llm_router(
        vanished_followup,
        ("gates_added_of_type", {"gtype": "or"}),
        ("last_count", {}))
    if decision != router_readonly:
        failures.append(("history-vanished-followup", decision, source, meta))

    did_remove_followup = "Could you how many OR gates did that simplification remove?"
    decision, source, meta = ag._arbitrate_llm_router(
        did_remove_followup,
        ("gates_added_of_type", {"gtype": "or"}),
        ("last_count", {}))
    if decision != router_readonly:
        failures.append(("history-did-remove-followup", decision, source, meta))

    ambiguous = "What changed in the current design?"
    decision, source, meta = ag._arbitrate_llm_router(
        ambiguous, llm_readonly, router_mutating)
    if decision != llm_readonly:
        failures.append(("ambiguous-stays-readonly", decision, source, meta))
    if source != "router_mutation_inconclusive_query_default":
        failures.append(("ambiguous-source", source, meta))

    remove_prompt = (
        "Are there any redundant gates in this design that can be removed "
        "without changing functionality? Remove them if possible."
    )
    router_merge = ("merge_duplicates", {})
    decision, source, meta = ag._arbitrate_llm_router(
        remove_prompt, ("load_design", {}), router_merge)
    if decision != router_merge:
        failures.append(("remove-imperative", decision, source, meta))

    hidden_style = (
        "Make the cone of n8 no deeper than 5 while preserving functionality."
    )
    ag_confirm_mutate = Agent(
        Context(),
        llm=MockLLM({"Classify the user's request": ("text", "MUTATE")}),
        mode="llm_first")
    decision, source, meta = ag_confirm_mutate._arbitrate_llm_router(
        hidden_style, ("cone_depth", {"signal": "n8"}),
        ("optimize", {"objective": "depth", "cone": "n8"}))
    if decision[0] != "optimize":
        failures.append(("binary-confirm-mutates", decision, source, meta))
    if source != "router_mutation_confirmed_by_mode":
        failures.append(("binary-confirm-source", source, meta))

    weak_basis_prompt = "make this AND plus NOT implementation less serial"
    less_serial_route = router.route(weak_basis_prompt)
    if not less_serial_route or less_serial_route[0] != "optimize":
        failures.append(("less-serial-routes-optimize", less_serial_route, "", {}))
    weak_route = ("remap_basis", {"basis": "and_not"})
    decision, source, meta = ag._arbitrate_llm_router(
        weak_basis_prompt,
        ("optimize", {"metric": "depth", "keep_basis": "and_not"}),
        weak_route,
        router_confidence="weak")
    if decision[0] != "optimize":
        failures.append(("weak-mutating-disagreement-prefers-llm",
                         decision, source, meta))
    if source != "mutating_weak_router_llm_default":
        failures.append(("weak-mutating-disagreement-source", source, meta))

    weak_shortcut_prompt = "use AND plus NOT implementation"
    weak_shortcut_llm = MockLLM({
        weak_shortcut_prompt: ("tool", "optimize",
                               {"metric": "depth", "keep_basis": "and_not"})
    })
    weak_shortcut_agent = Agent(Context(), llm=weak_shortcut_llm,
                                mode="router_first")
    decision, source, meta, _ = weak_shortcut_agent.plan(weak_shortcut_prompt)
    if not weak_shortcut_llm.calls:
        failures.append(("router-first-weak-consults-llm", decision, source, meta))
    if decision[0] != "optimize":
        failures.append(("router-first-weak-uses-arbitration", decision, source, meta))

    strong_basis_prompt = (
        "Reconstruct the whole design using only AND and NOT primitives."
    )
    strong_route = router.route(strong_basis_prompt)
    if not strong_route or strong_route[0] != "remap_basis":
        failures.append(("strong-basis-route", strong_route, "", {}))
    if router.route_confidence(strong_basis_prompt, strong_route) != "strong":
        failures.append(("strong-basis-confidence", strong_route, "", {}))
    decision, source, meta = ag._arbitrate_llm_router(
        strong_basis_prompt,
        ("optimize", {"metric": "depth"}),
        strong_route,
        router_confidence="strong")
    if decision[0] != "remap_basis":
        failures.append(("strong-mutating-disagreement-keeps-router",
                         decision, source, meta))
    strong_shortcut_llm = MockLLM({
        strong_basis_prompt: ("tool", "optimize", {"metric": "depth"})
    })
    strong_shortcut_agent = Agent(Context(), llm=strong_shortcut_llm,
                                  mode="router_first")
    decision, source, meta, _ = strong_shortcut_agent.plan(strong_basis_prompt)
    if strong_shortcut_llm.calls:
        failures.append(("router-first-strong-skips-llm", decision, source, meta))
    if decision[0] != "remap_basis" or source != "router":
        failures.append(("router-first-strong-shortcut", decision, source, meta))

    query_style = "What is the current depth of the cone of n8?"
    ag_confirm_query = Agent(
        Context(),
        llm=MockLLM({"Classify the user's request": ("text", "QUERY")}),
        mode="llm_first")
    decision, source, meta = ag_confirm_query._arbitrate_llm_router(
        query_style, ("cone_depth", {"signal": "n8"}),
        ("optimize", {"objective": "depth", "cone": "n8"}))
    if decision[0] != "cone_depth":
        failures.append(("binary-confirm-query", decision, source, meta))

    cone_count = "How many gates are in the logic cone of output n12?"
    decision, source, meta = ag._arbitrate_llm_router(
        cone_count, ("transitive_fanin", {"signal": "n12"}),
        ("fanin_cone_count", {"signal": "n12"}))
    if decision[0] != "fanin_cone_count":
        failures.append(("cone-count", decision, source, meta))

    current_count = "How many NAND gates are now in the restructured cone of output n8?"
    decision, source, meta = ag._arbitrate_llm_router(
        current_count, ("count_gates_by_type", {"type": "nand"}),
        ("count_type_now", {"type": "nand"}))
    if decision[0] != "count_type_now":
        failures.append(("current-count", decision, source, meta))

    enumerate_cone = "Please enumerate the gates that feed n8."
    decision, source, meta = ag._arbitrate_llm_router(
        enumerate_cone,
        ("fanin_cone_count", {"net": "n8"}),
        ("transitive_fanin", {"net": "n8"}))
    if decision[0] != "transitive_fanin":
        failures.append(("enumerate-cone", decision, source, meta))

    dff_found = (
        "How many flip-flops were found to have enable or hold structures?"
    )
    routed = router.route(dff_found)
    if not routed or routed[0] != "last_count":
        failures.append(("test40-q13-router", routed, "", {}))

    if failures:
        print("FAILURES ({}):".format(len(failures)))
        for item in failures:
            print("  ", item)
        sys.exit(1)
    print("agent arbitration guards explicit transforms and history queries.")


if __name__ == "__main__":
    main()
