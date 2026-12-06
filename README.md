# LLM Netlist Agent

A natural-language agent for gate-level netlists. Users type requests such as
*"replace every XOR with NAND gates"*, *"how many gates are in the fan-in cone of n8?"*, or
*"insert buffers so that no signal drives more than 16 loads"*. The system turns each
request into a sequence of netlist operations on its own EDA engine, checks that every
modification preserves functionality, and returns the answer or the rewritten Verilog.

Built by team **cada1043** (4 members) for **Problem A of the 2026 CAD Contest at ICCAD**,
*LLM-Assisted Netlist Exploration and Transformation*, sponsored by Cadence Design Systems.

## Key idea: the LLM interprets, the engine computes

The contest runs every team's system with two small models (GPT-4o-mini and Claude Haiku
4.5) at non-zero temperature and keeps the higher score of the two for each test case.
Model output is neither strong nor stable, so we
**never let the LLM compute an answer**:

- A **deterministic router** recognizes most requests directly with rules: fast and
  reproducible.
- The **LLM is a fallback** for wording the router does not recognize. It only returns a
  small structured tool call (intent and arguments) through function calling.
- A **deterministic EDA engine** does all computation: parsing, analysis, rewriting,
  optimization, and Verilog output.
- A **transaction gate** wraps every netlist modification:
  snapshot → rewrite → equivalence check → commit, or roll back if the check fails.

As a result, rerunning a request gives the same answer, and the system never returns a
non-equivalent netlist.

```text
natural-language requests (stdin, one per line)
        │
        ▼
  router: rule matching ──no match──► LLM fallback (GPT-4o-mini / Claude Haiku 4.5)
        │ match                          returns a tool call, never an answer
        ▼                                     │
 ┌─ deterministic EDA engine ◄────────────────┘ ───────────────────────
 │  analysis   : fan-in/fan-out cones, depth, fanout, paths
 │  transforms : gate-basis remapping, decomposition, merging,
 │               buffer insertion, constant propagation
 │  optimize   : depth / area optimization (ABC recipes)
 │  funceq     : equivalence checking (ABC cec, SAT, simulation)
 └──────────────────────────────────────────────────────────────────
        │
        ▼
  transaction gate: snapshot → rewrite → verify equivalence → commit / rollback
        │
        ▼
  #RESPONSE ... #END  → stdout (+ case log)
```

Full design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Results (final evaluation, 100 hidden test cases)

| Metric | Value |
| --- | --- |
| Analysis and transformation requests, GPT-4o-mini | **567 / 628 correct (90.3%)** |
| Analysis and transformation requests, Claude Haiku 4.5 | 562 / 628 correct (89.5%) |
| Optimization requests (scored by cost relative to the best cost) | 26.8 / 46 |
| Final contest score (better of the two models per case) | 594.8 |
| All requests, better model per case | 612 / 674 (90.8%) |

The 100 hidden cases contain 674 requests: 628 analysis and transformation requests,
scored correct or incorrect, and 46 optimization requests, scored by cost. The per-model
rows count a single run of one model; the last two rows follow the contest rule and take,
for each case, the model that scored higher (GPT-4o-mini in 99 of the 100 cases).

Each request is worth one point; optimization requests earn the best cost divided by our
cost. The two models score almost the same (90.3% vs. 89.5%), which shows the
router-first design working as intended: changing the model barely changes the result.

**Where points were lost.** Optimization requests were the weakest part: 10 of 46 produced
no scored result, and most others were valid but larger than the best cost. Among the
analysis and transformation requests, cases test061–test080 lost the most points
(69–76% correct), compared with about 90% elsewhere.

## Engineering and testing

Correctness was treated as the main metric, so most of the work went into verification:

- **Equivalence on every rewrite.** ABC `cec` proofs when ABC is available; otherwise
  SAT (python-sat) and simulation. DFF-changing rewrites are checked with Yosys
  sequential induction in the harness.
- **Independent harness (`harness/`).** It deliberately does not import the engine. It
  recomputes analysis answers with separate code (`indep.py`) and cross-checks the
  engine's outputs, so the engine never grades itself.
- **Routing fuzz tests (`fuzz/`).** Four batches of paraphrased requests test how the router
  and the LLM fallback handle wording that differs from the public testcases.
- **Regression tests.** 30 unit and regression test modules under `cada1043/tests/`, plus a
  GitHub Actions job that builds and checks the submission binary on Rocky Linux 8 (the
  evaluation OS).
- **Robust parsing.** A hand-written gate-level Verilog parser with a pyslang fallback.

## My contributions (Chi-Lun Chen)

The design came out of team discussions; the parts I mainly implemented:

- **Parser:** hand-written gate-level parser with pyslang fallback.
- **Transformations:** strict gate-basis handling during constant propagation, constant
  primary-output cleanup, and local basis-optimization constraints; equivalence fixes
  found on public testcases.
- **Optimization:** optimization scheduling under response deadlines, and self-contained
  ABC recipe aliases.
- **LLM integration:** hardening the LLM client and testcase protocol, and tool selection
  for small models.
- **Routing:** hardening transformation routing, backend policies, and optimization /
  basis-scope routing.
- **Integration:** merging teammates' backend validation fixes and router regression tests.

## Repository structure

```
llm-netlist-agent/
├── cada1043/                 # the contest system
│   ├── src/                  # router, agent, LLM client, netlist IR, engine modules
│   ├── tests/                # unit and regression tests
│   ├── config.yaml           # LLM settings (API keys are placeholders)
│   ├── cada1043_alpha        # contest entry point
│   ├── run.sh, build.sh      # run one testcase / build the single-file binary
│   └── README.md             # detailed system documentation
├── harness/                  # independent verification and QA tools
├── fuzz/                     # paraphrased requests for routing robustness tests
├── results/                  # baseline and optimization scorecards, fuzz reports
├── scripts/                  # build a static ABC binary, Rocky Linux 8 packaging check
├── docs/                     # architecture and related-work notes
└── .github/workflows/        # Rocky Linux 8 packaging smoke test
```

## Usage

Requirements: Python 3.9+, `pip install pyslang python-sat PyYAML`. ABC is optional
(build a static binary into `cada1043/bin/abc` with `bash scripts/build_abc.sh`, or set
`CADA_ABC`). Without an API key the system runs fully offline on the deterministic router.

The public testcases are distributed by the contest organizers and are not included here;
place them under `testcases/cases/testNN/` (`testNN.v` + `prompt.txt`).

```bash
# run one testcase (writes the case log and the rewritten netlist next to it)
cd cada1043 && ./run.sh ../testcases/cases/test32 config.yaml

# contest interface: requests on stdin, responses on stdout
./cada1043/cada1043_alpha -config cada1043/config.yaml < prompt.txt

# tests
python cada1043/tests/smoke_test.py
python harness/validate_baseline.py --assert   # offline regression over the public testcases

# build the single-file submission binary (Linux)
cd cada1043 && ./build.sh alpha                # -> dist/cada1043_alpha
```

To use an LLM fallback, set `CADA_OPENAI_KEY` or `CADA_ANTHROPIC_KEY` and choose the
provider in `config.yaml`.

## Contact

Chi-Lun Chen — chilunchen28@gmail.com
