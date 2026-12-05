#!/usr/bin/env python3
"""
opt_leaderboard.py - Optimization-case score/correctness dashboard.

This is the decision tool for improving optimization score.  It measures each
public optimization case's prompt-level cost on the original netlist and on the
current engine output, plus reload/equivalence status and runtime when requested.

Default mode reads existing testcases/cases/<case>_out.v files.  Use
--run-engine to regenerate outputs in scratch directories with the current code
(router_only, no LLM/network).  The script writes results/opt_leaderboard.{md,csv}.
"""
from __future__ import annotations

import argparse
import csv
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from typing import List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, ".."))
CASES = os.path.join(REPO, "testcases", "cases")
MAIN = os.path.join(REPO, "cada1043", "src", "main.py")
RESULTS = os.path.join(REPO, "results")
SRC = os.path.join(REPO, "cada1043", "src")
sys.path.insert(0, SRC)
sys.path.insert(0, HERE)
import analysis as cada_an  # noqa: E402
import optimize as cada_opt  # noqa: E402
import router  # noqa: E402
import tools as cada_tools  # noqa: E402
from agent import Agent  # noqa: E402
from tools import Context  # noqa: E402
import indep  # noqa: E402


CFG = 'provider: "openai"\nagent:\n  mode: "router_only"\n'


@dataclass(frozen=True)
class OptCase:
    case: str
    metric: str
    prompt: str
    note: str = ""


OPT_CASES = [
    OptCase("test22", "max_depth", "Reduce critical path depth"),
    OptCase("test23", "max_depth", "Reduce critical path depth"),
    OptCase("test24", "max_depth", "Minimize maximum path depth"),
    OptCase("test25", "max_depth", "Depth optimize, preserve basis constraint"),
    OptCase("test26", "max_depth", "Depth optimize, preserve cone basis"),
    OptCase("test27", "max_depth", "Minimize max depth with AND/NOT constraint"),
    OptCase("test28", "max_depth", "Minimize max depth after AND/NOT remap"),
    OptCase("test29", "max_depth", "Minimize critical path depth"),
    OptCase("test30", "max_depth", "Minimize critical path depth"),
    OptCase("test33", "cone:n8", "Optimize depth of cone n8"),
    OptCase("test36", "gates", "Fanout buffer insertion cost = gate count"),
    OptCase("test38", "gates", "Reset fanout buffering plus cleanup"),
    OptCase("test40", "cone:n14", "Optimize depth of cone n14"),

    # The entries above were written for the pre-2026-08-13 testcases.  The
    # official 08/13 release rewrote test26-40 and added test41-91, so the set
    # of cases that actually carry a cost function changed.  Grepping the 91
    # released prompts for "The cost function is" gives exactly twelve:
    #
    #   max_depth    test22 test23 test24 test27 test31 test35
    #                test39 test44 test49
    #   cone:n12[0]  test63
    #   cone:n14     test90
    #   gates        test72
    #
    # test22/23/24/27 are already listed above; the remaining eight were being
    # dropped silently, because --cases only filters this table and says
    # nothing about names it does not recognise.  The older entries are left
    # in place: several of them no longer carry a cost function under the new
    # testcases, so they simply report a zero delta rather than a regression.
    OptCase("test31", "max_depth",
            "Depth restructuring, cone of n8[0] stays NOR/NOT"),
    OptCase("test35", "max_depth",
            "Depth optimize, cone of n2281 stays AND/OR/NOT"),
    OptCase("test39", "max_depth", "Minimize max depth, netlist stays AND/NOT"),
    OptCase("test44", "max_depth", "Minimize critical path, netlist stays AND/NOT"),
    OptCase("test49", "max_depth", "Minimize critical path, netlist stays AND/NOT"),
    OptCase("test63", "cone:n12[0]",
            "Optimize depth of cone n12[0], cone stays NAND/NOT"),
    OptCase("test72", "gates",
            "Buffer insertion to max fanout 16, cost = total gate count"),
    OptCase("test90", "cone:n14",
            "Optimize depth of cone n14, netlist stays NAND/NOT"),
]


