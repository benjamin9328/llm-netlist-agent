#!/usr/bin/env python3
"""Real-API smoke test for raw LLM routing and the final Agent.plan result.

This harness never loads a netlist and never dispatches a tool.  Each case is
checked twice: first against the model's raw function call, then against the
router-first agent plan after arbitration.  API keys are read only through the
normal LLMClient environment-variable mechanism.
"""
from __future__ import annotations

import argparse
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, ".."))
SRC = os.path.join(REPO, "cada1043", "src")
sys.path.insert(0, SRC)

import agent as agent_mod  # noqa: E402
import llm_client  # noqa: E402
import router  # noqa: E402
import tools  # noqa: E402


CASES = [
    ("global-remap",
     "Rebuild the whole circuit so every combinational gate is NAND or NOT.",
     "remap_basis", {"basis": "nand_not", "cone": None}),
    ("cone-remap",
     "Reconstruct only the logic cone of n8 using NAND and NOT gates.",
     "remap_basis", {"basis": "nand_not", "cone": "n8"}),
    ("xor-decompose",
     "Replace every XOR gate with an equivalent NAND implementation.",
     "decompose", {"kind": "xor", "target": "nand", "cone": None}),
    ("global-depth-basis",
     "Make the entire design shallower while keeping the netlist NAND and NOT only.",
     "optimize", {"metric": "depth", "cone": None,
                  "keep_basis": "nand_not", "basis_cone": None}),
    ("same-cone-scope",
     "Reduce the depth of n8's cone and keep that same cone NAND and NOT only.",
     "optimize", {"metric": "depth", "cone": "n8",
                  "keep_basis": "nand_not", "basis_cone": "n8"}),
    ("global-cost-local-basis",
     "Reduce the depth of the entire design, but require only n8's cone to remain NAND and NOT.",
     "optimize", {"metric": "depth", "cone": None,
                  "keep_basis": "nand_not", "basis_cone": "n8"}),
    ("different-cost-basis-scopes",
     "Optimize only the cone of n8 for depth, while the separate cone of n10 must remain NOR and NOT only.",
     "optimize", {"metric": "depth", "cone": "n8",
                  "keep_basis": "nor_not", "basis_cone": "n10"}),
    ("gate-count-optimize",
     "Minimize the total gate count of the final design without changing its function.",
     "optimize", {"metric": "gates", "cone": None}),
    ("fanout-no-area",
     "Buffer signal n1 so that no driver has more than four loads.",
     "limit_fanout", {"net": "n1", "max_load": 4,
                      "gate_only": False, "optimize_area": False}),
    ("fanout-with-area",
     "Limit every signal to sixteen loads and minimize the final gate count.",
     "limit_fanout", {"net": None, "max_load": 16,
                      "gate_only": False, "optimize_area": True}),
    ("gate-only-fanout",
     "Insert buffers so that no gate drives more than eight loads.",
     "limit_fanout", {"net": None, "max_load": 8,
                      "gate_only": True, "optimize_area": False}),
    ("read-only-cone-count",
     "Report the number of every gate type currently in the cone of n8.",
     "count_gates_by_type", {"cone": "n8"}),
    ("gate-info",
     "What kind of gate is g0, and what signals are connected to its pins?",
     "gate_info", {"gate": "g0"}),
    ("rename-net",
     "Rename signal n440 to renamed_wire everywhere without changing functionality.",
     "rename_net", {"old": "n440", "new": "renamed_wire"}),
    ("history-count",
     "How many items did the previous operation remove?",
     "last_count", {}),
    ("history-type-count",
     "How many BUF gates did the previous transformation add?",
     "gates_added_of_type", {"gtype": "buf"}),
    ("constant-query",
     "Report any NAND gates with constant inputs (0 or 1) in this design; do not modify it.",
     "gates_with_const", {"type": "nand"}),
    ("constant-mutation",
     "Simplify NAND gates with constant inputs by propagating those constants.",
     "propagate_constants", {"type": "nand"}),
]


SCHEMAS = {item["name"]: item for item in tools.TOOL_SCHEMAS}


def _load_env():
    path = os.path.join(REPO, ".env")
    if os.path.isfile(path):
        for ln in io.open(path, encoding="utf-8", errors="replace"):
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def _neutral(value):
    return value in (None, "", False) or value == []


