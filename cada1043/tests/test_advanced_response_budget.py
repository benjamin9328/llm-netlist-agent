#!/usr/bin/env python3
"""Regression tests for Advanced deadline and verified checkpoints."""

import os
import sys
import tempfile
import time
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import agent as agent_mod  # noqa: E402
import optimize as opt  # noqa: E402
import response_budget as rb  # noqa: E402
import tools  # noqa: E402
import verilog_reader as vr  # noqa: E402


NETLIST = """\
module top(a, y);
  input a;
  output y;
  buf g0(y, a);
endmodule
"""


class StopAfterFirstBudget:
    """Admit one candidate/proof, then refuse the second wave."""

    def __init__(self):
        self.candidate_calls = 0
        self.verification_samples = []

    def soft_expired(self):
        return False

    def soft_remaining(self):
        return 100.0

    def candidate_timeout(self, requested, expected, gate_count,
                          cleanup_reserve_s=8.0):
        self.candidate_calls += 1
        return requested if self.candidate_calls == 1 else None

    def verification_timeout(self, gate_count=0):
        return 10.0

    def record_verification(self, elapsed):
        self.verification_samples.append(elapsed)


class NoProofTimeBudget(StopAfterFirstBudget):
    def verification_timeout(self, gate_count=0):
        return None