@dataclass
class Row:
    case: str
    metric: str
    orig_cost: Optional[int]
    out_cost: Optional[int]
    delta: Optional[int]
    pct: str
    orig_gates: Optional[int]
    out_gates: Optional[int]
    gate_delta: Optional[int]
    reload: str
    equiv: str
    secs: str
    output: str
    note: str


@dataclass
class EventRow:
    case: str
    q: int
    tool: str
    metric: str
    before_cost: str
    after_cost: str
    cost_delta: str
    before_depth: int
    after_depth: int
    depth_delta: int
    before_gates: int
    after_gates: int
    gate_delta: int
    status: str
    prompt: str
    answer: str


def _comb_gate_count(nl: indep.Netlist) -> int:
    c = nl.gate_counts()
    return sum(v for k, v in c.items() if k != "dff")


def _cost(nl: indep.Netlist, metric: str) -> int:
    if metric == "max_depth":
        return nl.max_comb_depth()
    if metric == "gates":
        return _comb_gate_count(nl)
    if metric.startswith("cone:"):
        return _directed_cone_depth(nl, metric.split(":", 1)[1])
    raise ValueError("unknown metric " + metric)


def _directed_cone_depth(nl: indep.Netlist, net: str) -> int:
    """Unqualified logic-cone depth: PI/DFF.Q sources look downstream;
    sink/internal nets look upstream.  Mirrors the engine's B1 policy."""
    pis, _ = nl.port_bits()
    qnets = {d.q for d in nl.dffs}
    if net not in set(pis) | qnets:
        return nl.comb_depth(net)

    cl = nl._comb_loads()
    memo = {}

    def depth_from(n: str) -> int:
        if n in memo:
            return memo[n]
        best = 0
        for gi in cl.get(n, ()):
            g = nl.gates[gi]
            best = max(best, 1 + depth_from(g.out))
        memo[n] = best
        return best

    return depth_from(net)


def _stage(case: str, scratch: str) -> None:
    cdir = os.path.join(CASES, case)
    dst = os.path.join(scratch, "testcase", case)
    os.makedirs(dst, exist_ok=True)
    shutil.copy(os.path.join(cdir, case + ".v"), os.path.join(dst, case + ".v"))
    with open(os.path.join(scratch, "cfg.yaml"), "w", encoding="utf-8") as fh:
        fh.write(CFG)


def _prompt_cost(design, tool: str, args: dict) -> tuple[str, Optional[int]]:
    if design is None:
        return "", None
    metric = ""
    try:
        if tool == "optimize":
            m = args.get("metric", "depth")
            cone = args.get("cone")
            metric = "{}{}".format(m, ":{}".format(cone) if cone else "")
            if m == "gates":
                return metric, cada_opt.cost_gates(design)
            return metric, cada_opt.cost_depth(design, cone)
        if tool in ("limit_fanout", "dedicated_buffers"):
            return "gates", cada_opt.cost_gates(design)
        if tool in ("remap_basis", "decompose", "collapse_inverters",
                    "merge_duplicates", "sweep_dangling", "propagate_constants"):
            return "full_depth", cada_opt.cost_depth(design)
    except Exception:
        return metric or tool, None
    return metric or tool, None


