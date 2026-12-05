# cada1043 — System Architecture (v0.1, top-down)

> Goal of this document: define the **whole** system once, top-down, so every
> future capability *lands in this framework* instead of being patched in
> ad hoc. CAD Contest 2026 Problem A — LLM-Assisted Netlist Exploration &
> Transformation. No reference answers exist (A26), so correctness = faithful
> to spec/Q&A + independently verified.

---

## Overview (layers)

```text
 ┌─ I/O layer (main.py) ─────────────────────────────────────────────
 │   • stdin/stdout protocol: #RESPONSE / #END, writes case.log, -config
 │   • config.py: reads config.yaml (LLM settings)
 └──────────────────────────────────────────────────────────────────
                              │
                              ▼
 ┌─ Orchestration (agent.py) ───────────────────────────────────────
 │   • router.py  rule-based routing (primary, reproducible)
 │   • no match ──► planner + llm_client  (LLM fallback for unrecognized wording)
 └──────────────────────────────────────────────────────────────────
                              │
                              ▼
 ┌─ Tool layer (tools.py) ──────────────────────────────────────────
 │   • dispatch → transaction gate: snapshot → verify equivalence → commit / rollback
 └──────────────────────────────────────────────────────────────────
                              │
                              ▼
 ┌─ Deterministic engine (all computation happens here) ────────────
 │   • netlist.py    netlist IR (bit-level, DFFs, driver/load indices)
 │   • verilog r/w   gate-level Verilog reader and writer
 │   • analysis      cone / depth / fanout / path / cut
 │   • transforms    basis remapping / decomposition / merging / buffering / constant propagation
 │   • optimize      depth and area optimization
 │   • funceq        equivalence checking (simulation / exhaustive / SAT)
 └──────────────────────────────────────────────────────────────────
          ┆ when ABC is available            ┆ offline verification (does not import the engine)
          ▼                                  ▼
   external ABC:                       QA harness:
   abc cec proofs + optimization / SAT indep.py, validate_baseline.py, crosscheck
```

**How to read it:** a request flows top-down through I/O → orchestration → tools →
engine, and the engine is the only place where computation happens. ABC is an optional
external backend for speed and proofs (without it, everything falls back to pure Python).
The harness on the right is fully independent: it never imports the engine and only
checks answers from the outside.

---

## 0. Design principles (the invariants every layer obeys)

1. **Correctness first.** A wrong answer is worse than "couldn't do it". Transforms
   never emit a non-equivalent netlist; analysis answers follow one spec-faithful
   definition (see `DEFINITION_AUDIT.md`).
2. **LLM interprets & orchestrates; the backend computes.** The LLM never does
   precise data crunching and never sees large data. All exact computation is
   deterministic in the backend.
3. **Composable primitives > narrow tools.** Coverage of an open action space
   comes from composition, not from one tool per question variant.
4. **Intermediate results stay backend-side, passed by handle.** Only compact
   summaries (size, head sample, scalar) ever enter the LLM context.
5. **Cost- and time-bounded.** Fast path is primary (0–1 LLM calls); the
   composition loop is a bounded fallback. CI never calls a real API.
6. **Lean on proven external tools** (ABC, Yosys, pyslang, python-sat); minimal
   hand-rolled core; everything wrapped behind our interfaces.
7. **Everything reproducible.** Deterministic execution; plans are logged and
   replayable.

---

## 1. Top-level pipeline (one prompt line → one answer)

```
prompt line + design state (+ history)
        │
   A. INTERPRET   router-first (deterministic) ─▶ intent;  LLM fallback if unsure
        │
   B. PLAN        fast path: 1 capability;  fallback: plan-compose loop (ReAct)
        │
   C. EXECUTE     deterministic primitives over IR + intermediate handles
        │
   D. VERIFY      transforms: equivalence guard + rollback;  analysis: spec-faithful
        │
   E. RENDER      format answer; large sets → file path (A16 / A21.3)
        │
   F. UPDATE      design state, last-result, counters, logs, cost meter
```

The loop B↔C↔(summary)↔B is the iterative framework (spec Figure 1 / ReAct /
CodeAct): refine the **plan**, never the raw data.

---

## 2. Layered architecture

