#!/usr/bin/env python3
"""Handmade regressions for backend fixes ported from the classmate tree."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import abc_io  # noqa: E402
import analysis as an  # noqa: E402
import funceq as fe  # noqa: E402
import router  # noqa: E402
import tools  # noqa: E402
from netlist import Design, Gate  # noqa: E402


def _scalar(names):
    return {name: (None, None) for name in names}


def _add(design, kind, name, out, fanin, clock=None):
    gate = Gate(kind, name)
    gate.out = out
    gate.fanin = list(fanin)
    gate.ck = clock
    design.gates[name] = gate


def _design():
    design = Design()
    design.inputs = _scalar(["a", "b", "clk1", "clk2"])
    design.outputs = _scalar(["y", "z", "floating"])
    design.wires = _scalar(["n1", "n2", "n3", "n4", "q1", "q2"])
    design.wires["bus"] = (3, 0)
    _add(design, "and", "g1", "n1", ["a", "b"])
    _add(design, "not", "g2", "n2", ["n1"])
    _add(design, "or", "g3", "y", ["n2", "n1"])
    _add(design, "buf", "g4", "z", ["a"])
    _add(design, "buf", "g5", "n3", ["n1"])
    _add(design, "buf", "g6", "n4", ["n1"])
    _add(design, "dff", "r1", "q1", ["a"], "clk1")
    _add(design, "dff", "r2", "q2", ["b"], "clk2")
    design.rebuild_index()
    return design


def _pair_design(kind):
    design = Design()
    design.inputs = _scalar(["a", "b"])
    design.outputs = _scalar(["z"])
    _add(design, kind, "g", "z", ["a", "b"])
    design.rebuild_index()
    return design


def _large_support_difference():
    design = Design()
    inputs = ["a{}".format(i) for i in range(13)]
    design.inputs = _scalar(inputs)
    previous = inputs[0]
    for index, source in enumerate(inputs[1:], 1):
        out = "x{}".format(index)
        _add(design, "xor", "gx{}".format(index), out, [previous, source])
        previous = out
    _add(design, "not", "gn", "zn", [previous])
    design.outputs = _scalar([previous, "zn"])
    design.rebuild_index()
    return design, previous, "zn"


def main():
    failures = []

    def check(label, condition, detail=""):
        print("[{}] {}{}".format("PASS" if condition else "FAIL", label,
                                 " -- " + detail if detail else ""))
        if not condition:
            failures.append(label)

    design = _design()
    check("connected net exists", an.net_exists(design, "n1"))
    check("declared floating output exists", an.net_exists(design, "floating"))
    check("declared bus base exists", an.net_exists(design, "bus"))
    check("declared bus bit exists", an.net_exists(design, "bus[2]"))
    check("out-of-range bus bit does not exist", not an.net_exists(design, "bus[9]"))
    check("unknown net does not exist", not an.net_exists(design, "ghost"))

    ctx = tools.Context()
    ctx.design = design
    try:
        tools.dispatch("cone_depth", {"net": "ghost"}, ctx)
        rejected = False
    except tools.ToolError as exc:
        rejected = "no such net" in str(exc)
    check("tool rejects an unknown cone root", rejected)
    check("declared empty output remains queryable",
          "0 gate levels" in tools.dispatch("cone_depth", {"net": "floating"}, ctx))

    max_answer = tools.dispatch("max_fanout", {"net": None}, ctx)
    check("design-wide max fanout scans internal nets",
          "4 loads" in max_answer and "net n1" in max_answer,
          max_answer)
    clocks = tools.dispatch("dffs_by_clock", {}, ctx)
    check("clock-domain partition includes every clock", all(
        item in clocks for item in ("clk1", "clk2", "r1", "r2")), clocks)
    check("gate-type synonym is normalized",
          "g2" in tools.dispatch("list_gates_of_type", {"type": "inverter"}, ctx))

    check("uppercase XOR pair query is accepted",
          fe.find_binary_pair(_pair_design("xor"), "z", "XOR") is not None)
    check("uppercase XNOR pair query is accepted",
          fe.find_binary_pair(_pair_design("xnor"), "z", "XNOR") is not None)

    large, left, right = _large_support_difference()
    original_abc_equiv = abc_io.abc_equiv
    abc_io.abc_equiv = lambda *_args, **_kwargs: False
    try:
        verdict = fe.equivalent(large, left, right, use_abc=True)
    finally:
        abc_io.abc_equiv = original_abc_equiv
    check("ABC difference keeps a discoverable counterexample",
          not verdict.equal and verdict.proven and verdict.counterexample is not None)

    expanded = abc_io._expand_recipe(["compress2rs", "resyn2rs", "resyn2"])
    check("ABC aliases expand without an external abc.rc",
          not any(command in ("compress2rs", "resyn2rs", "resyn2")
                  for command in expanded))
    default_gate_script = abc_io._abc_opt_script("in.v", "out.v", "gates")
    check("default gate recipe contains no unresolved alias",
          "resyn2" not in default_gate_script and "compress2rs" not in default_gate_script)

    route = router.route("Report all primary outputs whose logic cone contains more than 2 gates.")
    check("cone-size threshold is distinct from depth", route == (
        "outputs_cone_size_gt", {"k": 2}), repr(route))
    size_answer = tools.dispatch("outputs_cone_size_gt", {"k": 2}, ctx)
    check("cone-size threshold executes deterministically", "y (cone size 3)" in size_answer,
          size_answer)
    clock_route = router.route("Group the registers by their clock net.")
    check("clock partition routes without inventing a clock",
          clock_route == ("dffs_by_clock", {}), repr(clock_route))

    schemas = {item["name"]: item for item in tools.TOOL_SCHEMAS}
    check("design-wide max-fanout schema makes net optional",
          "net" not in schemas["max_fanout"]["parameters"]["required"])
    check("clock-domain schema makes clk optional",
          "clk" not in schemas["dffs_by_clock"]["parameters"]["required"])

    if failures:
        print("FAILURES: {}".format(", ".join(failures)))
        sys.exit(1)
    print("classmate backend regressions passed.")


if __name__ == "__main__":
    main()