def _replay_events(case: str, timeout: float = 1000.0) -> List[EventRow]:
    """Replay one testcase in-process and record every mutating operation."""
    scratch = tempfile.mkdtemp(prefix="optevents_" + case + "_")
    rows: List[EventRow] = []
    try:
        _stage(case, scratch)
        roots = [scratch, os.path.join(scratch, "testcase"),
                 os.path.join(scratch, "testcases"),
                 os.path.join(scratch, "testcases", "cases"), "."]
        ctx = Context(work_dir=scratch, search_roots=roots)
        ag = Agent(ctx, llm=None, mode="router_only")
        prompt_path = os.path.join(CASES, case, "prompt.txt")
        lines = [ln.strip().lstrip("\ufeff") for ln in
                 open(prompt_path, encoding="utf-8", errors="replace")
                 if ln.strip()]
        start = time.time()
        for q, line in enumerate(lines, 1):
            if time.time() - start > timeout:
                rows.append(EventRow(case, q, "TIMEOUT", "", "", "", "",
                                     0, 0, 0, 0, 0, 0, "timeout", line, ""))
                break
            dec = router.route(line)
            tool = dec[0] if dec else ""
            args = dec[1] if dec else {}
            is_mut = bool(tool and tool in cada_tools._MUTATING_TOOLS and ctx.design is not None)
            if is_mut:
                before_cost_metric, before_cost = _prompt_cost(ctx.design, tool, args)
                before_depth = cada_an.max_comb_depth_full(ctx.design)
                before_gates = ctx.design.total_gate_count()
            ans = ag.handle(line)
            if is_mut:
                after_cost_metric, after_cost = _prompt_cost(ctx.design, tool, args)
                after_depth = cada_an.max_comb_depth_full(ctx.design)
                after_gates = ctx.design.total_gate_count()
                metric = before_cost_metric or after_cost_metric or tool
                if before_cost is None or after_cost is None:
                    bcost = acost = cdelta = ""
                else:
                    bcost = str(before_cost)
                    acost = str(after_cost)
                    cdelta = str(before_cost - after_cost)
                status = "ok"
                if ans.startswith("Unable") or "Internal error" in ans:
                    status = "error"
                rows.append(EventRow(
                    case, q, tool, metric, bcost, acost, cdelta,
                    before_depth, after_depth, before_depth - after_depth,
                    before_gates, after_gates, after_gates - before_gates,
                    status, line[:90], ans.replace("\n", " ")[:140]))
        return rows
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _run_engine(case: str, timeout: float) -> tuple[str, float, str]:
    scratch = tempfile.mkdtemp(prefix="optlead_" + case + "_")
    try:
        _stage(case, scratch)
        prompt_path = os.path.join(CASES, case, "prompt.txt")
        prompt = open(prompt_path, encoding="utf-8", errors="replace").read()
        t0 = time.time()
        proc = subprocess.run(
            [sys.executable, MAIN, "-config", os.path.join(scratch, "cfg.yaml")],
            input=prompt, cwd=scratch, capture_output=True, text=True,
            timeout=timeout,
        )
        secs = time.time() - t0
        out = os.path.join(scratch, case + "_out.v")
        kept = os.path.join(tempfile.mkdtemp(prefix="optlead_out_"), case + "_out.v")
        if os.path.isfile(out):
            shutil.copy(out, kept)
        status = "ok" if proc.returncode == 0 else "exit{}".format(proc.returncode)
        if "Internal error:" in proc.stdout:
            status = "internal-error"
        if proc.stderr and "Traceback" in proc.stderr:
            status = "traceback"
        return kept, secs, status
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _existing_output(case: str) -> str:
    return os.path.join(CASES, case + "_out.v")


def _dff_sets_match(a: indep.Netlist, b: indep.Netlist) -> bool:
    return {d.name for d in a.dffs} == {d.name for d in b.dffs}


def _formal_equiv(vpath: str, out_path: str,
                  dff_sets_match: bool) -> tuple[str, str]:
    """Escalate an equiv=review/NO quick verdict to formal proof.

    Same DFF boundary -> combinational by-name miter.  Changed DFF set -> true
    sequential equivalence.  This is an optional leaderboard-only path; the
    contest engine itself stays dependency-free at runtime."""
    try:
        if dff_sets_match:
            import yosys_verify
            return yosys_verify.verify_equiv(vpath, out_path)
        import seq_verify
        return seq_verify.verify_seq_equiv(vpath, out_path)
    except Exception as exc:
        return "inconclusive", "formal verifier failed: {}".format(exc)


