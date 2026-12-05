#!/usr/bin/env python3
"""Fanout+area recovery checkpoint and deadline regressions."""

import os
import sys
import time
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import abc_io  # noqa: E402
import agent as agent_mod  # noqa: E402
import analysis as an  # noqa: E402
from netlist import Gate  # noqa: E402
import optimize as opt  # noqa: E402
import response_budget as rb  # noqa: E402
import tools  # noqa: E402
import transforms as tr  # noqa: E402
import verilog_reader as vr  # noqa: E402


NETLIST = """\
module top(a, b0, b1, b2, b3, b4, y0, y1, y2, y3, y4);
  input a, b0, b1, b2, b3, b4;
  output y0, y1, y2, y3, y4;
  and g0(y0, a, b0);
  and g1(y1, a, b1);
  and g2(y2, a, b2);
  and g3(y3, a, b3);
  and g4(y4, a, b4);
endmodule
"""

SPEC = ("abc", True, True, ["dc2"], "map")


def buffered_pair():
    pre = vr.parse_text(NETLIST)
    legal = pre.clone()
    inserted = tr.limit_fanout(legal, 2)
    assert inserted == 3
    assert tools._fanout_limit_ok(legal, 2, None, False)
    return pre, legal, inserted


def run_recovery(fake_abc, verify=True, limit_side_effect=None):
    pre, legal, inserted = buffered_pair()
    real_limit = tr.limit_fanout
    patches = [
        mock.patch.object(abc_io, "abc_available", return_value=True),
        mock.patch.object(abc_io, "abc_optimize",
                          side_effect=fake_abc),
        mock.patch.object(opt, "_candidate_waves",
                          return_value=([SPEC], [])),
        mock.patch.object(opt, "_black_box_candidate_valid",
                          return_value=verify),
    ]
    if limit_side_effect is not None:
        patches.append(mock.patch.object(
            tr, "limit_fanout", side_effect=limit_side_effect(real_limit)))
    entered = []
    try:
        for patcher in patches:
            patcher.start()
            entered.append(patcher)
        recovered, final_buffers = tools._recover_area_after_fanout_limit(
            legal, pre, 2, None, False, inserted)
    finally:
        for patcher in reversed(entered):
            patcher.stop()
    return pre, legal, recovered, final_buffers


def main():
    failures = []

    # Raw ABC output has fewer gates but still violates fanout.  If the
    # re-buffer step fails to fix it, the raw result must never be accepted.
    def raw_violating(cand, **kwargs):
        del cand.gates["g4"]
        cand.mark_dirty()
        cand.ensure_index()
        return True

    def skip_candidate_rebuffer(real_limit):
        calls = {"n": 0}

        def limited(design, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:  # deterministic cheap candidate
                return real_limit(design, *args, **kwargs)
            return 0             # leave raw ABC candidate illegal
        return limited

    _, illegal_result, recovered, _ = run_recovery(
        raw_violating, verify=True,
        limit_side_effect=skip_candidate_rebuffer)
    if recovered != 0 or not tools._fanout_limit_ok(
            illegal_result, 2, None, False):
        failures.append(
            ("raw-fanout-violation-accepted",
             recovered, an.fanout_count(illegal_result, "a")))

    # Re-buffering the same smaller raw candidate makes a legal six-gate
    # result, so it may replace the eight-gate buffered baseline after proof.
    pre, improved, recovered, final_buffers = run_recovery(
        raw_violating, verify=True)
    if recovered != 2 or improved.total_gate_count() != 6 \
            or final_buffers != 2 \
            or not tools._fanout_limit_ok(improved, 2, None, False):
        failures.append(
            ("legal-smaller-candidate-rejected",
             recovered, improved.total_gate_count(), final_buffers))

    # A larger final design is rejected before CEC and the legal baseline is
    # retained even though ABC produced a syntactically valid candidate.
    def larger_candidate(cand, **kwargs):
        for idx in range(5):
            gate = Gate("not", "extra{}".format(idx))
            gate.out = "extra_n{}".format(idx)
            gate.fanin = ["b0"]
            cand.gates[gate.name] = gate
        cand.mark_dirty()
        cand.ensure_index()
        return True

    _, larger_result, recovered, final_buffers = run_recovery(
        larger_candidate, verify=True)
    if recovered != 0 or larger_result.total_gate_count() != 8 \
            or final_buffers != 3:
        failures.append(
            ("larger-candidate-accepted",
             recovered, larger_result.total_gate_count(), final_buffers))

    # CEC unknown/timeout/not-proven is represented by the strict verifier
    # returning false.  A legal and numerically better candidate still cannot
    # commit.
    _, unknown_result, recovered, final_buffers = run_recovery(
        raw_violating, verify=False)
    if recovered != 0 or unknown_result.total_gate_count() != 8 \
            or final_buffers != 3:
        failures.append(
            ("unproven-candidate-accepted",
             recovered, unknown_result.total_gate_count(), final_buffers))

    # Publish the legal baseline before area recovery.  If a later ABC phase
    # hits the hard stop, Agent promotes that checkpoint and its last_count
    # metadata instead of restoring the fanout-violating pre-state.
    pre = vr.parse_text(NETLIST)
    ctx = tools.Context()
    ctx.design = pre
    ag = agent_mod.Agent(ctx, llm=None, mode="router_only")

    def timeout_after_baseline(*args, **kwargs):
        raise rb.AdvancedDeadlineExceeded("forced area timeout")

    with mock.patch.object(
            tools, "_verify_buffered_baseline", return_value=True), \
            mock.patch.object(
                tools, "_recover_area_after_fanout_limit",
                side_effect=timeout_after_baseline):
        try:
            ag._dispatch_tool(
                "limit_fanout",
                {"max_load": 2, "optimize_area": True},
                time.monotonic())
            failures.append(("fanout-timeout-missing",))
        except rb.AdvancedDeadlineExceeded:
            pass
    if ctx.design is pre \
            or not tools._fanout_limit_ok(ctx.design, 2, None, False) \
            or ctx.last_value != 3:
        failures.append(
            ("fanout-checkpoint-not-retained",
             ctx.design is pre, ctx.last_value,
             an.fanout_count(ctx.design, "a")))

    if failures:
        print("FANOUT DEADLINE FAILURES ({}):".format(len(failures)))
        for item in failures:
            print("  ", item)
        return 1
    print("fanout deadline: baseline/rebuffer/cost/CEC/timeout PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
