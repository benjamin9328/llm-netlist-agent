# Baseline Scorecard (existing cada1043, router_only, offline)

| case | run | resp | out reloads | equiv | count xcheck | max block | secs | notes |
|---|---|---|---|---|---|---|---|---|
| test01 | OK | 3/3 OK | OK | yes | n/a | 175 | 0.34 |  |
| test02 | OK | 4/4 OK | OK | yes | ok | 177 | 0.36 |  |
| test03 | OK | 4/4 OK | OK | yes | n/a | 173 | 0.36 |  |
| test04 | OK | 4/4 OK | OK | yes | n/a | 172 | 0.29 |  |
| test05 | OK | 4/4 OK | OK | yes | n/a | 615 | 0.29 |  |
| test06 | OK | 5/5 OK | OK | yes | ok | 174 | 0.25 |  |
| test07 | OK | 6/6 OK | OK | yes | ok | 174 | 0.31 |  |
| test08 | OK | 7/7 OK | OK | yes | ok | 2869 | 0.27 |  |
| test09 | OK | 8/8 OK | OK | yes | ok | 176 | 0.31 |  |
| test10 | OK | 9/9 OK | OK | yes | ok | 250 | 0.32 |  |
| test11 | OK | 10/10 OK | OK | yes | ok | 188 | 0.17 |  |
| test12 | OK | 11/11 OK | OK | yes | ok | 2313 | 1.53 |  |
| test13 | OK | 12/12 OK | OK | yes | ok | 174 | 0.35 |  |
| test14 | OK | 13/13 OK | OK | yes | ok | 177 | 10.01 |  |
| test15 | OK | 14/14 OK | OK | yes | ok | 2507 | 0.16 |  |
| test16 | OK | 15/15 OK | OK | yes | ok | 180 | 0.53 |  |
| test17 | OK | 16/16 OK | OK | yes | ok | 180 | 0.23 |  |
| test18 | OK | 17/17 OK | OK | yes | ok | 179 | 0.77 |  |
| test19 | OK | 18/18 OK | OK | yes | ok | 4383 | 0.25 |  |
| test20 | OK | 19/19 OK | OK | yes | ok | 848 | 0.57 |  |
| test21 | OK | 5/5 OK | OK | yes | ok | 174 | 0.27 |  |
| test22 | OK | 5/5 OK | OK | yes | ok | 175 | 2.4 |  |
| test23 | OK | 6/6 OK | OK | yes | ok | 174 | 1.78 |  |
| test24 | OK | 7/7 OK | OK | yes | ok | 178 | 15.72 |  |
| test25 | OK | 9/9 OK | OK | yes | ok | 174 | 2.36 |  |
| test26 | OK | 8/8 OK | OK | yes | ok | 175 | 2.37 |  |
| test27 | OK | 8/8 OK | OK | yes | ok | 176 | 8.74 |  |
| test28 | OK | 8/8 OK | OK | yes | ok | 176 | 9.78 |  |
| test29 | OK | 9/9 OK | OK | yes | ok | 175 | 7.11 |  |
| test30 | OK | 9/9 OK | OK | yes | ok | 174 | 4.1 |  |
| test31 | OK | 20/20 OK | OK | yes | ok | 803 | 1.15 |  |
| test32 | OK | 20/20 OK | OK | yes | ok | 177 | 2.61 |  |
| test33 | OK | 20/20 OK | OK | yes | ok | 204 | 62.78 |  |
| test34 | OK | 12/12 OK | OK | yes | ok | 196 | 2.95 |  |
| test35 | OK | 20/20 OK | OK | yes | ok | 506 | 7.17 |  |
| test36 | OK | 17/17 OK | OK | yes | ok | 178 | 1.39 |  |
| test37 | OK | 18/18 OK | OK | yes | ok | 181 | 7.19 |  |
| test38 | OK | 20/20 OK | OK | yes | ok | 176 | 1.44 |  |
| test39 | OK | 20/20 OK | OK | yes | ok | 3754 | 19.21 |  |
| test40 | OK | 19/19 OK | OK | yes | ok | 235 | 10.2 |  |

## Summary

- cases: 40
- clean run: 40/40
- response-count ok: 40/40
- equivalence yes: 40/40
- equivalence NO (functional break): none
- equivalence review (boundary/rename mismatch): none
- equivalence error (parse fail): none
- gate-count cross-check mismatch: none
- crashed / not clean: none
- slowest: test33=62.78s, test39=19.21s, test24=15.72s, test40=10.2s, test14=10.01s

Notes: equivalence verified FORMALLY (ABC cec on a by-name miter, with a sequential equiv_induct fallback for DFF-set-change cases) -- a proof, not simulation.
'review' means the output's PI/PO/DFF boundary net set differs from the input (often a legitimate rename) and needs manual confirmation.