| Layer | Responsibility | Key modules (current → target) |
|---|---|---|
| **L0 Frontend / IO** | path resolution (A5.3 relative to cwd), parse, write | `verilog_reader(_slang)`, `verilog_writer` |
| **L1 IR** | gate/net/DFF model + index; clone for transactional edits | `netlist.Design` |
| **L2 Primitives** *(new core)* | closed basis of composable ops over IR + handles: structure/function/transform/**state-history**/**control**/render (§3) | `primitives.py` (new) |
| **L3 Capabilities** | named presets = curated primitive compositions (the "fast path"); the current 61 tools become thin presets | `tools.py` → presets over L2 |
| **L4 Planning / Agent** | router (deterministic) + LLM planner (fallback); emits plans, runs ReAct loop | `router.py`, `agent.py` |
| **L5 Verification** | equivalence oracle + transaction guard + rollback | `funceq`, `abc_io`, `yosys_verify` |
| **L6 Orchestration** | per-testcase session, history, last_count, output files, time/cost budget | `main.py`, `tools.Context` |
| **L7 LLM client** | provider abstraction, env keys, constrained decoding, usage log, mock | `llm_client.py`, `tests/mock_llm` |

Dependency rule: higher layers depend only on lower ones. L2 primitives never
call the LLM. L5 verification is independent of L4 (so a wrong plan can never
produce a wrong committed netlist).

---

## 3. The operation taxonomy — the closed primitive set

This is the heart of "define everything". The 6 A31-confirmed families must each
be **fully expressible** as compositions of the primitive set below. New
questions become new compositions; the primitive set itself is closed and small.

**A31 scope:** in = {load/write, structural reporting, path/fanin/fanout/cone,
boolean/equivalence, transformation+optimization under constraints, sequential
DFF reporting}. Out = timing (annotated delays), placement/routing.

### 3.1 Sources / selectors (domain → handle)
`all_gates`, `all_nets`, `all_pi`, `all_po`, `all_dff`, `gate(id)`, `net(id)`,
`cone_domain(net, dir)`.

### 3.2 Graph traversal
`drivers(net)`, `loads(net)`, `successors(gate)`, `predecessors(gate)`,
`fanin_cone(net)`, `fanout_cone(net)`, `reachable(net, dir)`,
`paths(src, dst, mode)` where mode ∈ {exists, all, longest, shortest, avoiding(node), through(node)},
`dominators(src, dst)` / `articulation_points`, `is_cut(net)`.

### 3.3 Metrics (→ scalar or map)
`depth(net)`, `fanout(net)`, `fanin(gate)`, `level(gate)`, `gate_count`,
`net_count`, `metric_map(kind, domain)` (e.g. kind=fanout over all_nets).

### 3.4 Boolean / functional (verified, bounded)
`simulate`, `equivalent(a,b)`, `constant(net)`, `depends(out,in)`,
`symmetric(net,i,j)`, `unate(out,in)`, `boolean_expr(net)`, `truth_table(net)`,
`onset_count(net)`, `find_pair(op, z)`.
**F2 extension (adversarial finding):** the PROVE/equivalence generator must also
do a **two-design by-name miter** (current vs original/snapshot — comparing two
designs, not one net) and **return a counterexample witness** assignment when they
differ (for "give an input where they differ"), not just yes/no.

