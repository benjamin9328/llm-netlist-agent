#!/usr/bin/env python3
"""Regression tests for deterministic basis remap and explicit area recovery."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from netlist import Design, Gate  # noqa: E402
import abc_io  # noqa: E402
import analysis as an  # noqa: E402
import funceq as fe  # noqa: E402
import tools  # noqa: E402
import transforms as tr  # noqa: E402


def _add(d, kind, name, output, inputs):
    gate = Gate(kind, name)
    gate.out = output
    gate.fanin = list(inputs)
    d.gates[name] = gate


def _remap_design():
    d = Design()
    d.inputs = {name: (None, None) for name in ("a", "b")}
    d.outputs = {"y": (None, None)}
    d.wires = {"n_keep": (None, None)}
    _add(d, "or", "g_or", "n_keep", ["a", "b"])
    _add(d, "not", "g_out", "y", ["n_keep"])
    d.rebuild_index()
    return d


def _fanout_design():
    d = Design()
    d.inputs = {name: (None, None) for name in ("a", "b0", "b1", "b2")}
    d.outputs = {name: (None, None) for name in ("y0", "y1", "y2")}
    for i in range(3):
        _add(d, "and", "g{}".format(i), "y{}".format(i),
             ["a", "b{}".format(i)])
    d.rebuild_index()
    return d


def main():
    failures = []

    def check(label, condition, detail=""):
        print("[{}] {}{}".format(
            "PASS" if condition else "FAIL", label,
            " -- " + detail if detail else ""))
        if not condition:
            failures.append(label)

    design = _remap_design()
    original = design.clone()
    ctx = tools.Context()
    ctx.design = design

    synth_calls = []
    cec_calls = []
    real_synth = tr._abc_remap_whole_design
    real_cec = abc_io.abc_cec

    def forbidden_synthesis(*args, **kwargs):
        synth_calls.append((args, kwargs))
        raise AssertionError("basis-only remap must not call ABC synthesis")

    def proving_cec(before, after, timeout=120):
        cec_calls.append((before, after, timeout))
        return True

    try:
        tr._abc_remap_whole_design = forbidden_synthesis
        abc_io.abc_cec = proving_cec
        tools.dispatch("remap_basis", {
            "basis": "and_not", "cone": None, "only_types": None}, ctx)
    finally:
        tr._abc_remap_whole_design = real_synth
        abc_io.abc_cec = real_cec

    check("remap_basis does not call ABC synthesis", not synth_calls)
    check("remap_basis transaction still calls ABC CEC", bool(cec_calls))
    check("local remap keeps the internal output-net name",
          an.net_exists(ctx.design, "n_keep") and
          ctx.design.driver.get("n_keep") is not None)
    check("local remap satisfies the requested AND/NOT basis",
          all(g.type in ("and", "not") for g in ctx.design.gates.values()),
          str(ctx.design.gate_type_counts()))
    check("local remap preserves functionality",
          fe.design_equivalent(original, ctx.design,
                               use_abc=False).status == "equal")

    recovery_calls = []
    real_recovery = tools._recover_area_after_fanout_limit

    def fake_recovery(*args, **kwargs):
        recovery_calls.append((args, kwargs))
        return 0, args[5]

    try:
        tools._recover_area_after_fanout_limit = fake_recovery
        no_cost = tools.Context()
        no_cost.design = _fanout_design()
        tools.dispatch("limit_fanout", {
            "max_load": 2, "optimize_area": False}, no_cost)
        check("fanout without cost skips area optimization",
              len(recovery_calls) == 0)

        with_cost = tools.Context()
        with_cost.design = _fanout_design()
        tools.dispatch("limit_fanout", {
            "max_load": 2, "optimize_area": True}, with_cost)
        check("fanout with gate-count cost enables area optimization",
              len(recovery_calls) == 1)
    finally:
        tools._recover_area_after_fanout_limit = real_recovery

    if failures:
        print("BACKEND POLICY TESTS FAILED: {}".format(failures))
        return 1
    print("BACKEND POLICY TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
