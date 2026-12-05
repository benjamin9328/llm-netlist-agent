#!/usr/bin/env python3
"""
answer_key.py - self-test answer KEY for ANALYSIS questions.

Drives every public prompt through the engine in-process (deterministic router,
no LLM) and records the engine's answer to each ANALYSIS question (counts, depth,
fanout, cones, paths, equivalence, boolean, ... -- everything that is not a
mutating transform or an I/O op).  The recorded answers are the regression-locked
key in results/answer_key.json.

CORRECTNESS backing: the underlying analysis capabilities are independently
cross-validated by harness/crosscheck_analysis.py (engine vs indep on
counts/cones/depths/fanout/paths) and harness/answer_verify.py (boolean / constant
/ symmetric / depends vs an independent oracle).  Those must pass for the key to
be trusted as correct; THIS tool then locks the specific per-question answers so a
future change cannot silently alter them.

Modes:
  (default)   compute current answers; if a key exists, diff and report changes
              (regression check) WITHOUT overwriting; else write the initial key.
  --update    overwrite the stored key with the current answers.
  --cases     comma-separated case subset for faster regression checks.
"""
import json
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "cada1043", "src")
sys.path.insert(0, SRC)

import router                       # noqa: E402
import tools                        # noqa: E402
from agent import Agent             # noqa: E402
from tools import Context           # noqa: E402

CASES = os.path.join(ROOT, "testcases", "cases")
KEY = os.path.join(ROOT, "results", "answer_key.json")
_IO = {"begin_testcase", "load_design", "write_design"}


def _norm(ans: str) -> str:
    """Stabilise an answer for regression diffing: collapse whitespace and
    redact volatile file paths (large lists/enumerations spill to a file)."""
    ans = re.sub(r"'[^']*\.(txt|v)'", "'<FILE>'", ans)
    return re.sub(r"\s+", " ", ans).strip()


def _is_analysis(tool):
    return (tool is not None and tool not in _IO
            and tool not in tools._MUTATING_TOOLS)


def compute(selected=None):
    """{case: [ {q, tool, line, answer} ]} for every analysis question."""
    out = {}
    cases = sorted(d for d in os.listdir(CASES)
                   if d.startswith("test") and
                   os.path.isdir(os.path.join(CASES, d)))
    if selected:
        cases = [c for c in cases if c in selected]
    for case in cases:
        tdir = os.path.join(CASES, case)
        prompt = os.path.join(tdir, "prompt.txt")
        if not os.path.isfile(prompt):
            continue
        lines = [ln.strip().lstrip("﻿")
                 for ln in open(prompt, encoding="utf-8") if ln.strip()]
        tmp = tempfile.mkdtemp(prefix="key_" + case + "_")
        for layout in ("testcase", os.path.join("testcases", "cases")):
            shutil.copytree(tdir, os.path.join(tmp, layout, case))
        old = os.getcwd()
        os.chdir(tmp)
        try:
            ag = Agent(Context(work_dir=tmp,
                               search_roots=[tmp, os.path.join(tmp, "testcase"),
                                             os.path.join(tmp, "testcases", "cases")]),
                       llm=None, mode="router_only")
            recs = []
            for q, ln in enumerate(lines, 1):
                dec = router.route(ln)
                tool = dec[0] if dec else None
                try:
                    ans = ag.handle(ln)       # always run (advances state)
                except Exception as exc:
                    ans = "ERR " + str(exc)
                if _is_analysis(tool):
                    recs.append({"q": q, "tool": tool, "line": ln[:70],
                                 "answer": _norm(ans)})
            out[case] = recs
        finally:
            os.chdir(old)
            shutil.rmtree(tmp, ignore_errors=True)
    return out


def _args(argv):
    update = "--update" in argv
    selected = set()
    i = 0
    while i < len(argv):
        if argv[i] == "--cases":
            i += 1
            if i >= len(argv):
                raise SystemExit("--cases requires a comma-separated value")
            selected = set(x.strip() for x in argv[i].split(",") if x.strip())
        i += 1
    if update and selected:
        raise SystemExit("--update cannot be combined with --cases")
    return update, selected


def main():
    update, selected = _args(sys.argv[1:])
    cur = compute(selected)
    n = sum(len(v) for v in cur.values())

    if not os.path.isfile(KEY) or update:
        os.makedirs(os.path.dirname(KEY), exist_ok=True)
        with open(KEY, "w", encoding="utf-8") as fh:
            json.dump(cur, fh, indent=1, sort_keys=True)
        print("%s answer key with %d analysis answers across %d cases."
              % ("updated" if update else "recorded initial", n, len(cur)))
        print("wrote", KEY)
        print("NOTE: correctness backing -> run harness/crosscheck_analysis.py "
              "and harness/answer_verify.py (must pass).")
        return 0

    stored = json.load(open(KEY, encoding="utf-8"))
    changed = []
    for case, recs in cur.items():
        old = {r["q"]: r for r in stored.get(case, [])}
        for r in recs:
            o = old.get(r["q"])
            if o is None:
                changed.append((case, r["q"], "NEW", "", r["answer"][:50]))
            elif o["answer"] != r["answer"]:
                changed.append((case, r["q"], r["tool"],
                                o["answer"][:40], r["answer"][:40]))
    print("checked %d analysis answers across %d cases against the key."
          % (n, len(cur)))
    if changed:
        print("CHANGED vs key (%d) -- a regression OR an intended update "
              "(re-run with --update if intended):" % len(changed))
        for c in changed[:40]:
            print("  ", c)
        return 1
    print("all analysis answers match the recorded key. OK.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
