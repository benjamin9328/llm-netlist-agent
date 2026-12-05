#!/usr/bin/env python3
"""
Build routing annotation seed CSVs from dress rehearsal traces.

The output is intentionally not an automatic judge.  It gives humans or a
separate strong-model review pass a stable worklist with blank label columns,
so fuzz/regression can later compare against an independent annotation instead
of the deterministic router's own answer.
"""

from __future__ import annotations

import argparse
import csv
import os
from typing import Dict, Iterable, List


def _read_csv(path: str) -> List[Dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _write_csv(path: str, rows: Iterable[Dict[str, str]],
               fields: List[str]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields)
        wr.writeheader()
        for row in rows:
            wr.writerow({k: row.get(k, "") for k in fields})


def _annotation_row(row: Dict[str, str], priority: str) -> Dict[str, str]:
    return {
        "provider": row.get("provider", ""),
        "case": row.get("case", ""),
        "request_id": row.get("request_id", ""),
        "priority": priority,
        "routing_path": row.get("routing_path", ""),
        "routed_intent": row.get("routed_intent", ""),
        "routed_args": row.get("routed_args", ""),
        "router_intent": row.get("router_intent", ""),
        "router_args": row.get("router_args", ""),
        "llm_intent": row.get("llm_intent", ""),
        "llm_args": row.get("llm_args", ""),
        "confirmation_intent": row.get("confirmation_intent", ""),
        "confirmation_args": row.get("confirmation_args", ""),
        "confirmation_order": row.get("confirmation_order", ""),
        "prompt": row.get("prompt", ""),
        # Fill these by independent review.
        "gold_intent": "",
        "gold_args": "",
        "winner": "",          # router | llm | confirmation | both | neither | ambiguous
        "confidence": "",      # high | medium | low
        "notes": "",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", required=True,
                    help="requests.csv from a dress rehearsal run")
    ap.add_argument("--out-dir", default="results/routing_annotations")
    args = ap.parse_args()

    rows = _read_csv(args.requests)
    all_fields = [
        "provider", "case", "request_id", "priority", "routing_path",
        "routed_intent", "routed_args", "router_intent", "router_args",
        "llm_intent", "llm_args", "confirmation_intent", "confirmation_args",
        "confirmation_order", "prompt", "gold_intent", "gold_args",
        "winner", "confidence", "notes",
    ]

    all_rows = [_annotation_row(r, "all") for r in rows]
    disagreement_rows = []
    for r in rows:
        if not r.get("router_intent") or not r.get("llm_intent"):
            continue
        if (r.get("router_intent") == r.get("llm_intent") and
                r.get("router_args") == r.get("llm_args")):
            continue
        disagreement_rows.append(_annotation_row(r, "disagreement"))

    mutating_rows = [r for r in disagreement_rows
                     if r["routing_path"] == "mutating_disagreement_router_guard"]
    readonly_default_rows = [r for r in disagreement_rows
                             if r["routing_path"] == "readonly_disagreement_llm_default"]

    _write_csv(os.path.join(args.out_dir, "expected_intents_seed.csv"),
               all_rows, all_fields)
    _write_csv(os.path.join(args.out_dir, "routing_disagreements_seed.csv"),
               disagreement_rows, all_fields)
    _write_csv(os.path.join(args.out_dir, "mutating_disagreements_seed.csv"),
               mutating_rows, all_fields)
    _write_csv(os.path.join(args.out_dir, "readonly_default_seed.csv"),
               readonly_default_rows, all_fields)

    print("requests:", len(all_rows))
    print("disagreements:", len(disagreement_rows))
    print("mutating_disagreements:", len(mutating_rows))
    print("readonly_default:", len(readonly_default_rows))
    print("out:", os.path.abspath(args.out_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
