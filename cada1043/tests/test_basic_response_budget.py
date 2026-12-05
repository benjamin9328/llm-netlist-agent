#!/usr/bin/env python3
"""Regression tests for 60-second basic-operation safety boundaries."""

import os
import sys
import tempfile
import time
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import agent as agent_mod  # noqa: E402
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


def main():
    failures = []

    now = {"t": 51.9}
    budget = rb.BasicResponseBudget(0.0, clock=lambda: now["t"])
    try:
        budget.ensure_can_start_phase("before soft stop")
    except Exception as exc:
        failures.append(("premature-soft-stop", repr(exc)))
    now["t"] = 52.0
    try:
        budget.ensure_can_start_phase("after soft stop")
        failures.append(("soft-stop-missing",))
    except rb.BasicDeadlineExceeded:
        pass
    now["t"] = 55.0
    try:
        budget.check_hard()
        failures.append(("hard-stop-missing",))
    except rb.BasicDeadlineExceeded:
        pass

    # A failed staged load must retain the previously loaded object.
    ctx = tools.Context()
    original = vr.parse_text(NETLIST)
    ctx.design = original
    ctx.response_budget = rb.BasicResponseBudget(0.0, clock=lambda: 1.0)
    with mock.patch.object(
            tools.vr, "parse_file",
            side_effect=rb.BasicDeadlineExceeded("forced load timeout")):
        try:
            tools.t_load_design({"path": __file__}, ctx)
            failures.append(("load-timeout-missing",))
        except rb.BasicDeadlineExceeded:
            pass
    if ctx.design is not original:
        failures.append(("load-timeout-replaced-design",))

    # Writer output is atomic: a partial temporary write never replaces an
    # existing official path and its temporary artifact is removed.
    with tempfile.TemporaryDirectory(prefix="cada_basic_budget_") as tmpdir:
        out = os.path.join(tmpdir, "top_out.v")
        with open(out, "w", encoding="utf-8") as fh:
            fh.write("previous complete output\n")
        wctx = tools.Context(work_dir=tmpdir)
        wctx.design = original
        wctx.response_budget = rb.BasicResponseBudget(
            0.0, clock=lambda: 1.0)

        def partial_write(design, path):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("partial")
            raise rb.BasicDeadlineExceeded("forced writer timeout")

        with mock.patch.object(tools.vw, "write_file", partial_write):
            try:
                tools.t_write_design({"path": "top_out.v"}, wctx)
                failures.append(("write-timeout-missing",))
            except rb.BasicDeadlineExceeded:
                pass
        with open(out, encoding="utf-8") as fh:
            content = fh.read()
        leftovers = [name for name in os.listdir(tmpdir)
                     if name.endswith(".tmp")]
        if content != "previous complete output\n" or leftovers:
            failures.append(("atomic-write", content, leftovers))

    # If a hard timeout interrupts begin/load/write after state mutation, the
    # Agent wrapper restores every basic-session field by reference.
    actx = tools.Context()
    actx.design = original
    actx.case_name = "before"
    ag = agent_mod.Agent(actx, llm=None, mode="router_only")

    def interrupted_dispatch(tool, args, live):
        live.case_name = "partial"
        live.design = None
        live.snapshots = {}
        raise rb.BasicDeadlineExceeded("forced dispatch timeout")

    with mock.patch.object(agent_mod.tools, "dispatch", interrupted_dispatch):
        try:
            ag._dispatch_tool("begin_testcase", {"case_name": "new"},
                              rb.time.monotonic())
            failures.append(("dispatch-timeout-missing",))
        except rb.BasicDeadlineExceeded:
            pass
    if actx.case_name != "before" or actx.design is not original:
        failures.append(("dispatch-state-not-restored",
                         actx.case_name, actx.design))

    # Exercise the real SIGALRM path with a short injected budget: a stuck
    # basic dispatch is interrupted, state is restored, and Agent.handle()
    # returns a safe timeout response instead of leaking the exception.
    timeout_ctx = tools.Context()
    timeout_ctx.design = original
    timeout_ctx.case_name = "before-timeout"
    timeout_agent = agent_mod.Agent(
        timeout_ctx, llm=None, mode="router_only")

    def stuck_basic(tool, args, live):
        live.case_name = "partial-timeout"
        live.design = None
        time.sleep(1.0)
        return "should not finish"

    def short_budget(started):
        return rb.BasicResponseBudget(
            started, soft_stop_s=0.02, hard_stop_s=0.05)

    started = time.monotonic()
    with mock.patch.object(agent_mod, "BasicResponseBudget", short_budget), \
            mock.patch.object(agent_mod.tools, "dispatch", stuck_basic):
        answer = timeout_agent.handle(
            'This is the beginning of a new testcase. The case name is new.')
    elapsed = time.monotonic() - started
    if "60-second response limit" not in answer or elapsed >= 0.5:
        failures.append(("real-hard-watchdog", answer, elapsed))
    if timeout_ctx.case_name != "before-timeout" \
            or timeout_ctx.design is not original:
        failures.append(("real-hard-watchdog-state",
                         timeout_ctx.case_name, timeout_ctx.design))

    # Which budget a tool gets is settled by Q&A A89 and A93: the 60-second
    # basic limit "applies to all Analysis requests, including full
    # result/file/log finalization", so only the transformation and
    # optimization tools may take the 300-second window.  This row asked for
    # the Advanced budget on total_gate_count until 2026-08-27; an analysis
    # tool taking that window is exactly the mistake A89 rules out, because the
    # harness would cut the request off long before it stopped itself.
    seen_budget = []

    def budget_dispatch(tool, args, live):
        seen_budget.append(type(live.response_budget).__name__)
        return "dispatched"

    for tool_name, want in (("optimize", "AdvancedResponseBudget"),
                            ("sweep_dangling", "AdvancedResponseBudget"),
                            ("total_gate_count", "BasicResponseBudget"),
                            ("enumerate_paths", "BasicResponseBudget"),
                            ("reg_to_reg_paths", "BasicResponseBudget")):
        seen_budget[:] = []
        with mock.patch.object(
                agent_mod.tools, "dispatch",
                side_effect=budget_dispatch) as dispatch:
            result = ag._dispatch_tool(
                tool_name, {}, rb.time.monotonic())
        if result != "dispatched" or dispatch.call_count != 1 \
                or seen_budget != [want]:
            failures.append(
                ("budget-class", tool_name, want, result,
                 dispatch.call_count, list(seen_budget)))

    if failures:
        print("BASIC RESPONSE BUDGET FAILURES ({}):".format(len(failures)))
        for item in failures:
            print("  ", item)
        return 1
    print("basic response budget: soft/hard/load rollback/atomic write PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
