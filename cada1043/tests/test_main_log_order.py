#!/usr/bin/env python3
"""Regression test: persist the response log before publishing stdout #END."""

import os
import sys
from unittest import mock

SRC = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, SRC)

import main as main_mod  # noqa: E402


def main():
    events = []

    class FakeContext:
        testcase_generation = 0
        current_response_id = 0

    class FakeAgent:
        ctx = FakeContext()

        def handle(self, request):
            return "handled " + request

    class FakeLog:
        def __init__(self, ctx):
            self.ctx = ctx

        def add(self, block):
            events.append(("log", block))

        def reset(self):
            events.append(("reset", ""))

    class FakeInput:
        def reconfigure(self, **kwargs):
            pass

        def __iter__(self):
            return iter(["one request\n"])

    class FakeOutput:
        def reconfigure(self, **kwargs):
            pass

        def write(self, text):
            events.append(("stdout", text))

        def flush(self):
            events.append(("flush", ""))

    fake_stdout = FakeOutput()
    fake_stderr = FakeOutput()
    with mock.patch.object(main_mod, "build_agent", return_value=FakeAgent()), \
            mock.patch.object(main_mod, "ResponseLog", FakeLog), \
            mock.patch.object(sys, "stdin", FakeInput()), \
            mock.patch.object(sys, "stdout", fake_stdout), \
            mock.patch.object(sys, "stderr", fake_stderr):
        rc = main_mod.main([])

    assert rc == 0
    log_index = next(i for i, event in enumerate(events)
                     if event[0] == "log")
    end_index = next(i for i, event in enumerate(events)
                     if event[0] == "stdout" and "#END 1" in event[1])
    assert log_index < end_index, events
    assert events[log_index][1] + "\n" == events[end_index][1]

    print("main log ordering regression: PASS")


if __name__ == "__main__":
    main()