def _same_value(expected, actual):
    if expected is False and actual is None:
        return True
    if isinstance(expected, str) and isinstance(actual, str) \
            and expected in {"nand_not", "nor_not", "and_not", "depth",
                             "gates", "xor", "xnor", "nand", "nor", "aoi",
                             "buf", "not", "and", "or"}:
        return expected == actual.lower()
    return expected == actual


def _check(decision, expected_tool, expected_args):
    if not decision:
        return False, "no tool decision"
    name, args = decision
    args = args or {}
    if name != expected_tool:
        return False, "tool {} (wanted {})".format(name, expected_tool)
    props = SCHEMAS[name]["parameters"].get("properties", {})
    unknown = sorted(set(args) - set(props))
    if unknown:
        return False, "unknown args {}".format(unknown)
    for key, expected in expected_args.items():
        actual = args.get(key)
        if not _same_value(expected, actual):
            return False, "{}={!r} (wanted {!r})".format(key, actual, expected)
    extras = {key: value for key, value in args.items()
              if key not in expected_args and not _neutral(value)}
    if extras:
        return False, "unexpected args {}".format(extras)
    return True, "ok"


def _raw_decision(client, planner, prompt):
    message = prompt + "\n\n" + planner._state_summary()
    result = client.complete(agent_mod.SYSTEM_PROMPT, message,
                             tools.TOOL_SCHEMAS)
    if not result or result[0] != "tool":
        return None
    return result[1], result[2] or {}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", default="openai",
                        choices=("openai", "anthropic"))
    parser.add_argument("--n", type=int, default=0,
                        help="run only the first N cases (0 means all)")
    parser.add_argument("--dry-run", action="store_true",
                        help="validate/list cases without calling an API")
    args = parser.parse_args(argv)
    _load_env()

    selected = CASES[:args.n] if args.n else CASES
    if args.dry_run:
        failures = []
        for ident, prompt, expected_tool, expected_args in selected:
            route, confidence = router.route_with_confidence(prompt)
            route_name = route[0] if route else "none"
            route_ok, route_note = (True, "fallback") if route is None else \
                _check(route, expected_tool, expected_args)
            if not route_ok:
                failures.append(ident)
            print("{:<30} expected={:<22} router={:<22} {:<8} {}".format(
                ident, expected_tool, route_name, confidence, route_note))
        if failures:
            print("dry-run FAILED: " + ", ".join(failures))
            return 1
        print("dry-run OK: {} cases; no API calls".format(len(selected)))
        return 0

    model = "gpt-4o-mini" if args.provider == "openai" \
        else "claude-haiku-4-5"
    config = {
        "provider": args.provider,
        args.provider: {"model": model},
        "generation": {"temperature": 0.2, "max_output_tokens": 1024},
    }
    client = llm_client.LLMClient(config)
    if not client.available():
        if args.provider == "openai":
            key_hint = "CADA_OPENAI_KEY or OPENAI_API_KEY"
        else:
            key_hint = ("CADA_ANTHROPIC_KEY, CADA_CLAUDE_KEY, or "
                        "ANTHROPIC_API_KEY")
        print("No API key. Set {} in the command environment.".format(
            key_hint))
        return 2

    failures = []
    for ident, prompt, expected_tool, expected_args in selected:
        ctx = tools.Context()
        ctx.last_value = 7
        planner = agent_mod.Agent(ctx, llm=client, mode="router_first")

        client.begin_response()
        raw = _raw_decision(client, planner, prompt)
        raw_ok, raw_note = _check(raw, expected_tool, expected_args)

        client.begin_response()
        planned, source, _meta, _usage = planner.plan(prompt)
        plan_ok, plan_note = _check(planned, expected_tool, expected_args)

        status = "PASS" if raw_ok and plan_ok else "FAIL"
        print("[{}] {}\n  raw:  {} {}\n  plan: {} {} source={}".format(
            status, ident, raw[0] if raw else None, raw_note,
            planned[0] if planned else None, plan_note, source))
        if status == "FAIL":
            failures.append(ident)

    usage = client.usage
    print("\n{}: {}/{} cases passed both layers".format(
        model, len(selected) - len(failures), len(selected)))
    print("usage: {} calls, prompt={} completion={} tokens, est ${:.4f}".format(
        usage["calls"], usage["prompt_tokens"],
        usage["completion_tokens"], usage["cost"]))
    if failures:
        print("failed cases: " + ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
