# Fuzz Batch2 Report

## Scope

- Batch file: `fuzz/paraphrases_batch2.csv`
- Rows: 279
- Families:
  - `batch2_mutating_optimize`: 60
  - `batch2_mutating_remap`: 30
  - `batch2_mutating_decompose`: 30
  - `batch2_mutating_propagate`: 30
  - `batch2_mutating_misc`: 54
  - `batch2_guard`: 45
  - `batch2_unexecutable`: 30

Gold labels are generated from the family spec, not from router output.

## Pre-Fix Baseline

Router-only first run (`results/fuzz_batch2_prefix_router`):

| metric | result |
| --- | ---: |
| router_ok | 63/279 (22.6%) |
| final_ok | 63/279 (22.6%) |
| verdict_ok | 60/279 (21.5%) |

LLM-first first run (`results/fuzz_batch2_prefix_llm`):

| provider | router_ok | llm_ok | final_ok | verdict_ok |
| --- | ---: | ---: | ---: | ---: |
| OpenAI | 63/279 (22.6%) | 229/279 (82.1%) | 233/279 (83.5%) | 230/279 (82.4%) |
| Anthropic | 63/279 (22.6%) | 222/279 (79.6%) | 233/279 (83.5%) | 230/279 (82.4%) |

Main pre-fix failure clusters:

- Optimize phrasing outside public wording.
- Basis remap phrases using "inverters", "written as", "style".
- Constant simplification phrasing such as "stuck at one" and "high-tied".
- Guard follow-ups where LLM confirm overrode `last_count`.
- Slot capture hygiene (`n8's cone`, `that cone`, verbs captured as net names).

## Fixes

- Tightened LLM tool schema:
  - `load_design` is now explicitly load/read only.
  - `write_design` is write/save only.
  - `propagate_constants`, `remap_basis`, `decompose`, and `optimize` explicitly say MUTATE.
  - `gates_with_const` explicitly says read-only report, not simplification.
  - `last_count` explicitly covers added/removed/found/collapsed/disappeared follow-ups.
- Router fixes:
  - generalized depth optimization wording (`shorter`, `shallower`, `less deep`, `timing`, `route`, `chain`);
  - basis wording (`AND plus inverter`, `NAND with inverters`, `written as`, `style`);
  - XOR/XNOR decompose wording (`realise`, `implementation`, `four NAND`);
  - constant simplification wording (`constant-0`, `stuck at one`, `high-tied`);
  - fanout/buffer wording (`four-load limit`, `16-load cap`, `one buffer per load`);
  - guard/read-only wording for cone count/list/current count/delta count;
  - slot filtering so generic words like `that`, `keep`, `split`, `use`, `s` are not accepted as signal names.
- Arbitration fixes:
  - if LLM and router choose the same mutating tool, fill missing router args from LLM while keeping router nonempty args authoritative;
  - history follow-up guard now catches `find`, `reported`, `vanished`, `remove`, `disappeared`;
  - list/enumerate cone requests prefer `transitive_fanin` over count tools.
- Regression additions in `cada1043/tests/test_agent_arbitration.py`.

## Post-Fix Replay

Router-only final replay (`results/fuzz_batch2_post4_router`):

| metric | result |
| --- | ---: |
| router_ok | 279/279 (100.0%) |
| final_ok | 279/279 (100.0%) |
| verdict_ok | 279/279 (100.0%) |

LLM-first post replay before the last one-line history regex fix
(`results/fuzz_batch2_post2_llm`):

| provider | router_ok | llm_ok | final_ok | verdict_ok |
| --- | ---: | ---: | ---: | ---: |
| OpenAI | 279/279 (100.0%) | 228/279 (81.7%) | 278/279 (99.6%) | 278/279 (99.6%) |
| Anthropic | 279/279 (100.0%) | 222/279 (79.6%) | 279/279 (100.0%) | 279/279 (100.0%) |

The single OpenAI miss was:

- `Could you how many OR gates did that simplification remove?`
- router: `last_count`
- OpenAI LLM: `gates_added_of_type`
- final before fix: `gates_added_of_type`

This is fixed locally by expanding the history-follow-up arbitration regex and
covered by `test_agent_arbitration.py`. I did not rerun the full 279-row API
replay after this one-line fix to avoid unnecessary model credit use.

## Opt-Event Instrumentation

- `optimize.py` now writes candidate-level events when `CADA_OPT_EVENTS_PATH`
  is set.
- `dress_rehearsal.py` sets this env var per scratch run and writes
  `opt_events.csv` into the rehearsal result directory.
- Smoke run: `results/latency_test28_with_opt_events`.
  - test28 q7 latency: 94.910s.
  - opt events: 45.
  - logged candidate elapsed sum: about 66.4s.
  - no single candidate ran near its timeout; largest logged candidate was about
    2.2s.

## Methodology Note

Going forward, every fuzz report should keep both:

- pre-fix first-run metrics, used as the router/LLM generalization signal;
- post-fix replay metrics, used only to prove the repair.