def _measure(oc: OptCase, run_engine: bool, timeout: float,
             formal_equiv: bool = False) -> Row:
    vpath = os.path.join(CASES, oc.case, oc.case + ".v")
    orig = indep.parse_file(vpath)
    orig_cost = _cost(orig, oc.metric)
    orig_gates = _comb_gate_count(orig)
    secs = ""
    run_status = ""
    out_path = ""

    if run_engine:
        out_path, sec, run_status = _run_engine(oc.case, timeout)
        secs = "{:.2f}".format(sec)
    else:
        out_path = _existing_output(oc.case)

    if not os.path.isfile(out_path):
        return Row(oc.case, oc.metric, orig_cost, None, None, "", orig_gates,
                   None, None, "missing", "n/a", secs, out_path,
                   oc.note or run_status or "no output netlist")

    try:
        out = indep.parse_file(out_path)
        reload = "OK"
    except Exception as exc:
        return Row(oc.case, oc.metric, orig_cost, None, None, "", orig_gates,
                   None, None, "FAIL", "n/a", secs, out_path,
                   "parse output failed: {}".format(exc))

    out_cost = _cost(out, oc.metric)
    out_gates = _comb_gate_count(out)
    delta = orig_cost - out_cost
    pct = "{:+.1f}%".format((100.0 * delta / orig_cost) if orig_cost else 0.0)
    eq = indep.equiv(orig, out)
    if eq.equivalent is True:
        equiv = "yes"
    elif eq.equivalent is False:
        equiv = "NO"
    else:
        equiv = "review"
    note = oc.note
    if run_status and run_status != "ok":
        note = (note + "; " if note else "") + run_status
    if equiv != "yes":
        quick_detail = eq.detail[:120]
        if formal_equiv:
            fv, fd = _formal_equiv(vpath, out_path, _dff_sets_match(orig, out))
            if fv == "equivalent":
                equiv = "yes"
                note = (note + "; " if note else "") + "formal: {}".format(fd[:120])
            elif fv == "not_equivalent":
                equiv = "NO"
                note = (note + "; " if note else "") + "{}; formal: {}".format(
                    quick_detail, fd[:120])
            else:
                note = (note + "; " if note else "") + "{}; formal: {}".format(
                    quick_detail, fd[:120])
        else:
            note = (note + "; " if note else "") + quick_detail
    return Row(oc.case, oc.metric, orig_cost, out_cost, delta, pct, orig_gates,
               out_gates, out_gates - orig_gates, reload, equiv, secs,
               out_path, note)


def _fmt(v) -> str:
    return "" if v is None else str(v)


def _write(rows: List[Row]) -> None:
    os.makedirs(RESULTS, exist_ok=True)
    csv_path = os.path.join(RESULTS, "opt_leaderboard.csv")
    md_path = os.path.join(RESULTS, "opt_leaderboard.md")
    fields = ["case", "metric", "orig_cost", "out_cost", "delta", "pct",
              "orig_gates", "out_gates", "gate_delta", "reload", "equiv",
              "secs", "note"]
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(fields)
        for r in rows:
            w.writerow([getattr(r, f) for f in fields])

    lines = ["# Optimization Leaderboard", "",
             "| case | metric | orig | current | delta | pct | gates | equiv | secs | note |",
             "|---|---|---:|---:|---:|---:|---:|---|---:|---|"]
    for r in rows:
        gates = ""
        if r.orig_gates is not None and r.out_gates is not None:
            gates = "{}->{} ({:+d})".format(r.orig_gates, r.out_gates,
                                            r.gate_delta or 0)
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            r.case, r.metric, _fmt(r.orig_cost), _fmt(r.out_cost),
            _fmt(r.delta), r.pct, gates, r.equiv, r.secs, r.note.replace("|", "/")))
    improved = sum(1 for r in rows if r.delta is not None and r.delta > 0)
    same = sum(1 for r in rows if r.delta == 0)
    worse = sum(1 for r in rows if r.delta is not None and r.delta < 0)
    bad_eq = [r.case for r in rows if r.equiv not in ("yes", "n/a")]
    lines += ["", "## Summary", "",
              "- cases: {}".format(len(rows)),
              "- cost improved / same / worse: {} / {} / {}".format(improved, same, worse),
              "- equivalence issues: {}".format(", ".join(bad_eq) if bad_eq else "none")]
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print("wrote", md_path)
    print("wrote", csv_path)


