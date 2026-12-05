# Related Work — what to borrow and fuse into our pipeline

Read of the three closest analogs in agentic-EDA, mapped to our architecture
(`ARCHITECTURE.md`). Each entry: their concrete mechanism → what we borrow →
where it lands in our pipeline.

Sources: ChatEDA (arXiv 2308.10204, TCAD'24), AutoEDA (arXiv 2508.01012),
ORFS-agent (arXiv 2506.08332).

---

## 1. The three analogs in one line each

- **ChatEDA** — NL requirement → task planning → **Python script** generation →
  execute on EDA tools. Uses a *fine-tuned* model (AutoMage, Llama2-70B + QLoRA on
  ~1500 `<requirement, plan, script>` self-instruct examples). **No validation
  layer, no feedback loop**; eval = author A/B/C grading on 50 cases.
- **AutoEDA** — NL → **typed, tool-agnostic JSON IR** (grammar-constrained
  decoding) → server-side **parameter validation** (clip/infer/auto-resolve) →
  **template render to Tcl** → execute; **bounded rule-based repair** on failure.
  100% execution success, 97% fewer tokens than in-context.
- **ORFS-agent** — tool-using agent over OpenROAD; LLM-driven tool selection
  (ToolLLM/Gorilla-style) + **Bayesian / multi-fidelity black-box search** over
  tool parameters to bound iterations.

---

## 2. Theirs vs ours

| Dimension | ChatEDA | AutoEDA | ORFS-agent | **Ours (target)** |
|---|---|---|---|---|
| Granularity | RTL→GDSII flow | RTL→GDSII flow | flow optimization | **gate-level netlist analysis + equiv-preserving transform** |
| Interpretation | fine-tuned model | fine-tuned small model + grammar-constrained | LLM + retrieval | **router-first + LLM (no fine-tune allowed) + retrieval exemplars** |
| Plan form | implicit (Python comments) | **typed JSON IR** | reactive tool calls | **typed IR over a closed primitive basis** |
| Output exec | run Python script | render IR→Tcl (deterministic) | tool calls | **deterministic primitive executor; intermediates by handle** |
| Validation | none (API docs in prompt) | **clip/infer/auto-resolve + schema** | n/a | **arg validation + schema-constrained (we already retry); adopt clip/infer** |
| Feedback loop | **none** | bounded rule-based repair | Bayesian search loop | **bounded re-plan (ReAct fallback) + equivalence-guard rollback** |
| Correctness guarantee | none | none | none | **equivalence-guarded transforms + independent oracle (our differentiator)** |
| Optimization | single flow | single flow | **multi-fidelity search over params** | **borrow: bounded search over ABC recipes** |

**Key takeaway:** ChatEDA's three biggest weaknesses (no validation, no feedback,
subjective correctness) are exactly where our design is already stronger. We are
*ahead* on robustness/correctness; what we lack is the concrete *plan-layer
mechanism* — which **AutoEDA already prototypes**.

---

## 3. What to BORROW, fused into our pipeline

### BORROW-1 — AutoEDA's typed-IR plan layer → our L4 plan-compose (settles D1)
The strongest, most directly reusable.
- **Plan = a typed IR** (JSON) over our basis primitives — not free text and not a
  Python script. Fields: primitive id, typed args (net/gate refs, enums for
  mode/basis, numeric+unit thresholds, lists), and handle references between steps.
- **Grammar-constrained decoding** so the LLM can ONLY emit a schema-valid plan
  referencing real primitives with valid arg types (XGrammar/outlines). This makes
  "hallucinate a tool / wrong arg type" structurally impossible (vs our current
  validate-then-retry).
- **Server-side validation** (AutoEDA's clip/infer/auto-resolve): unknown net →
  nearest-name suggestion or typed error; missing arg → inferred default; conflicting
  constraints → resolved or rejected with a reason.
- **Deterministic executor** runs the IR over the primitive engine; intermediates
  stay backend-side by handle (our principle 4).
- **Bounded rule-based repair**: on validation/exec failure, one informed re-plan
  (our ReAct fallback), capped.
- *Evidence it works:* AutoEDA reports 100% execution success and 97% token
  reduction vs in-context — direct support for "typed IR + constrained decoding +
  deterministic execution" over "LLM writes/limits free output".

### BORROW-2 — ChatEDA's framing + self-instruct exemplars (no fine-tune) → L4 interpretation
- We **cannot fine-tune** (gpt-4o-mini / claude-haiku only). Replace AutoMage's
  fine-tuning with **self-instruct exemplars used for retrieval**: have a strong
  model generate a diverse bank of `<prompt, plan-IR>` pairs over our primitives;
  at run time **retrieve nearest exemplars** as dynamic few-shot (Gorilla/RAG
  pattern). This buys most of fine-tuning's accuracy without training.
- Adopt ChatEDA's **two-axis grading** for our eval harness: score *plan
  correctness* AND *execution correctness* separately (we already have execution
  correctness via the equivalence oracle; add a plan-correctness check vs the
  router reference / official prompts).

### BORROW-3 — ORFS-agent's multi-fidelity search → our T2 OPTIMIZE (the ranking ceiling)
- "Pursue a better solution" is scored only on optimization/ranking. Instead of one
  fixed ABC flow, treat the **optimization recipe** (ABC command sequence/params) as
  a **black-box to search**, **multi-fidelity**: a cheap proxy (fast depth/area
  estimate) prunes candidates; full **equivalence-verified** evaluation runs only on
  finalists; **bounded by the 300s budget**. This is the high-ceiling lever, and it
  sits entirely inside ABC (C++) — no language change needed.

---

## 4. What we already do BETTER — keep, do not regress

1. **Equivalence-guarded transforms + rollback.** None of the three guarantee the
   output is functionally equivalent — they trust the tool. Our clone→apply→prove→
   commit/rollback is a real differentiator and the contest's hard requirement.
2. **Independent verification oracle** (indep + ABC/Yosys cross-check) — none have one.
3. **Spec-faithful analysis definitions** (`DEFINITION_AUDIT.md`) — we reconcile to
   the exact Q&A semantics; they operate at coarse flow granularity with no such need.
4. **Closed primitive basis for open-world analysis coverage** — none of them have a
   composable analysis basis; they orchestrate a handful of fixed flow stages. Our
   basis (`ARCHITECTURE.md` §3) is the novel part of our system.

---

## 5. Net fusion plan (mapped to build order)

| Step | Borrow | Lands in |
|---|---|---|
| Define the **typed plan IR schema** over the basis | AutoEDA | L4 / `planner.py` |
| Add **grammar-constrained decoding** for plan emission | AutoEDA | L7 LLM client |
| Add **server-side arg validation** (clip/infer/resolve) | AutoEDA | L4 executor |
| Build **self-instruct `<prompt, plan-IR>` exemplar bank + retrieval** | ChatEDA→retrieval | L4 router/planner |
| Add **two-axis (plan vs exec) eval** to the harness | ChatEDA | harness |
| Make **T2 OPTIMIZE a bounded multi-fidelity recipe search** | ORFS-agent | L5 / `abc_io` + `optimize` |
| Keep equivalence-guard, oracle, basis | (ours) | L2 / L5 |
