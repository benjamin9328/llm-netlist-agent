#!/usr/bin/env python3
"""Dump routed scopes for public mutation/optimization prompts.

This is a lightweight audit for bugs where the prompt's objective scope and
hard-constraint scope get conflated, e.g. "optimize final-design depth while
keeping cone X in a basis".
"""
from __future__ import annotations

import csv
import json
import os
import sys
from typing import Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, ".."))
CASES = os.path.join(REPO, "testcases", "cases")
SRC = os.path.join(REPO, "cada1043", "src")
RESULTS = os.path.join(REPO, "results")
sys.path.insert(0, SRC)

import router  # noqa: E402
import tools  # noqa: E402


WATCH_TOOLS = set(tools._MUTATING_TOOLS) | {
    "cone_depth", "fanin_cone_count", "count_gates_by_type",
    "list_gates_of_type", "count_type_now",
}


def _args_summary(args: Dict) -> Dict:
    keys = [
        "metric", "cone", "keep_basis", "basis_cone", "basis", "type",
        "kind", "target", "old", "new", "net", "max_fanout", "path",
    ]
    return {k: args.get(k) for k in keys if k in args}


def collect() -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []
    for case in sorted(os.listdir(CASES)):
        prompt_path = os.path.join(CASES, case, "prompt.txt")
        if not os.path.isfile(prompt_path):
            continue
        with open(prompt_path, encoding="utf-8", errors="replace") as fh:
            lines = [ln.strip().lstrip("\ufeff") for ln in fh if ln.strip()]
        for q, line in enumerate(lines, 1):
            dec = router.route(line)
            if not dec:
                continue
            tool, args = dec
            if tool not in WATCH_TOOLS:
                continue
            summary = _args_summary(args)
            rows.append({
                "case": case,
                "q": str(q),
                "tool": tool,
                "metric": str(args.get("metric", "")),
                "cone": str(args.get("cone", "")),
                "keep_basis": str(args.get("keep_basis", "")),
                "basis_cone": str(args.get("basis_cone", "")),
                "basis": str(args.get("basis", "")),
                "args": json.dumps(summary, sort_keys=True),
                "prompt": line,
            })
    return rows


def main() -> int:
    rows = collect()
    os.makedirs(RESULTS, exist_ok=True)
    csv_path = os.path.join(RESULTS, "scope_audit.csv")
    md_path = os.path.join(RESULTS, "scope_audit.md")
    fields = ["case", "q", "tool", "metric", "cone", "keep_basis",
              "basis_cone", "basis", "args", "prompt"]
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields)
        wr.writeheader()
        wr.writerows(rows)
    lines = [
        "# Scope Audit", "",
        "| case | q | tool | metric | cone | keep_basis | basis_cone | basis | prompt |",
        "|---|---:|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        row = dict(r)
        row["prompt"] = row["prompt"].replace("|", "\\|")
        lines.append("| {case} | {q} | {tool} | {metric} | {cone} | "
                     "{keep_basis} | {basis_cone} | {basis} | {prompt} |"
                     .format(**row))
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print("wrote {}".format(csv_path))
    print("wrote {}".format(md_path))
    print("rows {}".format(len(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
