# Definition Audit — alignment to spec / Q&A (A_QA_20260615)

No reference answers are published (A26), so for *structural* analysis answers the
only ground truth is the spec/Q&A wording. This audit reconciles each analysis
definition against the released clarifications. Measurements run over all 40
public designs (`testcases/cases/*/*.v`).

## 1. Fanout — A29  ✅ aligned (+ hardening)

A29: every sink pin is a fanout load — gate input pins, **DFF .D / .CK / .RN / .SN**,
and **primary-output connections**. "If we only optimize a specific signal we will
specify it in the prompt."

- Coverage OK: the load index is built from `Gate.all_input_nets()`, which already
  includes DFF D/CK/RN/SN; PO connections add +1.
- **Fixed (latent, 0 public occurrence):** `fanout_count` rescanned pins per gate,
  squaring a net tied to two pins of one gate (`and(.A(x),.B(x))`) → k². Replaced
  with the pin-connection count `len(loads[net]) (+PO)` — exact, immune, faster.
- **Fixed (hidden-only, 0 public occurrence):** `limit_fanout` ignored the PO
  connection, so a net that is both a PO and drives gate pins could be left one
  over the cap. The PO now consumes a reserved slot on the source net (it cannot be
  moved behind a buffer); verified a synthetic case caps correctly.

## 2. Depth / cone — A21.2, A33  ✅ aligned, no change

- A21.2 "combinational depth only; treat DFF.Q as primary inputs": `comb_driver_gate`
  returns None for PI / const / **DFF.Q** / floating → depth 0; DFFs stop traversal.
- A33 "an empty net needs no extra depth node": source nets contribute 0; only gate
  instances add +1 (incl. buf/not). The optimizer's cost spans PO bits **and** DFF.D.

## 3. Functional constant — A21.1  ⚠️ interpretation pinned, see below

A21.1: "A signal is functionally constant if it provably remains 0 or 1 for all
possible inputs. The DFF initial state is 0, and X values are ignored." (Answered
for test31 Q8 "Is output n16 always 0 regardless of all inputs?")

### 3a. "always constant" value query — DFF.Q kept FREE (no init-0 pin)
Two readings of the "DFF initial state is 0" clause:
- **A (chosen):** DFF.Q is a free primary input; a signal is constant only if forced
  for *every* PI and register state (structurally/functionally tied).
- **B (rejected):** pin DFF.Q = 0 and evaluate at the reset snapshot.

**Measured impact of B:** 1554 / 1924 register-fed nets (≈80%) flip from
"not constant" to "constant 0" — i.e. B labels every signal that merely happens to
be 0 at reset as "always 0". That is not the engineering meaning of "always 0
regardless of all inputs", so **B is rejected** and `always_constant` keeps DFF.Q
free (the original behavior). The init-0 clause is treated as a terse aside to a
compound question, not a global pin. (Earlier a vacuous glob made B look like a
0-impact change; the correct `testcases/cases/*/*.v` glob exposed the 1554-net
swing — recorded here so the trap is not repeated.)

### 3b. "constant input" report — now FUNCTIONAL  ✅ improved
A21.1 says "constant" includes functionally-constant signals, not only literal ties.
`gates_with_const_input` now matches a literal `1'b0/1'b1` tie **or** a net forced
constant by upstream controlling-value propagation (`analysis.constant_nets`,
O(gates)). DFF.Q is intentionally **not** a constant input (it is a register
output, distinct from 3a). 0 public-case change; catches the un-simplified hidden
case (e.g. `and(x,1'b0)` feeding another gate).

## 4. Path enumeration — A21.3, A16  ✅ aligned (+ honesty)

- A21.3 "complete enumeration means list every path literally; large → file + path"
  and A16 "full enumerated lists are expected; large sets → file": `enumerate_paths`
  returns the **exact** count and, above the inline cap (100), writes every path to
  a file and returns the path. List-style sets (e.g. test35's 19,682 NANDs) spill
  to file the same way.
- **Fixed:** `PATH_COUNT_CAP = 10_000_000` previously truncated silently; the count
  is now reported as "at least N (enumeration capped …)" once the cap is hit, so a
  pathological design is never silently under-reported.
