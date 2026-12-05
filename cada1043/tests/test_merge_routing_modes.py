#!/usr/bin/env python3
"""Regression coverage for structural vs functional duplicate merging."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import router  # noqa: E402
import tools  # noqa: E402
import transforms as tr  # noqa: E402
from netlist import Design  # noqa: E402


STRUCTURAL = [
    "Merge all structural duplicates in this design.",
    "Deduplicate gates with the same type and the same inputs.",
    "Fold gates that have identical fanins onto one instance.",
    "Share common subexpressions wherever they occur.",
    "Remove duplicate gate instances.",
    "Keep one copy of repeated logic cells.",
    "Merge redundant structural copies and keep only one.",
    "Gates built twice should share one representative.",
    "Combine same-structure gates.",
    ("Try to merge any pairs of gates in this design that compute the same "
     "Boolean function on the same inputs (structural duplicates)."),
    "Deduplicate redundant gates.",
]

FUNCTIONAL = [
    "Combine functionally equivalent gates into a single instance each.",
    "Merge logically equivalent gates.",
    "Fold gates with the same Boolean function.",
    "Merge gates with identical behavior.",
    "Share equivalent logic regardless of its structure.",
    "Combine equivalent gates even if they are structurally different.",
    "Merge different structures that compute the same function.",
    "Deduplicate functionally identical logic.",
]

AMBIGUOUS_STRUCTURAL_DEFAULT = [
    "Merge duplicate gates.",
    "Deduplicate repeated gates.",
    "Remove redundant gates if possible.",
]

NOT_MERGE = [
    "Minimize gate count after deduplication.",
    "Reduce the depth of the deduplicated design.",
    "How many duplicate gates were merged?",
]


def main():
    failures = []

    for prompt in STRUCTURAL + AMBIGUOUS_STRUCTURAL_DEFAULT:
        got = router.route(prompt)
        expected = ("merge_duplicates", {"functional": False})
        if got != expected:
            failures.append((prompt, expected, got))

    for prompt in FUNCTIONAL:
        got = router.route(prompt)
        expected = ("merge_duplicates", {"functional": True})
        if got != expected:
            failures.append((prompt, expected, got))

    for prompt in NOT_MERGE:
        got = router.route(prompt)
        if got and got[0] == "merge_duplicates":
            failures.append((prompt, "not merge_duplicates", got))

    schema = next(item for item in tools.TOOL_SCHEMAS
                  if item["name"] == "merge_duplicates")
    props = schema["parameters"].get("properties", {})
    if props.get("functional", {}).get("type") != "boolean":
        failures.append(("schema", "optional boolean functional", props))
    if "functional" in schema["parameters"].get("required", []):
        failures.append(("schema", "functional must be optional", schema))

    called = []
    original = tr.merge_duplicates

    def capture(_design, functional):
        called.append(functional)
        return 0

    tr.merge_duplicates = capture
    try:
        ctx = tools.Context()
        ctx.design = Design()
        tools.t_merge_duplicates({}, ctx)
        tools.t_merge_duplicates({"functional": True}, ctx)
    finally:
        tr.merge_duplicates = original
    if called != [False, True]:
        failures.append(("backend default/override", [False, True], called))

    if failures:
        print("FAILURES ({}):".format(len(failures)))
        for failure in failures:
            print("  ", failure)
        return 1

    print("merge routing modes: PASS ({} structural/default, {} functional, "
          "{} negative)".format(
              len(STRUCTURAL) + len(AMBIGUOUS_STRUCTURAL_DEFAULT),
              len(FUNCTIONAL), len(NOT_MERGE)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
