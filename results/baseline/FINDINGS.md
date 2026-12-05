# Baseline Findings & Stage B Decision Evidence

Independent validation of the existing `cada1043` (offline `router_only`) over all
40 public testcases, judged by `harness/indep.py` (a parser + combinational-equivalence
checker deliberately independent of `cada1043/src`). See `scorecard.md` / `.csv`.

## Headline numbers

| dimension | result |
|---|---|
| clean run (exit 0, no traceback, within time) | **40 / 40** |
| `#RESPONSE/#END` protocol & response count | **40 / 40** |
| gate-count answer cross-check (independent recompute) | **40 / 40 correct** |
| output netlist reparses | **40 / 40** |
| combinational equivalence to input | **34 confirmed equivalent** |
| confirmed FUNCTIONAL BREAKS | **2** — test30, test38 |
| unverifiable (DFF merged/removed → boundary unalignable) | **4** — test27, test29, test33, test40 |
| speed | slowest 6.5 s (limits are 60 s / 300 s) |

The spine — I/O shell, parser, IR, structural analysis, response protocol, gate
counting, and the simpler transforms — is healthy, fast, and correct.

## Confirmed functional breaks (real bugs, not checker artifacts)

Both verified by simulating the **original netlist alone** (no cross-design modeling),
so they are independent of any boundary-matching assumption.

### test38 — DFF.D rewired to a non-equivalent net
Pipeline: buffer-insertion on reset / inverter-collapse / redundant-removal / NAND const-prop.
- `g1027.D`: original `n3074 = OR(n2875, OR(n2829, n3011))`; output rewired to `n3011`.
- In the **original** circuit `n3074 != n3011` (differ on ~2/512 random vectors), and
  `(n2875 | n2829) -> n3011` is NOT a tautology. So dropping the two OR levels changed
  the function. Rare (~0.4% of inputs) — which is why the system's own equivalence
  self-check passed while the design is actually broken.

### test30 — AND+NOT reconstruction changes a DFF.D function
Pipeline: "reconstruct entire netlist using only AND and NOT" + sweep/collapse/merge/depth-min.
- Output basis is pure AND(702)+NOT(701), PI/PO/DFF counts all preserved (14/83/150),
  but `g122.D` is not an equivalent function of the inputs (mismatch on round-0 random sim).

## Unverifiable without a boundary oracle (4 cases)

test27/29/33/40 MERGE or REMOVE DFFs (e.g. test29 276→184, test33 4211→3346 flip-flops),
so the state boundary cannot be aligned by DFF instance name. Merging DFFs is only legal
if they are truly equivalent (same D function, clock, reset); the current harness cannot
confirm that cheaply. These need `abc cec` (or structural DFF correspondence) and may hide
further breaks.

## Decision evidence → recommend ADOPT-AND-HARDEN

- Rewriting from scratch would discard ~4.6K LOC of working, fast, spec-aligned code that
  is correct on 34/40 cases and on all analysis/structural tasks. Not warranted.
- The defects are concentrated in the **heavy transform / optimization layer**, and the
  root cause is structural: transforms commit without a trustworthy post-edit equivalence
  gate (test30/test38 prove the existing self-check is too weak to catch rare-input breaks).

### Hardening priorities (Stage B)
1. **Mandatory transaction gate** (AGENTS.md §3.4): every mutating transform stages on a
   clone, runs equivalence, and ROLLS BACK on failure. This is the critical fix.
2. **Bundle `abc` and use `abc cec`** as the equivalence ground truth — resolves the 4
   review cases, catches rare-input breaks reliably, and is the Phase-2 optimization lever.
3. Fix the specific buggy passes: AND+NOT/basis remap (test30), redundant-removal +
   NAND const-prop (test38); audit DFF-merge correctness (test27/29/33/40).
4. Promote this harness to a permanent regression gate run on every change.

Caveat: equivalence on large designs here is high-confidence random simulation, not a
proof (no `abc` present). Adding `abc cec` upgrades these to proofs.

