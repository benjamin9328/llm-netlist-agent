# Optimization / Transform Scorecard

| case | opt | line | depth | gates | equiv | out basis |
|---|---|---|---|---|---|---|
| test21 |  | Insert buffers wherever needed so that no gate drives more t | 23->25 | 398->433 | equal | BNOX |
| test22 | Y | Reduce the critical path depth through restructuring. Make s | 41->24 | 1949->1730 | equal | ABNOX |
| test23 | Y | Reduce the critical path depth through restructuring. Make s | 33->19 | 683->583 | equal | ABNOX |
| test24 | Y | Optimize the logic to minimize maximum path depth. Ensure fu | 25->18 | 15320->14826 | equal | ANOX |
| test25 | Y | Perform depth optimization on the combinational logic while  | 49->18 | 749->644 | equal | ABNOX |
| test26 | Y | Reduce critical path depth through logic restructuring, ensu | 58->39 | 1834->1655 | equal | ABNOX |
| test27 |  | Find all back-to-back inverter pairs and collapse them into  | 35->35 | 5680->5674 | equal | NOX |
| test27 |  | Delete all gates that do not contribute to any primary outpu | 35->35 | 5674->5673 | equal | NOX |
| test27 | Y | Optimize the logic to minimize maximum path depth, ensuring  | 35->26 | 5673->5480 | equal | ANOX |
| test28 |  | Reconstruct the entire netlist using only AND and NOT gates  | 67->102 | 15581->36320 | equal | AN |
| test28 |  | Find all back-to-back inverter pairs and collapse them into  | 102->102 | 36320->36251 | equal | ABN |
| test28 | Y | Minimize the maximum logic depth of the design, ensuring the | 102->101 | 36251->35987 | equal | AN |
| test29 |  | Reconstruct the entire netlist using only AND and NOT gates  | 201->262 | 2584->4094 | equal | AN |
| test29 |  | Find all back-to-back inverter pairs and collapse them into  | 262->262 | 4094->4078 | equal | AN |
| test29 |  | Find and merge all gate pairs in the design that are functio | 262->262 | 4078->4062 | equal | AN |
| test29 | Y | Minimize the critical path depth of the design, ensuring the | 262->256 | 4062->3998 | equal | AN |
| test30 |  | Reconstruct the entire netlist using only AND and NOT gates  | 24->19 | 918->1682 | equal | AN |
| test30 | Y | Minimize the critical path depth of the design, ensuring the | 19->18 | 1682->1693 | equal | AN |
| test31 |  | Find all back-to-back inverter pairs and collapse them into  | 58->58 | 5442->5437 | equal | NOX |
| test31 |  | Please insert a BUF gate on signal n2 so that each load of n | 58->58 | 5437->5439 | equal | BNOX |
| test33 |  | Convert every XNOR gate in this design to an equivalent NOR- | 326->327 | 64430->87674 | equal | BNOX |
| test33 |  | Try to merge any pairs of gates in this design that compute  | 327->327 | 87674->83616 | equal | BNOX |
| test33 | Y | Optimize the depth of the cone of n8 while ensuring the cone | 327->327 | 83616->83176 | equal | BNOX |
| test34 |  | Reconstruct the entire netlist using only AND and NOT gates  | 58->55 | 24101->42429 | equal | AN |
| test35 |  | Try to replace all XNOR gates in this design with equivalent | 125->127 | 34853->39497 | equal | BNOX |
| test35 |  | Find all pairs of back-to-back inverters (NOT followed by NO | 127->127 | 39497->39446 | equal | BNOX |
| test35 |  | Try to replace all XOR gates in this design with equivalent  | 127->127 | 39446->39860 | equal | BNO |
| test36 | Y | Insert buffers wherever needed so that no signal drives more | 122->126 | 12428->12758 | equal | BNOX |
| test37 | Y | Try to restructure the logic cone of output n8 using only NA | 58->58 | 46979->46994 | equal | BNOX |
| test38 | Y | Try to insert buffers on the reset signal n1 to reduce its f | 26->26 | 4181->4328 | equal | BNOX |
| test38 |  | Find all pairs of back-to-back inverters (NOT followed by NO | 26->26 | 4328->4326 | equal | BNOX |
| test38 |  | Are there any redundant gates in this design that can be rem | 26->26 | 4326->4152 | equal | BNOX |
| test39 |  | Find all pairs of back-to-back inverters (NOT followed by NO | 77->77 | 112114->109704 | equal | BNOX |
| test39 |  | Please insert a BUF gate on signal n2 so that each load of n | 77->77 | 109704->109705 | equal | BNOX |
| test39 |  | Convert every XOR gate in this design to an equivalent 4-NAN | 77->78 | 109705->109963 | equal | BNOX |
| test40 |  | Remap the entire design to use only NAND and NOT gates. Make | 104->103 | 25996->32270 | equal | N |
| test40 |  | Find all pairs of back-to-back inverters (NOT followed by NO | 103->103 | 32270->32162 | equal | N |
| test40 | Y | Optimize the logic cone of output n14 while ensuring the net | 103->103 | 32162->32054 | equal | N |

- design-changing responses: 38
- CONFIRMED equivalence breaks (MUST be 0): 0
- unknown boundary (combinational miter can't align; validate_baseline confirms these via sequential-equiv): 0
- depth-cost questions: total depth reduced 105
- gate/area-cost questions: total gates reduced 0
- fanout-constraint questions: 0 (buffers added to meet the cap; gate count increases by design)
