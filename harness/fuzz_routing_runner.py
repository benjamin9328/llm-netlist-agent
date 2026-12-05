#!/usr/bin/env python3
"""
fuzz_routing_runner.py - dry-run routing/arbitration fuzz harness.

It loads the testcase design for slot validation, asks the selected provider for
tool choices, runs the same arbitration logic as Agent.handle(), then stops
before tools.dispatch().  No netlist mutation, ABC, CEC, or Verilog writing is
performed.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import Counter, defaultdict
from typing import Dict, List, Optional, Tuple

REPO = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
SRC = os.path.join(REPO, "cada1043", "src")
CASES = os.path.join(REPO, "testcases", "cases")
sys.path.insert(0, SRC)

from agent import Agent  # noqa: E402
from config import load_config  # noqa: E402
from llm_client import LLMClient  # noqa: E402
from tools import Context, TOOL_SCHEMAS  # noqa: E402
from verilog_reader import parse_file  # noqa: E402
import router  # noqa: E402


def _load_dotenv() -> None:
    path = os.path.join(REPO, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _read_csv(path: str) -> List[Dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


_DESIGN_CACHE = {}


def _ctx_for_case(case: str, preload: bool = True) -> Context:
    work = os.path.join(CASES, case)
    ctx = Context(work_dir=work, search_roots=[work, CASES, REPO])
    path = os.path.join(work, f"{case}.v")
    if preload and os.path.exists(path):
        if case not in _DESIGN_CACHE:
            _DESIGN_CACHE[case] = parse_file(path)
        # Dry-run routing never dispatches mutating tools, so validation can
        # safely read the cached design directly.  Cloning large public cases
        # per paraphrase dominated batch fuzz runtime.
        d = _DESIGN_CACHE[case]
        ctx.design = d
        ctx.original = d
    ctx.case_name = case
    return ctx


def _make_agent(provider: str, ctx: Context) -> Agent:
    if provider == "router_only":
        return Agent(ctx, llm=None, mode="router_only")
    cfg = load_config(os.path.join(REPO, "cada1043", "config.yaml"))
    cfg["provider"] = provider
    return Agent(ctx, llm=LLMClient(cfg), mode="llm_first")


def _tool_required(tool: str) -> List[str]:
    for t in TOOL_SCHEMAS:
        if t["name"] == tool:
            return list(t.get("parameters", {}).get("required", []))
    return []


def _validate(decision, ctx: Context) -> str:
    if not decision:
        return "no_decision"
    tool, args = decision
    args = args or {}
    missing = [k for k in _tool_required(tool)
               if str(args.get(k, "")).strip() == ""]
    if missing:
        return "missing_required:" + ",".join(missing)
    if tool not in {"begin_testcase", "load_design"} and ctx.design is None:
        return "design_not_loaded"
    d = ctx.design
    if d is not None:
        for key in ("net", "src", "dst", "cone", "wire", "a", "b", "z",
                    "out", "in", "in_a", "in_b", "clk"):
            val = args.get(key)
            if val and isinstance(val, str):
                # Gate arguments are checked separately; everything else here
                # should be a known net/port bit unless the prompt explicitly
                # names a future output file.
                if key == "cone" and val == "":
                    continue
                if val not in d.wires and val not in d.inputs and val not in d.outputs:
                    return "unknown_net:{}={}".format(key, val)
        gate = args.get("gate") or args.get("old")
        if gate and tool in {"gate_info", "gates_driven_by",
                             "immediate_successors", "rename_gate"}:
            if gate not in d.gates:
                return "unknown_gate:" + str(gate)
    return "ok"


def _compare_intent(decision, gold: str) -> bool:
    return bool(decision and decision[0] == gold)


def _slot_matches(actual: str, expected: str) -> bool:
    expected = (expected or "ok").strip()
    if expected == "ok":
        return actual == "ok"
    return actual.startswith(expected)


def _safe_json(raw: str) -> Dict:
    try:
        obj = json.loads(raw or "{}")
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _run_row(row: Dict[str, str], provider: str) -> Dict[str, str]:
    preload = row.get("preload", "1").strip().lower() not in {
        "0", "false", "no", "n"}
    ctx = _ctx_for_case(row["case"], preload=preload)
    if str(row.get("state_last_value", "")).strip():
        try:
            ctx.last_value = int(str(row.get("state_last_value")).strip())
        except ValueError:
            ctx.last_value = None
    if str(row.get("state_last_report_count", "")).strip():
        try:
            n = int(str(row.get("state_last_report_count")).strip())
            ctx.last_report = ["item{}".format(i) for i in range(n)]
        except ValueError:
            ctx.last_report = []
    if str(row.get("state_last_transform", "")).strip().lower() in {
            "1", "true", "yes", "y"}:
        ctx.last_pre = ctx.design
    ag = _make_agent(provider, ctx)
    prompt = row["prompt"]
    gold = row["gold_intent"]

    router_dec, router_confidence = router.route_with_confidence(prompt)
    llm_dec = None
    source = "router_only"
    meta = {}
    if provider != "router_only" and ag.llm and ag.llm.available():
        llm_dec = ag._ask_llm(prompt)
        if router_dec is None:
            final_dec = llm_dec
            source = "llm_ok" if llm_dec else "unrecognized"
        else:
            final_dec, source, meta = ag._arbitrate_llm_router(
                prompt, llm_dec, router_dec, router_confidence)
    else:
        final_dec = router_dec

    usage = getattr(ag.llm, "usage", {}) if ag.llm else {}
    slot_status = _validate(final_dec, ctx)
    expected_slot = row.get("expected_slot_status", "ok") or "ok"
    intent_ok = _compare_intent(final_dec, gold)
    slot_ok = _slot_matches(slot_status, expected_slot)
    return {
        "provider": provider,
        "case": row["case"],
        "family": row.get("family", ""),
        "strategy": row.get("strategy", ""),
        "prompt": prompt,
        "gold_intent": gold,
        "gold_args": row.get("gold_args", ""),
        "router_intent": router_dec[0] if router_dec else "",
        "router_args": json.dumps(router_dec[1] if router_dec else {},
                                  sort_keys=True),
        "llm_intent": llm_dec[0] if llm_dec else "",
        "llm_args": json.dumps(llm_dec[1] if llm_dec else {},
                               sort_keys=True),
        "final_intent": final_dec[0] if final_dec else "",
        "final_args": json.dumps(final_dec[1] if final_dec else {},
                                 sort_keys=True),
        "routing_path": source,
        "router_confidence": router_confidence,
        "router_ok": str(_compare_intent(router_dec, gold)),
        "llm_ok": str(_compare_intent(llm_dec, gold)) if provider != "router_only" else "",
        "final_ok": str(intent_ok),
        "slot_status": slot_status,
        "expected_slot_status": expected_slot,
        "slot_ok": str(slot_ok),
        "verdict_ok": str(intent_ok and slot_ok),
        "llm_error": getattr(ag.llm, "last_error", "") if ag.llm else "",
        "llm_cost": str(usage.get("cost", "")),
        "llm_prompt_tokens": str(usage.get("prompt_tokens", "")),
        "llm_cache_read_tokens": str(usage.get("cache_read_input_tokens", "")),
    }


def _write(path: str, rows: List[Dict[str, str]]) -> None:
    fields = [
        "provider", "case", "family", "strategy", "gold_intent",
        "router_intent", "llm_intent", "final_intent", "routing_path",
        "router_confidence", "router_ok", "llm_ok", "final_ok", "slot_status",
        "expected_slot_status", "slot_ok", "verdict_ok", "llm_error",
        "llm_cost", "llm_prompt_tokens", "llm_cache_read_tokens",
        "gold_args", "router_args", "llm_args", "final_args", "prompt",
    ]
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        wr.writeheader()
        wr.writerows(rows)


def _summary(rows: List[Dict[str, str]]) -> str:
    lines = ["# Fuzz Routing Summary", ""]
    for provider in sorted({r["provider"] for r in rows}):
        pr = [r for r in rows if r["provider"] == provider]
        lines.append(f"## {provider}")
        lines.append(f"- rows: {len(pr)}")
        for col in ("router_ok", "llm_ok", "final_ok", "verdict_ok"):
            vals = [r for r in pr if r.get(col) != ""]
            ok = sum(1 for r in vals if r[col] == "True")
            if vals:
                lines.append(f"- {col}: {ok}/{len(vals)} ({100*ok/len(vals):.1f}%)")
        lines.append("- by family:")
        fams = defaultdict(list)
        for r in pr:
            fams[r["family"]].append(r)
        for fam, fr in sorted(fams.items()):
            ok = sum(1 for r in fr if r["verdict_ok"] == "True")
            lines.append(f"  - {fam}: final {ok}/{len(fr)}")
        bad = [r for r in pr if r["verdict_ok"] != "True"]
        if bad:
            lines.append("- failures:")
            for r in bad[:50]:
                lines.append(
                    f"  - {r['case']} {r['family']}: gold={r['gold_intent']} "
                    f"router={r['router_intent']} llm={r['llm_intent']} "
                    f"final={r['final_intent']} path={r['routing_path']} "
                    f"slot={r['slot_status']} expected_slot={r['expected_slot_status']} "
                    f"prompt={r['prompt'][:100]}"
                )
        lines.append("")
    return "\n".join(lines) + "\n"


def main() -> int:
    _load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="fuzz/paraphrases.csv")
    ap.add_argument("--providers", default="router_only")
    ap.add_argument("--out-dir", default="results/fuzz_routing")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    base_rows = _read_csv(args.input)
    if args.limit:
        base_rows = base_rows[:args.limit]
    out_rows: List[Dict[str, str]] = []
    for provider in [p.strip() for p in args.providers.split(",") if p.strip()]:
        for row in base_rows:
            out_rows.append(_run_row(row, provider))

    os.makedirs(args.out_dir, exist_ok=True)
    csv_path = os.path.join(args.out_dir, "results.csv")
    _write(csv_path, out_rows)
    summary = _summary(out_rows)
    with open(os.path.join(args.out_dir, "summary.md"), "w", encoding="utf-8") as fh:
        fh.write(summary)
    print(summary)
    print("wrote", os.path.abspath(csv_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
