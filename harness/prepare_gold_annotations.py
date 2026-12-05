#!/usr/bin/env python3
"""
prepare_gold_annotations.py - merge multi-provider routing traces into a stable
gold-label worklist.

This is deliberately a data-prep/audit tool, not an automatic judge.  It
combines OpenAI and Anthropic rehearsal CSVs by (case, request_id), records each
model/router disagreement, and emits annotation CSVs whose gold_* columns must
be filled by an independent review pass.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Tuple


KEY = Tuple[str, str]


def _read_csv(path: str) -> List[Dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _write_csv(path: str, rows: Iterable[Dict[str, str]],
               fields: List[str]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        wr.writeheader()
        for row in rows:
            wr.writerow({k: row.get(k, "") for k in fields})


def _key(row: Dict[str, str]) -> KEY:
    return row.get("case", ""), row.get("request_id", "")


def _is_disagreement(row: Dict[str, str]) -> bool:
    if not row.get("router_intent") or not row.get("llm_intent"):
        return False
    return (row.get("router_intent") != row.get("llm_intent") or
            row.get("router_args") != row.get("llm_args"))


def _is_mutating_path(path: str) -> bool:
    return path in {
        "mutating_disagreement_router_guard",
        "router_mutation_confirmed_by_action",
        "router_mutation_confirmed_by_mode",
        "router_mutation_blocked_by_mode_query",
        "router_mutation_inconclusive_query_default",
        "llm_mutation_blocked_router_readonly",
    }


def _load_provider(path: str) -> Dict[KEY, Dict[str, str]]:
    rows = _read_csv(path)
    return {_key(r): r for r in rows}


def _provider_prefix(provider: str, row: Dict[str, str]) -> Dict[str, str]:
    keep = [
        "routing_path", "routed_intent", "routed_args", "router_intent",
        "router_args", "llm_intent", "llm_args", "confirmation_intent",
        "confirmation_args", "confirmation_order", "llm_error",
    ]
    out = {}
    for k in keep:
        out[f"{provider}_{k}"] = row.get(k, "")
    return out


def _parse_args(raw: str) -> str:
    if not raw:
        return ""
    try:
        return json.dumps(json.loads(raw), sort_keys=True)
    except Exception:
        return raw


def _build_rows(openai: Dict[KEY, Dict[str, str]],
                anthropic: Dict[KEY, Dict[str, str]]) -> List[Dict[str, str]]:
    rows = []
    for key in sorted(set(openai) | set(anthropic)):
        o = openai.get(key, {})
        a = anthropic.get(key, {})
        base = o or a
        o_dis = _is_disagreement(o)
        a_dis = _is_disagreement(a)
        priority = []
        if o_dis and a_dis:
            priority.append("intersection")
        if _is_mutating_path(o.get("routing_path", "")):
            priority.append("openai_mutating_bucket")
        if _is_mutating_path(a.get("routing_path", "")):
            priority.append("anthropic_mutating_bucket")
        if o_dis:
            priority.append("openai_disagreement")
        if a_dis:
            priority.append("anthropic_disagreement")
        if not priority:
            priority.append("all")
        row = {
            "case": key[0],
            "request_id": key[1],
            "priority": "|".join(priority),
            "prompt": base.get("prompt", ""),
            # These expected_* columns are legacy/router-derived references,
            # not the gold label.  They are useful for spotting drift.
            "legacy_expected_intent": base.get("expected_intent", ""),
            "legacy_expected_args": _parse_args(base.get("routed_args", "")),
            "gold_intent": "",
            "gold_args": "",
            "confidence": "",
            "rationale": "",
            "human_reviewed": "",
            "review_notes": "",
        }
        row.update(_provider_prefix("openai", o))
        row.update(_provider_prefix("anthropic", a))
        rows.append(row)
    return rows


def _audit(rows: List[Dict[str, str]]) -> List[str]:
    lines = ["# Routing Annotation Audit", ""]
    lines.append(f"requests: {len(rows)}")
    lines.append("")
    pri = Counter()
    for r in rows:
        for p in r["priority"].split("|"):
            pri[p] += 1
    lines.append("## Priority Counts")
    for k, v in pri.most_common():
        lines.append(f"- {k}: {v}")
    lines.append("")
    for provider in ("openai", "anthropic"):
        lines.append(f"## {provider} routing_path")
        c = Counter(r.get(f"{provider}_routing_path", "") for r in rows)
        for k, v in c.most_common():
            lines.append(f"- {k or '<missing>'}: {v}")
        lines.append("")
    lines.append("## Intersection Candidates")
    for r in rows:
        if "intersection" not in r["priority"].split("|"):
            continue
        lines.append(
            f"- {r['case']} q{r['request_id']}: "
            f"O={r.get('openai_routing_path')} / "
            f"A={r.get('anthropic_routing_path')} / {r['prompt'][:120]}"
        )
    return lines


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--openai", required=True)
    ap.add_argument("--anthropic", required=True)
    ap.add_argument("--out-dir", default="annotations")
    args = ap.parse_args()

    rows = _build_rows(_load_provider(args.openai),
                       _load_provider(args.anthropic))

    fields = [
        "case", "request_id", "priority", "prompt",
        "legacy_expected_intent", "legacy_expected_args",
        "openai_routing_path", "openai_routed_intent", "openai_routed_args",
        "openai_router_intent", "openai_router_args", "openai_llm_intent",
        "openai_llm_args", "openai_confirmation_intent",
        "openai_confirmation_args", "openai_confirmation_order",
        "openai_llm_error",
        "anthropic_routing_path", "anthropic_routed_intent",
        "anthropic_routed_args", "anthropic_router_intent",
        "anthropic_router_args", "anthropic_llm_intent",
        "anthropic_llm_args", "anthropic_confirmation_intent",
        "anthropic_confirmation_args", "anthropic_confirmation_order",
        "anthropic_llm_error",
        "gold_intent", "gold_args", "confidence", "rationale",
        "human_reviewed", "review_notes",
    ]
    os.makedirs(args.out_dir, exist_ok=True)
    _write_csv(os.path.join(args.out_dir, "expected_intents.csv"), rows, fields)

    intersection = [r for r in rows
                    if "intersection" in r["priority"].split("|")]
    mutating = [r for r in rows
                if ("openai_mutating_bucket" in r["priority"].split("|") or
                    "anthropic_mutating_bucket" in r["priority"].split("|"))]
    _write_csv(os.path.join(args.out_dir, "disagreement_intersection.csv"),
               intersection, fields)
    _write_csv(os.path.join(args.out_dir, "mutating_disagreements.csv"),
               mutating, fields)

    audit_path = os.path.join(args.out_dir, "routing_annotation_audit.md")
    with open(audit_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(_audit(rows)) + "\n")

    print("requests:", len(rows))
    print("intersection:", len(intersection))
    print("mutating:", len(mutating))
    print("out:", os.path.abspath(args.out_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
