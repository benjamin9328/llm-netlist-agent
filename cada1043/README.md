# cada1043 — ICCAD 2026 Problem A
### LLM-Assisted Netlist Exploration and Transformation

A complete, self-contained system that accepts natural-language requests about
a gate-level Verilog netlist, interprets them, and runs the corresponding
**analysis / transformation / optimization** on a deterministic in-house EDA
engine — exactly the framework Problem A asks for (an *AI-agent front-end* +
an *EDA tool back-end*).

> **Status:** all 40 public testcases run cleanly and every produced netlist is
> verified functionally equivalent to the input. See `tests/run_all_offline.py`.

---

## 1. Design philosophy (why this scores well)

The two evaluation models are small (`gpt-4o-mini`, `claude-haiku-4-5`, Q4) and
the evaluation is **not** deterministic (temperature ≠ 0, Q14.2). Trusting a
small model to *compute* answers or even to *route* every request reliably is
risky. So:

| Layer | Role | Guarantee |
|-------|------|-----------|
| **Deterministic router** (`router.py`) | Primary interpreter: maps the request → one engine tool. Covers every released phrasing (100 %). | reproducible |
| **LLM** (`llm_client.py`) | *Fallback only*, via OpenAI/Anthropic function-calling, for wording the router doesn't recognise (hidden prompts, Q6.2). | keeps LLM "in the loop" |
| **EDA engine** (`analysis/funceq/transforms/optimize`) | Does **all** computation. Never the LLM. | exact / correctness-first |

Every transformation is a **provably-correct local rewrite** (De Morgan, XOR
identities, constant folding, identity buffering, observability-preserving
sweeps), so *functional equivalence — the primary judging metric (Q21.4 / Q30)
— holds by construction*. After each flow the output is additionally
re-simulated against the original as a safety net.

This runs **fully offline** with the Python standard library only (Q5.2/Q6.1b):
no `pip install` is required for the engine; the LLM HTTP calls use `urllib`.

---

## 2. Repository layout

```
cada1043/
├── cada1043_alpha          # entry wrapper: ./cada1043_alpha -config <cfg>
├── build.sh                # package a single binary (PyInstaller)  -> dist/cada1043_alpha
├── run.sh                  # run ONE testcase the way the harness does
├── config.yaml             # LLM config (Section 6.2 / Figure 6 format)
├── requirements.txt        # all OPTIONAL (engine needs nothing)
├── src/
│   ├── main.py             # stdin/stdout protocol  (#RESPONSE/#END + <case>.log)
│   ├── agent.py            # router-first orchestrator
│   ├── router.py           # deterministic NL → tool (regex, 100% public coverage)
│   ├── llm_client.py       # OpenAI + Anthropic function-calling (urllib, retries)
│   ├── config.py           # YAML loader (+ built-in mini-parser, offline)
│   ├── tools.py            # tool registry + dispatch + answer formatting + Context
│   ├── netlist.py          # Design / Gate data model (bit-level nets, DFF model)
│   ├── verilog_reader.py   # robust gate-level Verilog parser
│   ├── verilog_writer.py   # netlist writer (functionally-equivalent output, Q25)
│   ├── analysis.py         # cones, depth, fanout, paths, cuts, reg2reg, ports …
│   ├── funceq.py           # simulation + exhaustive/SAT equivalence, const, symmetry …
│   ├── transforms.py       # sweeps, collapse, merge, rename, buffering, remap, decompose
│   └── optimize.py         # equivalence-guarded depth/area optimization (+ optional ABC)
└── tests/
    ├── smoke_test.py       # fast unit checks
    ├── test_semantics.py   # handmade DFF/cone/depth semantic regressions
    ├── test_hidden_prompts.py # synthetic hidden-style request-loop cases
    └── run_all_offline.py  # 40-case regression + equivalence verification
```

The official runtime uses the contest-specific hand parser first because native
TSRI measurements show lower load latency on every measured public netlist. An
explicit hand-parser rejection falls back to the bundled pyslang frontend.
`CADA_USE_SLANG=1` selects slang-first for diagnostics;
`CADA_NO_SLANG=1` disables slang completely.

