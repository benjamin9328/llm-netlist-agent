#!/usr/bin/env python3
"""
test_semantics.py - Small regression tests for contest-specific semantics.

These are handmade netlists that lock down the DFF boundary policies most likely
to be exercised by hidden prompts.  They run without ABC/Yosys or public cases.
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from netlist import Design, Gate          # noqa: E402
import analysis as an                     # noqa: E402
import funceq as fe                       # noqa: E402
import tools                              # noqa: E402
import transforms as tr                   # noqa: E402
import abc_io                             # noqa: E402
import optimize as opt                    # noqa: E402

failures = []


def check(label, cond, extra=""):
    print("[{}] {}{}".format("PASS" if cond else "FAIL", label,
                             "  -- " + extra if extra else ""))
    if not cond:
        failures.append(label)


def _scalar(names):
    return {n: (None, None) for n in names}


def _add(d, gtype, name, out, fanin, ck=None, rn=None, sn=None):
    g = Gate(gtype, name)
    g.out = out
    g.fanin = list(fanin)
    g.ck, g.rn, g.sn = ck, rn, sn
    d.gates[name] = g
    return g


def _boundary_design():
    """DFF.Q drives comb logic and a DFF control pin; one DFF.Q is PO-only."""
    d = Design()
    d.inputs = _scalar(["a", "b"])
    d.outputs = _scalar(["y", "q_iso", "po_short"])
    d.wires = _scalar(["t", "q0", "u", "qterm", "d1", "d2", "d3", "qdeep"])

    _add(d, "and", "g0", "t", ["a", "b"])
    _add(d, "dff", "r0", "q0", ["t"], ck="a", rn="1'b1", sn="1'b1")

    _add(d, "or", "g1", "u", ["q0", "a"])
    _add(d, "not", "g2", "y", ["u"])
    _add(d, "dff", "rterm", "qterm", ["a"], ck="a", rn="1'b1", sn="q0")

    _add(d, "dff", "riso", "q_iso", ["a"], ck="a", rn="1'b1", sn="1'b1")
    _add(d, "buf", "gpo", "po_short", ["a"])

    _add(d, "and", "gd1", "d1", ["a", "b"])
    _add(d, "or", "gd2", "d2", ["d1", "a"])
    _add(d, "nand", "gd3", "d3", ["d2", "b"])
    _add(d, "dff", "rdeep", "qdeep", ["d3"], ck="a", rn="1'b1", sn="1'b1")

    d.rebuild_index()
    return d


def _constant_state_design():
    d = Design()
    d.inputs = _scalar(["a"])
    d.outputs = _scalar(["q", "forced0"])
    d.wires = _scalar(["q"])
    _add(d, "dff", "r", "q", ["a"], ck="a", rn="1'b1", sn="1'b1")
    _add(d, "and", "gforced0", "forced0", ["q", "1'b0"])
    d.rebuild_index()
    return d


def _fanout_tie_design():
    d = Design()
    d.inputs = _scalar(["a", "b", "c"])
    d.outputs = _scalar(["y0", "y1", "y2"])
    _add(d, "and", "ga0", "y0", ["a", "c"])
    _add(d, "or", "ga1", "y1", ["a", "b"])
    _add(d, "nand", "gb0", "y2", ["b", "c"])
    _add(d, "dff", "rb1", "qb1", ["a"], ck="b", rn="1'b1", sn="1'b1")
    d.rebuild_index()
    return d


def _or_chain_design(n=16):
    d = Design()
    inputs = ["a{}".format(i) for i in range(n + 1)]
    d.inputs = _scalar(inputs)
    d.outputs = _scalar(["y"])
    d.wires = _scalar(["n{}".format(i) for i in range(n)])
    _add(d, "or", "g0", "n0", ["a0", "a1"])
    for i in range(1, n - 1):
        _add(d, "or", "g{}".format(i), "n{}".format(i),
             ["n{}".format(i - 1), "a{}".format(i + 1)])
    _add(d, "or", "g{}".format(n - 1), "y",
         ["n{}".format(n - 2), "a{}".format(n)])
    d.rebuild_index()
    return d


def _duplicate_q_design():
    d = Design()
    d.inputs = _scalar(["clk", "a", "b"])
    d.outputs = _scalar(["q"])
    d.wires = _scalar(["q"])
    _add(d, "dff", "r0", "q", ["a"], ck="clk", rn="1'b1", sn="1'b1")
    _add(d, "dff", "r1", "q", ["b"], ck="clk", rn="1'b1", sn="1'b1")
    d.rebuild_index()
    return d


def _abc_spliced_d_design():
    d = Design()
    d.inputs = _scalar(["clk", "a", "b"])
    d.outputs = _scalar(["q"])
    d.wires = _scalar(["q", "__d_r0"])
    _add(d, "and", "g0", "__d_r0", ["a", "b"])
    _add(d, "dff", "r0", "q", ["__d_r0"], ck="clk", rn="1'b1", sn="1'b1")
    d.rebuild_index()
    return d


def _dff_feedback_design():
    d = Design()
    d.inputs = _scalar(["clk", "a"])
    d.outputs = _scalar(["q"])
    d.wires = _scalar(["q", "d"])
    _add(d, "and", "gfb", "d", ["q", "a"])
    _add(d, "dff", "r", "q", ["d"], ck="clk",
         rn="1'b1", sn="1'b1")
    d.rebuild_index()
    return d


def _many_load_design(n=690):
    d = Design()
    d.inputs = _scalar(["a"] + ["b{}".format(i) for i in range(n)])
    outs = ["y{}".format(i) for i in range(n)]
    d.outputs = _scalar(outs)
    for i, y in enumerate(outs):
        _add(d, "and", "g{}".format(i), y, ["a", "b{}".format(i)])
    d.rebuild_index()
    return d


def _fanout_limit_recovery_design():
    d = Design()
    d.inputs = _scalar(["a"] + ["b{}".format(i) for i in range(5)] + ["junk_in"])
    outs = ["y{}".format(i) for i in range(5)]
    d.outputs = _scalar(outs)
    for i, y in enumerate(outs):
        _add(d, "and", "g{}".format(i), y, ["a", "b{}".format(i)])
    _add(d, "and", "gdangling", "junk", ["a", "junk_in"])
    d.rebuild_index()
    return d


def _and_not_absorption_design():
    d = Design()
    d.inputs = _scalar(["x", "y", "z"])
    d.outputs = _scalar(["o0", "o1"])
    d.wires = _scalar(["xy", "nxy", "nx", "nxz", "nnxz"])
    _add(d, "and", "gxy", "xy", ["x", "y"])
    _add(d, "not", "gnxy", "nxy", ["xy"])
    _add(d, "and", "go0", "o0", ["x", "nxy"])
    _add(d, "not", "gnx", "nx", ["x"])
    _add(d, "and", "gnxz", "nxz", ["nx", "z"])
    _add(d, "not", "gnnxz", "nnxz", ["nxz"])
    _add(d, "and", "go1", "o1", ["x", "nnxz"])
    d.rebuild_index()
    return d


def _po_inverter_pair_design():
    d = Design()
    d.inputs = _scalar(["a"])
    d.outputs = _scalar(["y"])
    d.wires = _scalar(["n"])
    _add(d, "not", "g0", "n", ["a"])
    _add(d, "not", "g1", "y", ["n"])
    d.rebuild_index()
    return d


def _and_chain_to_dff_design(n=16):
    d = Design()
    d.inputs = _scalar(["clk"] + ["a{}".format(i) for i in range(n + 1)])
    d.outputs = _scalar(["q"])
    d.wires = _scalar(["n{}".format(i) for i in range(n)] + ["q"])
    _add(d, "and", "g0", "n0", ["a0", "a1"])
    for i in range(1, n):
        _add(d, "and", "g{}".format(i), "n{}".format(i),
             ["n{}".format(i - 1), "a{}".format(i + 1)])
    _add(d, "dff", "r", "q", ["n{}".format(n - 1)],
         ck="clk", rn="1'b1", sn="1'b1")
    d.rebuild_index()
    return d


def test_dff_boundary_cones():
    d = _boundary_design()

    explicit = an.fanout_cone_gates(d, "q0")
    check("explicit fanout includes DFF terminal",
          explicit == {"g1", "g2", "rterm"}, str(sorted(explicit)))
    check("explicit fanout does not cross terminal DFF.Q",
          "qterm" not in explicit and "rdeep" not in explicit)

    cone = an.directed_cone_gates(d, "q0")
    check("logic cone of DFF.Q is downstream comb only",
          cone == {"g1", "g2"}, str(sorted(cone)))
    check("logic cone depth of DFF.Q counts downstream comb depth",
          an.directed_cone_depth(d, "q0") == 2)

    ctx = tools.Context()
    ctx.design = d
    check("tool cone depth uses official fan-in semantics for DFF.Q",
          " is 0 gate levels." in tools.t_cone_depth({"net": "q0"}, ctx))
    # Q&A A74: asked whether the flip-flop itself belongs in the fan-in cone
    # of its own Q, the organisers answered "DFF itself is included", with A72
    # adding that the flip-flop is the boundary for analysis prompts.  The
    # reporting tools therefore count the boundary flip-flop; the underlying
    # an.fanin_cone_gates stays purely combinational for optimize/transform
    # scoping, which is what the q_iso check below pins down.
    check("tool cone count reports the boundary DFF (A74)",
          "contains 1 gates" in tools.t_fanin_cone_count({"net": "q0"}, ctx))

    iso = an.directed_cone_gates(d, "q_iso")
    check("PO-only DFF.Q has empty unqualified logic cone", iso == set())
    check("PO-only DFF.Q has empty fanin cone", an.fanin_cone_gates(d, "q_iso") == set())


def test_dff_q_optimization_does_not_touch_d_side():
    d = _and_chain_to_dff_design(4)
    d.outputs["y"] = (None, None)
    d.wires["u"] = (None, None)
    _add(d, "nand", "gdown0", "u", ["q", "a0"])
    _add(d, "not", "gdown1", "y", ["u"])
    d.rebuild_index()
    ctx = tools.Context()
    ctx.design = d
    before = [
        (name, gate.type, gate.out, tuple(gate.fanin),
         gate.ck, gate.rn, gate.sn)
        for name, gate in sorted(d.gates.items())
    ]
    ans = tools.dispatch("optimize", {
        "metric": "depth",
        "cone": "q",
        "keep_basis": "nand_not",
        "basis_cone": "q",
    }, ctx)
    after = [
        (name, gate.type, gate.out, tuple(gate.fanin),
         gate.ck, gate.rn, gate.sn)
        for name, gate in sorted(ctx.design.gates.items())
    ]
    check("DFF.Q optimize identifies downstream source cone",
          "downstream combinational cone" in ans, ans)
    check("DFF.Q optimize explicitly excludes D-side logic",
          "next-state logic feeding r.D is outside" in ans, ans)
    check("DFF.Q optimize leaves the complete design unchanged",
          after == before)
    check("DFF.Q optimize reports downstream depth",
          "cost = 2" in ans, ans)


def test_design_depth_endpoint_policy():
    d = _boundary_design()
    po_depth, po_where = an.max_depth_overall(d)
    full_depth, full_where = an.max_comb_depth_full_where(d)

    check("PO-only depth remains separate", po_depth == 2, po_where)
    check("unqualified design depth includes DFF.D endpoints",
          full_depth == 3 and full_where == "flip-flop rdeep.D",
          "{} @ {}".format(full_depth, full_where))


def test_dff_q_is_free_for_constants():
    d = _constant_state_design()
    check("DFF.Q is not always constant from init state alone",
          fe.always_constant(d, "q") is None)
    check("controlling-value logic can still force a constant",
          fe.always_constant(d, "forced0") == 0)


def test_highest_fanout_ties_are_reportable():
    d = _fanout_tie_design()
    pis, fanout = an.highest_fanout_pis(d)
    check("highest-fanout PI reports all ties",
          pis == ["a", "b"] and fanout == 3,
          "{} @ {}".format(pis, fanout))
    ctx = tools.Context()
    ctx.design = d
    ans = tools.dispatch("highest_fanout_pi", {}, ctx)
    check("highest-fanout response lists tied PIs",
          "a, b" in ans and "each driving 3 loads" in ans, ans)


def test_large_path_artifacts_preserve_bits_and_never_overwrite():
    d = Design()
    d.inputs = {"n0": (1, 0)}
    d.outputs = {"n63": (1, 0)}
    d.rebuild_index()
    real_enumerate = an.enumerate_paths

    def fake_enumerate(_design, src, dst, limit=None):
        count = tools.LIST_INLINE_CAP + 1
        size = count if limit is None else min(count, limit)
        return count, [[src, dst] for _ in range(size)]

    with tempfile.TemporaryDirectory() as work_dir:
        ctx = tools.Context(work_dir=work_dir)
        ctx.case_name = "test14"
        ctx.design = d
        try:
            an.enumerate_paths = fake_enumerate
            ctx.current_response_id = 6
            first = tools.t_enumerate_paths(
                {"src": "n0[0]", "dst": "n63[1]"}, ctx)
            ctx.current_response_id = 7
            second = tools.t_enumerate_paths(
                {"src": "n0[1]", "dst": "n63[0]"}, ctx)
            ctx.current_response_id = 6
            repeated = tools.t_enumerate_paths(
                {"src": "n0[0]", "dst": "n63[1]"}, ctx)
            answers = [
                first, second, repeated,
            ]
        finally:
            an.enumerate_paths = real_enumerate

        paths = [answer.split("'")[1] for answer in answers]
        check("large-path filenames map to official response ids",
              paths[0].endswith("test14_response6.txt")
              and paths[1].endswith("test14_response7.txt"),
              str(paths))
        check("repeated large-path requests receive unique filenames",
              len(set(paths)) == 3 and paths[2].endswith(
                  "test14_response6_2.txt"),
              str(paths))
        check("all large-path artifacts remain available",
              all(os.path.isfile(path) for path in paths), str(paths))


def test_abc_basis_remap_is_depth_aware_when_available():
    d = _or_chain_design()
    before = an.max_comb_depth_full(d)
    snap = d.clone()
    used = tr._abc_remap_whole_design(d, "and_not")
    if not used:
        check("ABC-assisted basis remap skipped when backend unavailable", True)
        return
    after = an.max_comb_depth_full(d)
    check("ABC-assisted AND/NOT remap preserves equivalence",
          fe.design_equivalent(snap, d).status == "equal")
    check("ABC-assisted AND/NOT remap emits only AND/NOT",
          all(g.type in ("and", "not") for g in d.gates.values()), str(d.gate_type_counts()))
    check("ABC-assisted AND/NOT remap avoids local-template depth blowup",
          after <= before, "{} -> {}".format(before, after))


def test_comb_view_dedupes_registered_po_drivers():
    c = abc_io.comb_view(_duplicate_q_design())
    outs = [g.out for g in c.gates.values()]
    check("comb-view emits one qbuf per registered PO net",
          outs.count("q") == 1, str(outs))


def test_comb_view_does_not_loop_on_spliced_d_boundary():
    c = abc_io.comb_view(_abc_spliced_d_design())
    dport = "__d_r0"
    drivers = [g for g in c.gates.values() if g.out == dport]
    self_loops = [g.name for g in drivers if dport in g.fanin]
    check("comb-view reuses an already-spliced D boundary driver",
          len(drivers) == 1 and not self_loops,
          "drivers={} self_loops={}".format([g.name for g in drivers], self_loops))


def test_critical_cone_restores_dff_q_boundary_names():
    d = _dff_feedback_design()
    cone = abc_io._scalar_cone_comb(d, "d")
    check("critical cone exposes the real DFF.Q net",
          "q" in cone.inputs and "__q_r" not in cone.inputs,
          str(sorted(cone.inputs)))

    replacement = Design()
    replacement.inputs = _scalar(["__q_r", "a"])
    replacement.outputs = _scalar(["d"])
    _add(replacement, "and", "mapped", "d", ["__q_r", "a"])
    replacement.rebuild_index()
    before = d.clone()
    abc_io._splice_cone(d, "d", replacement)
    check("critical-cone splice removes generated DFF.Q placeholders",
          not abc_io.dff_q_placeholder_leaks(d),
          str(abc_io.dff_q_placeholder_leaks(d)))
    check("critical-cone splice reconnects the real DFF.Q net",
          "q" in d.gates[d.driver["d"]].fanin
          and "__q_r" not in d.gates[d.driver["d"]].fanin,
          str(d.gates[d.driver["d"]].fanin))
    check("DFF.Q boundary-name restoration preserves equivalence",
          fe.design_equivalent(before, d, use_abc=False).status == "equal")

    leaked = before.clone()
    leaked.gates["gfb"].fanin[0] = "__q_r"
    leaked.mark_dirty()
    leaked.ensure_index()
    check("live-design validator detects a leaked DFF.Q placeholder",
          abc_io.dff_q_placeholder_leaks(leaked) == ["__q_r"])
    check("optional refinement rejects a leaked DFF.Q placeholder",
          not opt._refinement_candidate_sane(
              before, leaked, "and_not", None))

    real_path = abc_io._abc_path
    real_run = abc_io.subprocess.run
    subprocess_called = []

    def forbidden_run(*args, **kwargs):
        subprocess_called.append(True)
        raise AssertionError("CEC must reject leaked placeholders before ABC")

    try:
        abc_io._abc_path = lambda: "/fake/abc"
        abc_io.subprocess.run = forbidden_run
        leak_proof = abc_io.abc_cec(before, leaked)
    finally:
        abc_io._abc_path = real_path
        abc_io.subprocess.run = real_run
    check("CEC cannot mask a leaked DFF.Q placeholder",
          leak_proof is None and not subprocess_called)


def test_fanout_limit_uses_minimum_buffer_count():
    d = _many_load_design()
    before = d.total_gate_count()
    added = tr.limit_fanout(d, 16, only_net="a")
    check("fanout limiter uses capacity-minimum buffer count",
          added == 45 and d.total_gate_count() == before + 45,
          "added {}".format(added))
    check("fanout limiter satisfies max-load constraint",
          an.fanout_count(d, "a") <= 16)


def test_fanout_limit_runs_guarded_area_recovery():
    d = _fanout_limit_recovery_design()
    ctx = tools.Context()
    ctx.design = d
    before = d.clone()
    ans = tools.dispatch("limit_fanout", {
        "max_load": 4, "optimize_area": True}, ctx)
    check("fanout limit reports inserted buffers as last_count",
          ctx.last_value == 1 and "Inserted 1 buffer" in ans, ans)
    check("fanout limit area recovery removes safe dangling logic",
          ctx.design.total_gate_count() == before.total_gate_count(),
          "{} -> {}".format(before.total_gate_count(),
                            ctx.design.total_gate_count()))
    check("fanout limit area recovery keeps max-load constraint",
          all(an.fanout_count(ctx.design, n) <= 4
              for n in set(ctx.design.loads) | set(ctx.design.po_bits)))
    check("fanout limit area recovery preserves functionality",
          fe.design_equivalent(before, ctx.design).status == "equal")


def test_strict_basis_cleanup_does_not_create_po_buf():
    d = _po_inverter_pair_design()
    snap = d.clone()
    changed = tr.collapse_inverter_pairs(d)
    check("strict-basis PO inverter collapse still rewrites",
          changed == 1, "changed {}".format(changed))
    check("strict-basis PO inverter collapse avoids BUF",
          all(g.type in ("nand", "not") for g in d.gates.values()),
          str(d.gate_type_counts()))
    check("strict-basis PO inverter collapse preserves equivalence",
          fe.design_equivalent(snap, d).status == "equal")


def test_strict_basis_constant_propagation_does_not_create_po_buf():
    cases = [
        ("AND/NOT constant 0", "and", ["a", "1'b0"],
         {"and", "not"}, "1'b1"),
        ("AND/NOT constant 1", "and", ["1'b1", "1'b1"],
         {"and", "not"}, "1'b0"),
        ("NAND/NOT constant 0", "nand", ["1'b1", "1'b1"],
         {"nand", "not"}, "1'b1"),
        ("NAND/NOT constant 1", "nand", ["a", "1'b0"],
         {"nand", "not"}, "1'b0"),
        ("NOR/NOT constant 0", "nor", ["a", "1'b1"],
         {"nor", "not"}, "1'b1"),
        ("NOR/NOT constant 1", "nor", ["1'b0", "1'b0"],
         {"nor", "not"}, "1'b0"),
    ]
    for label, gtype, fanin, allowed, opposite in cases:
        d = Design()
        d.inputs = _scalar(["a"])
        d.outputs = _scalar(["y"])
        _add(d, gtype, "g0", "y", fanin)
        d.rebuild_index()
        snap = d.clone()

        changed = tr.propagate_constants(d)
        check("{} propagation rewrites PO".format(label),
              changed >= 1, "changed {}".format(changed))
        check("{} preserves strict basis".format(label),
              all(g.type in allowed for g in d.gates.values()),
              str(d.gate_type_counts()))
        drv = d.gates[d.driver["y"]]
        canonical = drv.type == "not" and drv.fanin == [opposite]
        check("{} uses canonical single-NOT PO".format(label), canonical,
              "{}({})".format(drv.type, ", ".join(drv.fanin)))
        check("{} propagation preserves equivalence".format(label),
              fe.design_equivalent(snap, d).status == "equal")

        # Do not call collapse on a non-canonical result: the historical bug
        # would hang the test process instead of reporting a useful failure.
        if not canonical:
            check("{} cleanup reaches a fixed point".format(label), False,
                  "collapse skipped after non-canonical propagation")
            continue
        gate_count = len(d.gates)
        collapsed = tr.collapse_inverter_pairs(d)
        propagated_again = tr.propagate_constants(d)
        collapsed_again = tr.collapse_inverter_pairs(d)
        check("{} cleanup reaches a fixed point".format(label),
              collapsed == 0 and propagated_again == 0 and collapsed_again == 0,
              "collapse {}/{}, propagation {}".format(
                  collapsed, collapsed_again, propagated_again))
        check("{} cleanup does not grow the design".format(label),
              len(d.gates) == gate_count,
              "gates {} -> {}".format(gate_count, len(d.gates)))
        check("{} cleanup preserves equivalence".format(label),
              fe.design_equivalent(snap, d).status == "equal")


def test_and_not_absorption_simplifies_polarity_chains():
    d = _and_not_absorption_design()
    snap = d.clone()
    before0 = an.cone_depth(d, "o0")
    before1 = an.cone_depth(d, "o1")
    changed = tr.simplify_and_not_absorption(d)
    tr.sweep_dangling(d)
    check("AND/NOT absorption rewrites local NAND-chain shapes",
          changed >= 2, "changed {}".format(changed))
    check("AND/NOT absorption preserves equivalence",
          fe.design_equivalent(snap, d).status == "equal")
    check("AND/NOT absorption reduces affected cone depths",
          an.cone_depth(d, "o0") < before0 and an.cone_depth(d, "o1") < before1,
          "o0 {}->{}, o1 {}->{}".format(
              before0, an.cone_depth(d, "o0"), before1, an.cone_depth(d, "o1")))


def test_critical_cone_resynthesis_is_guarded():
    d = _and_chain_to_dff_design()
    snap = d.clone()
    before = an.max_comb_depth_full(d)
    used = abc_io.abc_resynthesize_critical_cone(d, "and_not")
    if not used:
        check("critical-cone ABC resynthesis skipped when backend unavailable", True)
        return
    check("critical-cone resynthesis preserves equivalence",
          fe.design_equivalent(snap, d).status == "equal")
    check("critical-cone resynthesis keeps AND/NOT basis",
          all(g.is_dff or g.type in ("and", "not")
              for g in d.gates.values()), str(d.gate_type_counts()))
    check("critical-cone resynthesis reduces full depth",
          an.max_comb_depth_full(d) < before,
          "{} -> {}".format(before, an.max_comb_depth_full(d)))


def test_global_depth_with_local_basis_stays_local():
    """ABC must not receive a cone-local basis as a whole-design genlib."""
    d = Design()
    d.inputs = _scalar(["a", "b", "c", "d"])
    d.outputs = _scalar(["n5", "y"])
    _add(d, "or", "g_cone", "n5", ["a", "b"])
    _add(d, "xor", "g_outside", "y", ["c", "d"])
    d.rebuild_index()

    seen = {}
    old_available = abc_io.abc_available
    old_abc_optimize = abc_io.abc_optimize
    old_waves = opt._candidate_waves
    old_search = opt._search_recipe_waves

    def fake_abc_optimize(cand, metric="depth", keep_basis=None, **kwargs):
        seen["abc_keep_basis"] = keep_basis
        seen["abc_timeout"] = kwargs.get("timeout")
        return True

    def fake_search(base, waves, run, measure, verify, base_cost, **kwargs):
        seen["candidate"] = run(waves[0][0], 10)
        seen["base_cost"] = base_cost
        return seen["candidate"]

    try:
        abc_io.abc_available = lambda: True
        abc_io.abc_optimize = fake_abc_optimize
        opt._candidate_waves = lambda metric, basis, cone: ([
            ("abc", True, False, ["dch"], "map")], [])
        opt._search_recipe_waves = fake_search
        seen["report"] = opt.optimize(
            d, metric="depth", keep_basis="and_not", basis_cone="n5")
    finally:
        abc_io.abc_available = old_available
        abc_io.abc_optimize = old_abc_optimize
        opt._candidate_waves = old_waves
        opt._search_recipe_waves = old_search

    cand = seen.get("candidate")
    cone = an.fanin_cone_gates(cand, "n5") if cand is not None else set()
    check("local basis is not passed to whole-design ABC",
          seen.get("abc_keep_basis") is None,
          str(seen.get("abc_keep_basis")))
    check("portfolio candidate timeout is forwarded to ABC",
          seen.get("abc_timeout") == 10,
          str(seen.get("abc_timeout")))
    check("invalid hard-constraint baseline is not used for cost rejection",
          seen.get("base_cost") == float("inf")
          and not seen.get("report", {}).get("reverted", True),
          "base_cost={} report={}".format(
              seen.get("base_cost"), seen.get("report")))
    check("local basis candidate remaps only the requested fan-in cone",
          cand is not None and cone and all(
              cand.gates[n].type in ("and", "not") for n in cone),
          str({cand.gates[n].type for n in cone}) if cand is not None else "none")
    check("local basis candidate leaves cone-external gate types available",
          cand is not None and cand.gates["g_outside"].type == "xor",
          cand.gates["g_outside"].type if cand is not None else "none")


def test_optimize_rejects_dff_boundary_cleanup():
    """Do not accept a cheaper cleanup that removes a DFF boundary."""
    d = Design()
    d.inputs = _scalar(["a", "clk"])
    d.outputs = _scalar(["y"])
    d.wires = _scalar(["q_dead"])
    _add(d, "buf", "g_out", "y", ["a"])
    _add(d, "dff", "r_dead", "q_dead", ["a"], ck="clk",
         rn="1'b1", sn="1'b1")
    d.rebuild_index()
    snap = d.clone()

    report = opt.optimize(d, metric="gates", use_abc=False)
    check("optimizer rejects cleanup that changes the DFF boundary",
          report["reverted"] and "r_dead" in d.gates,
          str(report))
    check("reverted DFF-boundary cleanup restores the original design",
          fe.design_equivalent(snap, d).status == "equal")


def test_optimize_acceptance_is_metric_specific():
    check("gate-count optimization requires fewer gates",
          opt._accept_candidate("gates", None, 10, 9, 10, 9))
    check("gate-count optimization rejects ties",
          not opt._accept_candidate("gates", None, 10, 10, 10, 10))
    check("full-depth optimization rejects depth regression",
          not opt._accept_candidate("depth", None, 10, 11, 100, 80))
    check("full-depth optimization accepts neutral depth with fewer gates",
          opt._accept_candidate("depth", None, 10, 10, 100, 80))
    check("full-depth optimization allows bounded gate growth",
          opt._accept_candidate("depth", None, 10, 9, 1000, 3500))
    check("full-depth optimization rejects excessive gate growth",
          not opt._accept_candidate("depth", None, 10, 9, 1000, 6000))
    check("cone-depth optimization rejects neutral cone depth with gate growth",
          not opt._accept_candidate("depth", "n8", 2, 2, 100, 200))
    check("cone-depth optimization accepts neutral cone depth with fewer gates",
          opt._accept_candidate("depth", "n8", 2, 2, 100, 90))
    check("cone-depth optimization accepts real cone-depth improvement",
          opt._accept_candidate("depth", "n8", 3, 2, 100, 300))


def main():
    test_dff_boundary_cones()
    test_dff_q_optimization_does_not_touch_d_side()
    test_design_depth_endpoint_policy()
    test_dff_q_is_free_for_constants()
    test_highest_fanout_ties_are_reportable()
    test_large_path_artifacts_preserve_bits_and_never_overwrite()
    test_abc_basis_remap_is_depth_aware_when_available()
    test_comb_view_dedupes_registered_po_drivers()
    test_comb_view_does_not_loop_on_spliced_d_boundary()
    test_critical_cone_restores_dff_q_boundary_names()
    test_fanout_limit_uses_minimum_buffer_count()
    test_fanout_limit_runs_guarded_area_recovery()
    test_strict_basis_cleanup_does_not_create_po_buf()
    test_strict_basis_constant_propagation_does_not_create_po_buf()
    test_and_not_absorption_simplifies_polarity_chains()
    test_critical_cone_resynthesis_is_guarded()
    test_global_depth_with_local_basis_stays_local()
    test_optimize_rejects_dff_boundary_cleanup()
    test_optimize_acceptance_is_metric_specific()
    print()
    if failures:
        print("SEMANTIC TESTS FAILED: {}".format(failures))
        return 1
    print("SEMANTIC TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
