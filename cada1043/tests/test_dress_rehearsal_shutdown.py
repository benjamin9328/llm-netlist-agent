#!/usr/bin/env python3
"""Regression tests for dress-rehearsal process shutdown handling."""

import os
import queue
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "harness"))

import dress_rehearsal as dr  # noqa: E402


def _delayed_exit(seconds: float) -> subprocess.Popen:
    code = (
        "import sys,time; "
        "sys.stdin.read(); "
        "time.sleep({!r})"
    ).format(seconds)
    return subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def main():
    failures = []

    proc = _delayed_exit(0.15)
    rc, killed, grace = dr._close_stdin_and_wait(
        proc, completed_all_requests=True,
        completed_timeout=1.0, failed_timeout=0.05, killed_timeout=1.0)
    if rc != 0 or killed or grace != 1.0:
        failures.append(("completed-case grace", rc, killed, grace))

    proc = _delayed_exit(1.0)
    start = time.monotonic()
    rc, killed, grace = dr._close_stdin_and_wait(
        proc, completed_all_requests=False,
        completed_timeout=1.0, failed_timeout=0.05, killed_timeout=1.0)
    elapsed = time.monotonic() - start
    if not killed or grace != 0.05 or elapsed >= 0.8:
        failures.append(("failed-case prompt kill", rc, killed, grace, elapsed))

    if dr.COMPLETED_CASE_EXIT_GRACE_S <= dr.FAILED_CASE_EXIT_GRACE_S:
        failures.append((
            "default grace ordering",
            dr.COMPLETED_CASE_EXIT_GRACE_S,
            dr.FAILED_CASE_EXIT_GRACE_S,
        ))

    outq = queue.Queue()
    outq.put("#RESPONSE 7\n")
    outq.put("done\n")
    outq.put("#END 7\n")
    ok, note, lines = dr._wait_end(outq, 7, timeout=None)
    if not ok or note or lines[-1] != "#END 7":
        failures.append(("unlimited request wait", ok, note, lines))

    if dr._official_timeout(
            "Provide a complete enumeration of paths between a and z.") != 300.0:
        failures.append(("analysis official timeout",))
    if dr._official_timeout("Please load the design from top.v.") != 60.0:
        failures.append(("basic-operation official timeout",))

    root = tempfile.mkdtemp(prefix="dress_scratch_root_test_")
    try:
        scratch, _ = dr._stage(
            "test01", "router_only", "none", False, scratch_root=root)
        if os.path.dirname(scratch) != root \
                or not os.path.isfile(os.path.join(scratch, "cfg.yaml")):
            failures.append(("scratch root", root, scratch))
    finally:
        shutil.rmtree(root, ignore_errors=True)

    if failures:
        print("FAILURES ({}):".format(len(failures)))
        for item in failures:
            print("  ", item)
        sys.exit(1)
    print("dress-rehearsal shutdown grace regression OK.")


if __name__ == "__main__":
    main()
