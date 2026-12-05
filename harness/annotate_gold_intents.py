#!/usr/bin/env python3
"""
annotate_gold_intents.py - use a stronger dev model to label routing gold.

The script intentionally avoids the contest evaluation models by default.  It
uses OpenAI chat completions with CADA_GOLD_MODEL (default: gpt-4o), batches
rows, and writes resumable CSV output.  The output still needs human review for
mutating disagreements and low-confidence rows.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Dict, Iterable, List

REPO = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
SRC = os.path.join(REPO, "cada1043", "src")
sys.path.insert(0, SRC)

import tools  # noqa: E402


SYSTEM = (
    "You label natural-language EDA routing requests for a deterministic "
    "gate-level netlist tool backend.  Pick the single best tool intent and "
    "arguments from the provided tool catalog.  Do not solve the EDA problem; "
    "only label the intended operation.  Use JSON only."
)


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


def _write_csv(path: str, rows: Iterable[Dict[str, str]],
               fields: List[str]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        wr.writeheader()
        for row in rows:
            wr.writerow({k: row.get(k, "") for k in fields})


def _tool_catalog() -> List[Dict]:
    out = []
    for t in tools.TOOL_SCHEMAS:
        props = t.get("parameters", {}).get("properties", {})
        required = t.get("parameters", {}).get("required", [])
        out.append({
            "name": t["name"],
            "description": t.get("description", ""),
            "args": sorted(props.keys()),
            "required": required,
        })
    return out


def _context(rows: List[Dict[str, str]], idx: int, n: int = 5) -> List[Dict]:
    cur = rows[idx]
    same_case = [r for r in rows[:idx]
                 if r["case"] == cur["case"]]
    out = []
    for r in same_case[-n:]:
        out.append({
            "request_id": r["request_id"],
            "prompt": r["prompt"],
            "legacy_intent": r.get("legacy_expected_intent", ""),
        })
    return out


def _build_batch(rows: List[Dict[str, str]], indices: List[int]) -> Dict:
    items = []
    for i in indices:
        r = rows[i]
        items.append({
            "row_id": f"{r['case']}:{r['request_id']}",
            "case": r["case"],
            "request_id": r["request_id"],
            "prompt": r["prompt"],
            "previous_requests": _context(rows, i),
        })
    return {
        "instructions": (
            "Return an object with key labels.  labels is a list with one item "
            "per row_id.  Each label must contain row_id, gold_intent, "
            "gold_args as an object, confidence high|medium|low, and a short "
            "rationale.  Prefer exact signal/gate names from the prompt.  For "
            "follow-up questions like 'were added/removed', use the previous "
            "requests to infer whether the intended tool is last_count or a "
            "typed delta such as gates_added_of_type."
        ),
        "tool_catalog": _tool_catalog(),
        "items": items,
    }


def _post_openai(model: str, payload: Dict, timeout: int = 90) -> Dict:
    key = os.environ.get("CADA_OPENAI_KEY") or os.environ.get("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("CADA_OPENAI_KEY/OPENAI_API_KEY is not set")
    host = (os.environ.get("CADA_OPENAI_BASE") or
            "https://api.openai.com").rstrip("/")
    body = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
    }
    req = urllib.request.Request(
        host + "/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + key},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _labels_from_response(resp: Dict) -> Dict[str, Dict]:
    content = resp["choices"][0]["message"].get("content") or "{}"
    data = json.loads(content)
    labels = data.get("labels", [])
    return {str(x.get("row_id", "")): x for x in labels if x.get("row_id")}


def main() -> int:
    _load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="annotations/expected_intents.csv")
    ap.add_argument("--output", default="annotations/expected_intents_gold.csv")
    ap.add_argument("--model", default=os.environ.get("CADA_GOLD_MODEL", "gpt-4o"))
    ap.add_argument("--batch-size", type=int, default=25)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    rows = _read_csv(args.input)
    rows.sort(key=lambda r: (r["case"], int(r["request_id"])))
    if args.limit:
        rows = rows[:args.limit]

    fields = list(rows[0].keys())
    if "gold_model" not in fields:
        fields += ["gold_model", "gold_usage"]

    done = {}
    if os.path.exists(args.output):
        for r in _read_csv(args.output):
            if r.get("gold_intent"):
                done[(r["case"], r["request_id"])] = r

    merged = []
    pending_indices = []
    for i, r in enumerate(rows):
        key = (r["case"], r["request_id"])
        if key in done:
            merged.append(done[key])
        else:
            merged.append(dict(r))
            pending_indices.append(i)

    if args.dry_run:
        sample = _build_batch(rows, pending_indices[:min(args.batch_size, len(pending_indices))])
        print(json.dumps(sample, indent=2, ensure_ascii=False)[:6000])
        return 0

    total_cost_note = []
    for start in range(0, len(pending_indices), args.batch_size):
        batch = pending_indices[start:start + args.batch_size]
        payload = _build_batch(rows, batch)
        for attempt in range(3):
            try:
                resp = _post_openai(args.model, payload)
                labels = _labels_from_response(resp)
                usage = resp.get("usage", {})
                total_cost_note.append(usage)
                break
            except (urllib.error.URLError, urllib.error.HTTPError,
                    TimeoutError, OSError, ValueError, KeyError,
                    json.JSONDecodeError) as exc:
                if attempt == 2:
                    raise
                time.sleep(2 * (attempt + 1))
        for idx in batch:
            r = merged[idx]
            row_id = f"{r['case']}:{r['request_id']}"
            lab = labels.get(row_id, {})
            r["gold_intent"] = str(lab.get("gold_intent", ""))
            args_obj = lab.get("gold_args", {})
            r["gold_args"] = json.dumps(args_obj if isinstance(args_obj, dict) else {},
                                        sort_keys=True)
            r["confidence"] = str(lab.get("confidence", ""))
            r["rationale"] = str(lab.get("rationale", ""))
            r["gold_model"] = args.model
            r["gold_usage"] = json.dumps(usage, sort_keys=True)
        _write_csv(args.output, merged, fields)
        print("annotated {}/{}".format(
            min(start + len(batch), len(pending_indices)), len(pending_indices)))

    _write_csv(args.output, merged, fields)
    print("wrote", os.path.abspath(args.output))
    print("usage", json.dumps(total_cost_note, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