### 3.5 Relational + control ops on handles (the composition glue)
Relational: `select(H, pred)`, `map(H, f)`, `sort(H, key)`, `top_k(H, k)`,
`group_by(H, key)`, `intersect/union/diff(H1,H2)`, `count(H)`, `keys(H)`,
`values(H)`, `distinct(H)`.
**Control (adversarial finding):** `seq(step1..stepN)` (sequence; later step may
reference an earlier handle) and `cond(pred, plan_a, plan_b)` (run a plan/transform
only if a runtime predicate holds — e.g. "if any dangling gates, delete & report
count, else 0"). Pure data-combinators alone cannot express the conditional,
multi-step prompts; control flow is part of the basis, executed by the planner.

### 3.6 Transforms (mutating — always transactional, see §5)
`sweep_dangling`, `collapse_inverters`, `merge_duplicates`,
`propagate_constants`, `remap_basis`, `decompose`, `limit_fanout`,
`dedicated_buffers`, `rename`, `optimize`.

### 3.7 Rendering
`emit_value`, `emit_yesno`, `emit_count`, `emit_list`, `emit_path`,
`spill_to_file` (auto for sets above the inline cap, per A16/A21.3).

### 3.8 State & history (adversarial finding — the missing dimension)
Pure S/F/T+glue operates only on the *current* graph and has **no concept of
history**, but the public prompts demand it ("How many BUF gates were added by the
buffer insertion just performed?", "How many dangling gates were removed?"). Basis
additions:
- `snapshot(name)` / `restore(name)` — named design states (incl. the implicit
  `original`).
- `delta(stateA, stateB)` / `delta_of_last_edit()` — what an edit added / removed /
  relabeled (object-level diff); the home of `last_count`.
- `last_result` — the numeric/result of the immediately preceding operation.
Every T-edit (§3.6) must therefore **report its change-set** (added/removed/renamed),
not just return a mutated design.

### 3.9 Adversarial validation, scope boundary & delegate list
This basis was **adversarially red-teamed** (4 lenses: structural, functional,
sequential, compound/state). Almost all structural & functional probes reduced to
algorithms over {S,F} + glue; the only real in-scope gaps were the **state/history
(§3.8)**, **control flow (§3.5)**, and **two-design miter/witness (§3.4)** additions
above — i.e. the orchestration dimension, now closed.
- **Out-of-scope boundary (deliberate):** true *multi-cycle sequential* reasoning —
  register power-up values, state reachability, sequential (cross-cycle)
  equivalence, **retiming**. The official frame is combinational (Q30/A21.2:
  DFF.Q=PI, DFF.D=PO), so these are excluded; if ever asked, degrade honestly.
- **Delegate list (niche; route to ABC or Yosys, else decline):** functional
  decomposition, minimal-SOP / prime-implicant cover, NPN canonicalization, exact
  model-counting / signal-probability (#P-hard). Basis can *verify* (F2) but not
  cheaply *synthesize/count* these; none seen in the public set. Prefer the bundled
  industrial back-ends (ABC, Yosys) over hand-rolling — consistent with principle 6.

**Coverage claim:** every Tier-1/Tier-2 gap from the coverage audit composes from
the above with **zero new primitives** — e.g. "list nets with fanout > 4" =
`emit_list(keys(select(metric_map(fanout, all_nets), '>', 4)))`; "FFs by reset" =
`group_by(all_dff, reset)`; "critical path gates" = `emit_path(paths(_, _, longest))`;
"how many gates were removed" = `count(delta_of_last_edit().removed)`.

---

## 4. Interaction protocol (plan-compose loop)

1. **Route.** Deterministic router classifies the prompt. High-confidence single
   capability → **fast path** (execute directly, 0 LLM calls).
2. **Plan (fallback).** If no confident single capability, the LLM planner is given:
   prompt line + **compact design facts** (port list, gate/net counts, gate-type
   histogram — never the netlist) + the **primitive catalog** (schemas). It emits a
   **plan**: a sequence of primitive calls referencing handles.
3. **Execute.** The executor runs the plan deterministically; intermediates are
   stored by handle; the LLM receives only compact summaries (size, head sample).
4. **Iterate.** If the result is incomplete/ambiguous, the LLM refines the plan
   (≤ N steps, budget-guarded). ReAct-style.
5. **Finish.** Render; transforms additionally verify+commit/rollback; update state.

Plan representation — **LOCKED (D1)**: a one-shot **typed JSON IR** over the basis
(AutoEDA-style; `RELATED_WORK_BORROW.md` BORROW-1), emitted via grammar-constrained
decoding and executed deterministically by the planner; the multi-turn ReAct
re-plan is the bounded fallback. Higher-ceiling work (ReAct) is retained only as the
escape hatch — see the ceiling analysis: DSL+re-plan reaches the usable ceiling at a
fraction of the cost.

---

## 5. Correctness & verification model

- **Transforms are transactional.** `clone → apply → equivalence-check
  (ABC/Yosys/sim) → commit or rollback`. A non-equivalent result is never emitted;
  worst case is a no-op. Boundary matched by name (DFF instance), not position.
- **Analysis is exact & spec-faithful.** Each primitive has exactly one definition
  aligned to spec/Q&A (`DEFINITION_AUDIT.md`): combinational depth with DFF.Q as PI;
  fanout counts all sink pins incl DFF CK/RN/SN + PO; constant = functional with
  DFF.Q free; complete path enumeration with honest cap.
- **Independent oracle (test-time only).** `harness/indep.py` re-implements
  analysis from scratch; equivalence cross-checked with ABC/Yosys/iverilog. This is
  the ground truth for the test harness, not shipped in the binary.
- **Plans over analysis primitives inherit exactness** (deterministic backend).

---

## 6. Interpretation & robustness model (L4)

- **Router-first**, LLM fallback (cost). LLM constrained to the primitive/capability
  catalog (no hallucinated ops); arguments validated + informed retry.
- **Robustness work targets two distinct failure modes** (per *On the Robustness of
  Agentic Function Calling*, 2504.00914): (a) novel phrasing of a known op, (b) op
  outside the catalog. Composition (§4) is the answer to (b); router+LLM to (a).
- **Eval harness:** official-prompt-anchored (`harness/llm_official_test.py`) +
  paraphrase / similar-tool adversarial set. Disagreement set = labeled hard cases.
- **Tool descriptions** auto-tuned where possible (PLAY2PROMPT direction) rather than
  hand-disambiguated.

---

## 7. Cost, runtime & packaging

- **Cost:** fast path 0–1 LLM calls; composition bounded iterations + token budget
  guard. CI uses a mock LLM (never a real API). Models: gpt-4o-mini / claude-haiku-4-5
  (A4/A6.3); keys via env override; stable system prompt + tool schema for caching.
- **Runtime limits:** 60s/300s per request, single-threaded. Basic begin/load/write
  operations use 52s/55s cooperative/hard stops. Every other tool has a 294s
  watchdog, and multi-phase optimization stops launching work at 290s.
  First- and second-wave ABC candidates share that absolute deadline. Only
  candidates that satisfy hard constraints and pass proven CEC become
  checkpoints. A timeout restores the latest published checkpoint (or the
  request input when none exists), leaving six seconds to persist the log and
  flush `#END`. Large text artifacts are written to same-directory temporary
  files and atomically published only after completion.
- **Fanout+area requests:** publish the minimum-buffer legal design first.
  Area candidates start from the request pre-state, are re-buffered, ranked by
  final gate count, checked against the fanout limit, and proven equivalent
  before replacing that checkpoint. Raw unconstrained ABC output is never a
  recoverable checkpoint.
- **Packaging:** PyInstaller bundle on RHEL8/TSRI; static ABC binary bundled
  (A15); pyslang + python-sat collected. Native TSRI measurements select the
  contest-specific hand parser by default; an explicit hand-parser rejection
  falls back to bundled pyslang. `CADA_USE_SLANG=1` selects slang-first for
  diagnostics, while `CADA_NO_SLANG=1` disables it.

---

## 8. Open decisions (need confirmation before locking v0.2)

| # | Decision | Options | Default recommendation |
|---|---|---|---|
| D1 | **Plan representation** | (a) function-call chain, multi-turn ReAct; (b) one-shot expression DSL (CodeAct-lite) over a safe interpreter | **(b)** for analysis (1 LLM call, deterministic exec, cheaper) with (a) as the iterate-on-failure mode |
| D2 | **Migration strategy** | (a) keep 61 tools + add primitive fallback (incremental); (b) re-base the 61 tools as presets over primitives (clean, bigger refactor) | **(a) now, (b) gradually** — incremental keeps baseline green |
| D3 | **v1 primitive scope** | analysis/query primitives first; transforms stay as today's guarded ops | **Yes** — prove the composition layer on analysis (no correctness risk), defer transform-composition |
| D4 | **Where the loop lives** | extend `agent.py`, or a new `planner.py` orchestrating L2 | **new `planner.py`** (keeps `agent.py` = routing; planner = composition) |

---

## 9. Build order (once §8 is locked)

Borrowed mechanisms (see `RELATED_WORK_BORROW.md`) are folded in below.

1. **L2 `primitives.py`** — implement the closed set (§3, incl. state/history §3.8
   and control §3.5) as deterministic functions over `Design` + a `Handle`/
   intermediate store; every T-edit reports its change-set. Unit-tested vs `indep`.
2. **Capability re-base (incremental, D2)** — express current 61 tools as primitive
   presets; verify byte-identical answers on all 40 cases (baseline INVARIANT OK).
3. **Typed plan IR + `planner.py` (D1; BORROW-1 AutoEDA)** — typed JSON IR over the
   basis; deterministic executor; server-side arg validation (clip/infer/resolve);
   bounded rule-based repair / re-plan.
4. **Grammar-constrained decoding (BORROW-1)** — in the L7 LLM client, so plans are
   schema-valid by construction (no hallucinated primitive / bad arg type).
5. **Router integration** — fast path → capability; low confidence → planner.
6. **Self-instruct exemplar bank + retrieval (BORROW-2 ChatEDA→RAG)** — `<prompt,
   plan-IR>` pairs for dynamic few-shot (replaces fine-tuning, which is disallowed).
7. **Two-axis eval harness (BORROW-2)** — score plan-correctness AND
   execution-correctness; + paraphrase / similar-tool adversarial set (2504.00914).
8. **T2 multi-fidelity optimize (BORROW-3 ORFS-agent)** — bounded search over ABC
   recipes; cheap proxy prunes, equivalence-verified full eval on finalists.
9. **Coverage close-out** — confirm every A31 family member composes; document.