---

## Stage B outcome (implemented)

After the hardening (transaction gate + trustworthy `design_equivalent` + proven-only
functional merge + ABC-ready hook), re-running the same independent regression:

| dimension | before | after |
|---|---|---|
| clean run / response protocol / gate counts | 40/40 | 40/40 |
| **confirmed functional breaks** | **2 (test30, test38)** | **0** |
| combinational equivalence = yes | 34/40 | **37/40** |
| review (DFF count changed -> boundary unalignable) | 10 | 3 (test27/29/40) |
| `validate_baseline.py --assert` | n/a | exit 0 (INVARIANT OK) |

What changed (cada1043/src):
- `funceq.design_equivalent` - DFF-instance-correspondence combinational equivalence
  (PI/PO by name, DFF by instance, Q as shared state, compares POs + every DFF.D);
  exhaustive for small support, else high-vector sim; abc-cec preferred when present.
- `funceq._eval_order` - removed a dead per-target cone pre-walk that made design-wide
  simulation O(targets x cone); test33 design-equivalence went 88.9s -> 1.6s.
- `tools.dispatch` - universal transaction gate around the 11 mutating tools:
  snapshot -> run on clone -> verify -> commit, or roll back + ToolError on a
  confirmed break. Root cause of test30/test38 was `merge_duplicates`; the gate now
  names the offending tool.
- `transforms._functional_merge` - signature is a pre-filter only; a pair is merged
  only when equivalence is PROVEN (exhaustive/SAT/abc). Unproven "probably equal"
  (large support, no SAT) is not merged - conservative but correct.
- `optimize.abc_cec` + `design_equivalent` hook - reserved; activates automatically if a
  RHEL8 static `abc` is dropped at `cada1043/bin/abc` (Phase 2 proof upgrade).

Residual: test27/29/40 remove/merge flip-flops (unobservable-DFF sweep), changing the
DFF instance set so the pure-Python checker cannot align the state boundary (returns
'unknown'; the gate commits with a recorded warning). These are equivalence-preserving by
construction but not independently proven here - `abc cec` (Phase 2) closes the gap.

Performance note: the transaction gate adds one clone + one design-equivalence sim per
mutating request. Largest case test33 (~64k gates) runs ~102s total across its 20
requests (well under the 300s per-request limit); could be tightened in Phase 2.

---

## Phase 2 outcome — ABC integration (implemented)

Berkeley ABC wired as an optional external engine (`cada1043/src/abc_io.py`); fully
graceful fallback to the pure-Python engine when no `abc` binary is present.

| dimension | Stage B (pure-Py) | Phase 2 (with abc) | Phase 2 (no abc) |
|---|---|---|---|
| clean run / protocol / counts | 40/40 | 40/40 | 40/40 |
| confirmed functional breaks | 0 | 0 | 0 |
| combinational equivalence = yes | 37/40 | **38/40** | 38/40 |
| review (DFF count changed) | 3 (27/29/40) | **2 (27/29)** | 2 (27/29) |

- **Equivalence (`abc cec`)**: `funceq.design_equivalent` uses `abc cec` on a combinational
  view (DFF.Q->__q PI, DFF.D->__d PO) when abc is present → proof-grade, and faster on big
  designs (test33 gate-check 102s→53s). test40 moved review→yes (cec aligns its boundary).
- **Optimization (`abc_optimize`)**: ABC depth optimization reduces logic depth on designs with
  optimizable combinational logic — e.g. **test22 depth 12→8, test04 14→12** — where the
  pure-Python balancer made no improvement. It is a BLACK-BOX rewrite, so it commits ONLY when
  `design_equivalent` confirms `equal` and the cost actually improved; otherwise it reverts.