def _write_events(rows: List[EventRow]) -> None:
    os.makedirs(RESULTS, exist_ok=True)
    csv_path = os.path.join(RESULTS, "opt_events.csv")
    md_path = os.path.join(RESULTS, "opt_events.md")
    fields = ["case", "q", "tool", "metric", "before_cost", "after_cost",
              "cost_delta", "before_depth", "after_depth", "depth_delta",
              "before_gates", "after_gates", "gate_delta", "status",
              "prompt", "answer"]
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(fields)
        for r in rows:
            w.writerow([getattr(r, f) for f in fields])

    lines = ["# Optimization / Mutation Events", "",
             "| case | q | tool | metric | cost | depth | gates | status | prompt |",
             "|---|---:|---|---|---:|---:|---:|---|---|"]
    for r in rows:
        cost = ""
        if r.before_cost:
            cost = "{}->{} ({})".format(r.before_cost, r.after_cost, r.cost_delta)
        depth = "{}->{} ({:+d})".format(r.before_depth, r.after_depth, r.depth_delta)
        gates = "{}->{} ({:+d})".format(r.before_gates, r.after_gates, r.gate_delta)
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            r.case, r.q, r.tool, r.metric, cost, depth, gates, r.status,
            r.prompt.replace("|", "/")))
    bad = [r for r in rows if r.status != "ok"]
    lines += ["", "## Summary", "",
              "- events: {}".format(len(rows)),
              "- non-ok events: {}".format(len(bad))]
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print("wrote", md_path)
    print("wrote", csv_path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Optimization leaderboard")
    ap.add_argument("--run-engine", action="store_true",
                    help="regenerate each output in scratch with current engine")
    ap.add_argument("--events", action="store_true",
                    help="replay prompts and record every mutating request")
    ap.add_argument("--cases", default="",
                    help="comma-separated subset, e.g. test22,test30")
    ap.add_argument("--timeout", type=float, default=900.0)
    ap.add_argument("--formal-equiv", action="store_true",
                    help="use Yosys/ABC formal fallback for equiv=review/NO rows")
    args = ap.parse_args(argv)

    selected = set(x.strip() for x in args.cases.split(",") if x.strip())
    cases = [c for c in OPT_CASES if not selected or c.case in selected]
    if args.events:
        event_rows: List[EventRow] = []
        for c in cases:
            event_rows.extend(_replay_events(c.case, timeout=args.timeout))
        print("%-7s %3s %-18s %-12s %-12s %-12s %s" %
              ("case", "q", "tool", "metric", "cost", "depth", "prompt"))
        for r in event_rows:
            cost = "" if not r.before_cost else "{}->{} ({})".format(
                r.before_cost, r.after_cost, r.cost_delta)
            depth = "{}->{} ({:+d})".format(r.before_depth, r.after_depth,
                                            r.depth_delta)
            print("%-7s %3d %-18s %-12s %-12s %-12s %s" %
                  (r.case, r.q, r.tool, r.metric, cost, depth, r.prompt[:54]))
        _write_events(event_rows)
        return 1 if any(r.status != "ok" for r in event_rows) else 0

    rows = [_measure(c, args.run_engine, args.timeout,
                     formal_equiv=args.formal_equiv) for c in cases]

    print("%-7s %-10s %8s %8s %8s %8s %-6s %s" %
          ("case", "metric", "orig", "current", "delta", "gates", "equiv", "note"))
    for r in rows:
        gates = "" if r.gate_delta is None else "{:+d}".format(r.gate_delta)
        print("%-7s %-10s %8s %8s %8s %8s %-6s %s" %
              (r.case, r.metric, _fmt(r.orig_cost), _fmt(r.out_cost),
               _fmt(r.delta), gates, r.equiv, r.note))
    _write(rows)
    return 1 if any(r.equiv == "NO" for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