def main():
    failures = []

    # Candidate admission retains adaptive CEC and cleanup reserves.
    now = {"t": 200.0}
    budget = rb.AdvancedResponseBudget(
        0.0, soft_stop_s=290.0, hard_stop_s=294.0,
        clock=lambda: now["t"])
    allowed = budget.candidate_timeout(
        18.0, 18.0, gate_count=10_000, cleanup_reserve_s=8.0)
    if allowed != 18.0:
        failures.append(("candidate-admitted", allowed))
    now["t"] = 245.0
    refused = budget.candidate_timeout(
        18.0, 18.0, gate_count=30_000, cleanup_reserve_s=8.0)
    if refused is not None:
        failures.append(("large-candidate-reserve", refused))
    budget.record_verification(40.0)
    if budget.verification_reserve(1_000) != 65.0:
        failures.append(
            ("adaptive-verification-reserve",
             budget.verification_reserve(1_000)))

    # A first-wave proof becomes the returned checkpoint.  The second wave is
    # not run when admission would consume the proof/output reserve.
    wave_budget = StopAfterFirstBudget()
    runs = []
    proofs = []

    def run(spec, timeout):
        runs.append((spec, timeout))
        return spec

    def verify(candidate, timeout):
        proofs.append((candidate, timeout))
        return True

    best = opt._search_recipe_waves(
        None, [["first"], ["second"]], run,
        measure=lambda candidate: {"first": 5, "second": 3}[candidate],
        verify=verify, base_cost=10, budget_s=1000.0,
        clock=lambda: 0.0, response_budget=wave_budget)
    if best != "first" or [item[0] for item in runs] != ["first"] \
            or proofs != [("first", 10.0)]:
        failures.append(("first-wave-checkpoint", best, runs, proofs))

    # A generated candidate without enough time for CEC is never returned.
    no_proof_budget = NoProofTimeBudget()
    best = opt._search_recipe_waves(
        None, [["unverified"]], lambda spec, timeout: spec,
        measure=lambda candidate: 1,
        verify=lambda candidate, timeout: True,
        base_cost=10, budget_s=1000.0, clock=lambda: 0.0,
        response_budget=no_proof_budget)
    if best is not None:
        failures.append(("unverified-candidate-committed", best))

    # Large text artifacts are published atomically.  Cancellation after a
    # partial write leaves neither the official .txt nor a temporary file.
    with tempfile.TemporaryDirectory(
            prefix="cada_advanced_artifact_") as tmpdir:
        artifact_ctx = tools.Context(work_dir=tmpdir)
        try:
            with tools._atomic_unique_text_output(
                    artifact_ctx, "case_response6") as (path, fh):
                fh.write("partial\n")
                raise rb.AdvancedDeadlineExceeded("forced artifact timeout")
        except rb.AdvancedDeadlineExceeded:
            pass
        leftovers = os.listdir(tmpdir)
        if leftovers:
            failures.append(("partial-artifact-leftovers", leftovers))

        with tools._atomic_unique_text_output(
                artifact_ctx, "case_response6") as (path, fh):
            fh.write("complete\n")
        with open(path, encoding="utf-8") as fh:
            content = fh.read()
        if content != "complete\n" \
                or os.path.basename(path) != "case_response6.txt":
            failures.append(
                ("atomic-artifact-commit", path, content))

    # The absolute watchdog interrupts a stuck optimizer dispatch, and the
    # Agent restores every session field before the timeout reaches main.py.
    original = vr.parse_text(NETLIST)
    ctx = tools.Context()
    ctx.design = original
    ctx.case_name = "before"
    ag = agent_mod.Agent(ctx, llm=None, mode="router_only")

    def stuck_advanced(tool, args, live):
        live.design = None
        live.case_name = "partial"
        time.sleep(1.0)
        return "should not finish"

    def short_budget(started):
        return rb.AdvancedResponseBudget(
            started, soft_stop_s=0.02, hard_stop_s=0.05)

    started = time.monotonic()
    with mock.patch.object(
            agent_mod, "AdvancedResponseBudget", short_budget), \
            mock.patch.object(agent_mod.tools, "dispatch", stuck_advanced):
        try:
            ag._dispatch_tool(
                "optimize", {"metric": "depth"}, time.monotonic())
            failures.append(("advanced-hard-stop-missing",))
        except rb.AdvancedDeadlineExceeded:
            pass
    elapsed = time.monotonic() - started
    if elapsed >= 0.5:
        failures.append(("advanced-hard-stop-late", elapsed))
    if ctx.design is not original or ctx.case_name != "before":
        failures.append(
            ("advanced-hard-stop-state", ctx.design, ctx.case_name))

    # If a proof completed before a later candidate got stuck, the watchdog
    # promotes that published checkpoint instead of falling all the way back
    # to the request input.
    checkpoint = original.clone()
    checkpoint.module = "verified_checkpoint"

    def stuck_after_checkpoint(tool, args, live):
        live.response_budget.set_verified_checkpoint(checkpoint)
        live.design = None
        time.sleep(1.0)
        return "should not finish"

    with mock.patch.object(
            agent_mod, "AdvancedResponseBudget", short_budget), \
            mock.patch.object(
                agent_mod.tools, "dispatch", stuck_after_checkpoint):
        try:
            ag._dispatch_tool(
                "optimize", {"metric": "depth"}, time.monotonic())
            failures.append(("checkpoint-hard-stop-missing",))
        except rb.AdvancedDeadlineExceeded:
            pass
    if ctx.design is not checkpoint or ctx.last_pre is not original:
        failures.append(
            ("checkpoint-not-retained", ctx.design, ctx.last_pre))

    # Agent.handle converts the backstop into a normal answer.  main.py then
    # persists and publishes it through its ordinary #RESPONSE/#END path.
    with mock.patch.object(
            ag, "plan",
            return_value=(("optimize", {"metric": "depth"}),
                          "router", {}, {})), \
            mock.patch.object(
                ag, "_dispatch_tool",
                side_effect=rb.AdvancedDeadlineExceeded("forced")):
        answer = ag.handle("optimize depth")
    if "300-second response limit" not in answer \
            or "no unverified partial result" not in answer:
        failures.append(("advanced-timeout-answer", answer))

    if failures:
        print("ADVANCED RESPONSE BUDGET FAILURES ({}):".format(
            len(failures)))
        for item in failures:
            print("  ", item)
        return 1
    print("advanced response budget: checkpoint/admission/rollback/output PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