---

## 3. The pipeline (what happens per request)

```
                       stdin (one NL request per line)
                                  │
                                  ▼
                         ┌─────────────────┐
                         │   main.py loop  │  assigns response id, writes log
                         └────────┬────────┘
                                  ▼
                         ┌─────────────────┐   matches?  yes
                         │  router.route() │ ───────────────► (tool, args)
                         └────────┬────────┘
                                  │ no match
                                  ▼
                         ┌─────────────────┐   function call
                         │  llm_client     │ ───────────────► (tool, args)
                         │  (gpt-4o-mini / │
                         │   haiku-4.5)    │
                         └────────┬────────┘
                                  ▼
                         ┌─────────────────┐
                         │ tools.dispatch  │  runs the DETERMINISTIC engine
                         │  on the Design  │  (analysis / transform / optimize)
                         └────────┬────────┘
                                  ▼
                   #RESPONSE <id> … answer … #END <id>   → stdout (flushed)
                                                          → <case>.log
```

* Requests arrive on **stdin**, one per line (Section 3.2.b).
* Each answer is wrapped in `#RESPONSE <id>` … `#END <id>` on **stdout**; the
  harness sends the next line only after it sees `#END <id>` (Section 3.3).
* Every response is mirrored into `<case_name>.log`.
* Huge result sets (e.g. "list all 19,682 NAND gates", "enumerate 289,366
  paths") are written to a file and the **path** is returned (Q16 / Q21.3).

---

## 4. Quick start

### A. Run a single testcase (development, local Python)

```bash
# from the repo root
cd cada1043

# point at a testcase folder; run.sh cd's to its parent so the relative
# paths inside the prompt resolve, then pipes prompt.txt to stdin.
./run.sh ../testcases/cases/test32 config.yaml
```

You'll see the `#RESPONSE/#END` stream on stdout, and `test32.log` +
`test32_out.v` appear in `../testcases/cases/`.

### B. Run exactly like the contest harness

```bash
cd ../testcases/cases                       # working dir holds the testcase folders
python ../../cada1043/src/main.py -config ../../cada1043/config.yaml < test32/prompt.txt
```

Or with the wrapper executable:

```bash
cd ../testcases/cases
../../cada1043/cada1043_alpha -config ../../cada1043/config.yaml < test32/prompt.txt
```

### C. Regression over all 40 public cases (offline, no key)

```bash
cd cada1043
python tests/run_all_offline.py
python tests/smoke_test.py
python tests/test_semantics.py
python tests/test_hidden_prompts.py
python ../harness/router_paraphrases.py
python ../harness/opt_leaderboard.py --run-engine --events
```

### D. Build the single-file submission binary

```bash
cd cada1043
./build.sh alpha        # -> dist/cada1043_alpha   (rename stage: beta / final)
```

Copy `dist/cada1043_alpha` + `config.yaml` to the TSRI machine and the
organisers invoke `./cada1043_alpha -config config.yaml`.

> **Windows dev note:** use `python src\main.py -config config.yaml < test32\prompt.txt`
> in PowerShell, or run under Git-Bash. The submission target is Linux (RHEL 8),
> where `build.sh` produces the Linux binary.

---

## 5. Configuration (`config.yaml`)

Matches Section 6.2 / Figure 6. The organisers replace `api_key` with their own
(Q41) and choose the provider being scored (Q11). During development use your
own keys (Q7/Q24).

```yaml
provider: "openai"            # or "anthropic"
openai:
  api_key: "<YOUR_KEY>"
  model: "gpt-4o-mini"
anthropic:
  api_key: "<YOUR_KEY>"
  model: "claude-haiku-4-5"
generation:
  temperature: 0.2
  max_output_tokens: 4096
agent:
  mode: "router_first"        # router_first | llm_first | router_only
```

* `router_first` (default, recommended): deterministic router decides; LLM only
  fills gaps. Best correctness.
* `llm_first`: LLM chooses the tool first, router validates / backfills. Use to
  stress-test LLM integration.
* `router_only`: never call the LLM (fully offline, fully deterministic).

No key present ⇒ the system silently runs `router_only`.

---

## 6. Supported task families (Section 4 + all 40 cases)

**Basic** — begin testcase / load / write.

**Structural analysis** — gate counts by type & total; fan-in cone size & gate
list; max logic depth (cone / point-to-point / overall / PI→DFF.D /
register-to-register); fanout (count + driven gates); highest-fanout PI;
gates driven by / immediate successors / gates on a gate's output; gate type &
pins; transitive fan-in/fan-out cones; reachability; shared cone gates; path
existence with node avoidance; "does every path pass through X"; wire-is-a-cut;
articulation points; full path enumeration; length-0 paths; ports & widths;
#PI/#PO; deepest / largest fan-in output; outputs over a depth bound; list gates
of a type; flip-flops by clock; floating/unconnected check.

**Functional analysis** — signal equivalence (exact ≤16-var exhaustive, else
random-sim + optional SAT) with counterexamples; always-constant 0/1; functional
dependency; input symmetry; "∃(a,b): NAND/AND(a,b)≡z" signature search; Boolean
equation extraction (inline / let-form / file); current-vs-original equivalence;
DFF enable/hold detection.

**Transformation** (all equivalence-preserving) — dangling/unused/floating sweep;
back-to-back inverter collapse; structural & functional duplicate merge;
gate/wire rename; fan-out-limiting buffer trees; dedicated per-load buffers;
constant propagation (AND-0, OR-1, NAND/NOR/XOR const …); basis remap to
NAND+NOT / AND+NOT / NOR+NOT (whole-design or cone-restricted, optionally only
specific gate types); XOR/XNOR decomposition to AOI / 4-NAND / NOR-only.

**Optimization** (equivalence-guarded, "report original if already optimal") —
depth minimization via associative-tree balancing + cleanups, with an optional
**ABC** backend (drop an `abc` binary in `cada1043/bin/`, Q15) for top-tier
results.

---

## 7. Key semantic conventions (from the spec & Q&A)

* DFF model `dff(.RN,.SN,.CK,.D,.Q)` — RN/SN active-low (Q12). For all
  combinational reasoning, **DFF.Q is a source (primary input) and DFF.D a sink**
  (Q21.2 / Q30); only combinational equivalence is checked (Q30).
* Depth = gate levels; sources are depth 0; an empty net adds no depth (Q33).
* "Functionally constant" = provably 0/1 for all inputs; DFF initial state 0,
  X ignored (Q21.1).
* Fan-out counts every sink pin incl. DFF CK/RN/SN and PO connections (Q29).
* Output need only be functionally equivalent, not textually identical (Q25).
* Large enumerations go to a file with the path reported (Q16 / Q21.3).
* Single-threaded, one request at a time (Q21.5/6).

---

## 8. Extending / tuning

* **New phrasing fails to route?** Add a pattern in `router.py` (or rely on the
  LLM fallback). Add the matching tool in `tools.py` + `_TOOLS` and, if the LLM
  should know it, a schema in `TOOL_SCHEMAS`.
* **Stronger optimization:** build/obtain a static `abc` and place it at
  `cada1043/bin/abc` (or on `PATH`); `optimize.py` auto-detects and uses it,
  then re-verifies equivalence.
* **Exact SAT on huge supports:** `pip install python-sat` during development;
  `funceq.py` uses it automatically, else falls back to exhaustive (≤16 vars)
  + heavy random simulation.

---

## 9. Per-request runtime budget

60 s for basic ops, 300 s otherwise (Q18). Basic begin/load/write operations
stop starting new work at 52 s and have a 55 s backstop. Every other tool has a
294 s backstop; multi-phase optimization stops launching candidates at 290 s,
leaving time to write the response log and flush `#END`. ABC candidates are
searched in two waves and become recoverable checkpoints only after hard
constraints and proven CEC pass. Fanout+area recovery first checkpoints the
legal minimum-buffer design, then re-buffers and verifies candidates generated
from the request pre-state. Large `.txt` results are atomically published only
after complete generation. If time expires, the latest verified checkpoint is
retained, or the request input is restored when no candidate was proven.
