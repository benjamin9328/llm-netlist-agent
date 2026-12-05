# Fuzz First Batch Report

## Gold / Claude Error Seed

- Gold annotations: 459 public-case requests.
- Anthropic LLM misses inside router/LLM disagreement rows: 50 total.
- Of those, 13 were schema/no-tool failures fixed by `tool_choice:any` and the
  missing `gates_added_of_type` schema.
- Remaining Anthropic semantic misses: 37.

Semantic miss distribution:

- `optimize -> load_design`: 7
- `propagate_constants -> gates_with_const`: 7
- `remap_basis -> load_design`: 4
- `last_count -> count_type_now`: 4
- `optimize -> max_depth_overall`: 3
- `last_count -> sweep_dangling`: 2
- `decompose -> load_design`: 2
- `count_type_now -> count_gates_by_type`: 2
- singletons: `gates_added_of_type -> count_type_now`,
  `last_count -> merge_duplicates`, `optimize -> cone_depth`,
  `gates_added_of_type -> count_gates_by_type`,
  `last_count -> gates_with_const`, `last_count -> floating_check`

## First-Batch Fuzz

Generated `fuzz/paraphrases.csv` with 37 rows:

- 31 routing paraphrases outside public-case wording comfort zones.
- 6 unexecutable requests covering unloaded design, unknown net, and unknown
  gate validation.
- Gold labels are generated from the fuzz family spec, not from router output.

Final dry-run results (`results/fuzz_routing_llm_with_invalid`):

| provider | rows | router_ok | llm_ok | final_ok | verdict_ok | invalid passed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| OpenAI | 37 | 37 | 32 | 37 | 37 | 6/6 |
| Anthropic | 37 | 37 | 28 | 37 | 37 | 6/6 |

Notes:

- `final_ok` checks routed intent.
- `verdict_ok` checks routed intent plus expected slot/state validation.
- The invalid rows confirm forced tool use is contained by deterministic
  validation instead of executing with nonexistent state/signals.

## Fixes From Fuzz

- Fixed text-number parsing for fanout caps (`four`, `sixteen`).
- Added/generalized router patterns for:
  - no-action-word depth optimization
  - fanout cap wording
  - XOR/XNOR decomposition wording
  - constant-tied simplification wording
  - typed delta counts (`BUF cells did ... add`, `NOR cells appeared ...`)
  - cone list vs cone count guard
- Strengthened readonly history arbitration for `disappeared` follow-ups so
  Claude cannot confirm a fresh typed delta query over `last_count`.

## test28 Latency Probe

- Clean router-only samples: q7 optimize at 27.495s and 97.868s.
- Parallel accidental stress samples: about 88s each.
- Anthropic clean full q7: 72.647s.
- Candidate order appears deterministic from fixed recipe lists and lexicographic
  ranking. The remaining spread is inside optimize candidate runtime, not request
  routing order.
- Current policy remains: keep at least a 60s reserve for verification/write/LLM
  overhead.