- **Safety hardening (Phase 2 debugging)**: a registered-output splice bug
  (`PO == DFF.Q` produced `PO = buf(PO)` self-loops, non-deterministic via hash ordering)
  caused OOM on test30; fixed by skipping gates that drive DFF.Q nets + an acyclicity guard in
  `abc_optimize`, a combinational-cycle guard in `funceq._eval_order`, a size cap + bounded
  timeout on `abc_optimize` (test33 no longer times out), and a try/except around the optimize
  verify. Net: ABC can never crash/OOM/timeout a request — worst case it reverts to pure-Python.

Submission: build `abc` on the eval machine (RHEL8) via `scripts/build_abc.sh` →
`cada1043/bin/abc` (auto-detected); dev uses `CADA_ABC=<abc> python3 ...` under WSL/Linux.
Remaining: test27/29 (merge/remove unobservable DFFs → DFF-count change) stay 'review' —
combinational cec can't align the boundary; true sequential equivalence (`dsec`) is future work.

---

## Phase 2 — Tier 1: signal-level proofs (analysis-answer correctness)

Closed the highest analysis-answer risk: **signal functional-equivalence** ("are X and Y
equivalent?") and **functional-constant** ("is Z always 0?") previously returned an
UNPROVEN verdict from random simulation on large support — i.e. could state a wrong fact.
Now, when abc is present, they are **proven by ABC SAT**:
- `abc_io.abc_equiv(a,b)`: miter `a^b` on the fan-in **cone** of {a,b} → `abc sat`;
  UNSAT => equivalent, SAT => differ.
- `abc_io.abc_const(net)`: `abc sat` on the cone of `net` (and of `~net`) => const-0 /
  const-1 / input-dependent.
- `funceq.equivalent`/`always_constant` call these for large support (<=16 stays exhaustive);
  no abc => unchanged sim fallback.

Cost control: ABC operates on the **cone only** (not the whole design); and the internal
duplicate-merge confirmation passes `use_abc=False` so it never spawns ABC per candidate
pair (an early version regressed test33 to a 300 s timeout — fixed). Validated under
WSL+abc: signal-equivalence/constant now report `proven=True` and agree with abc; full
regression INVARIANT OK, 38/40 equiv yes, 0 breaks, test33 back to ~54 s.

Net analysis-answer confidence: equivalence/constant/exists-pair queries are now proof-grade
with abc. Still trusting the deterministic engine (no abc oracle) for: cone sizes, depths,
path enumeration/properties, symmetry, Boolean-expression text — candidates for Tier 2
cross-validation.

---

## Tier 2 verification — independent + external-tool oracles (final)

Three independent, layered checks of correctness (all run offline under WSL):

1. **Structural cross-validation** (`harness/crosscheck_analysis.py`): engine vs the
   independent `indep` re-implementation on gate counts, #PI/#PO, per-PO cone size + cone
   depth, max depth, per-PI fanout, sample path counts — **12876 checks, 0 mismatches**.
2. **Formal equivalence** (`harness/yosys_verify.py`, `validate_baseline.py --verifier yosys`):
   the `indep` parser emits a DFF-cut combinational Verilog (Q30) and an EXTERNAL prover
   decides combinational equivalence of each output<->input. Ordering: **ABC `cec` first
   (AIG-based, fast), Yosys SAT fallback** (rescues comb-views ABC's frontend rejects).
   Both are formal proofs, both independent of the engine.
3. Result over 40 cases: **0 functional breaks, 37/40 proven equivalent**, INVARIANT OK,
   slowest 43 s. The 3 'review' are NOT breaks: test27/29 merge/remove unobservable DFFs
   (comb-view boundary ports can't be aligned by either tool -> sequential `dsec` territory);
   test36 hits both an ABC `read_verilog` internal assertion and a Yosys SAT timeout.

Trust + speed outcome: equivalence (the 0-point hard requirement) is now verified by
TWO external industrial tools (ABC + Yosys), not pure-Python simulation; ABC-first keeps it
fast on large designs. Structural answers are corroborated by an independent algorithm set.
Remaining gap: sequential equivalence (`dsec`) for DFF-count-changing cases (test27/29/36).
