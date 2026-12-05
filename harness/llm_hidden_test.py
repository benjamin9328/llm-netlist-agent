#!/usr/bin/env python3
"""
llm_hidden_test.py  -  Stress the LLM fallback with HIDDEN-STYLE wording.

llm_fallback_test.py reuses the 62 paraphrases the deterministic router already
handles.  This file instead uses deliberately NOVEL phrasings -- worded unlike
both the public prompts and the router's regexes -- to estimate how the fallback
behaves on genuinely unseen requests (the real hidden-prompt scenario).  Reports
tool-routing accuracy, misses, and cost.

Some entries accept more than one defensible tool (alts).  Needs a key in a
gitignored .env (CADA_OPENAI_KEY).  Run:
    python harness/llm_hidden_test.py [--provider openai|anthropic]
"""
import argparse
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(REPO, "cada1043", "src"))

# (prompt, expected_tool, {acceptable alternatives})
CASES = [
    ("Pull in the circuit stored at design/top.v.", "load_design", set()),
    ("Save the current netlist out to result.v please.", "write_design", set()),
    ("Give me a breakdown of how many of each gate kind there are.", "count_gates_by_type", set()),
    ("Roughly how big is this circuit, gate-wise, in total?", "total_gate_count", set()),
    ("How much logic sits behind primary output n7?", "fanin_cone_count", set()),
    ("What's the logic-level depth of everything feeding n3?", "cone_depth", set()),
    ("What's the longest combinational path length from n0 over to n12?", "depth_between", set()),
    ("What's the worst-case logic depth found anywhere in the design?", "max_depth_overall", set()),
    ("How deep is the longest path from an input to a flip-flop's D pin?", "max_pi_to_dff_d", set()),
    ("To how many places does signal n5 fan out?", "fanout", set()),
    ("Which input pin ends up driving the most gates?", "highest_fanout_pi", set()),
    ("Tell me about gate g3 -- its kind and what its pins hook to.", "gate_info", set()),
    ("Which gates does g0 directly feed into?", "gates_driven_by", {"immediate_successors", "gates_connected_to_output"}),
    ("If I cut wire n9, does that sever every input from every output?", "is_cut", set()),
    ("Do all routes from n0 to n4 have to go through gate g2?", "every_path_through", set()),
    ("Is there any route from n0 to n4 that steers clear of n9?", "path_exists_avoiding", set()),
    ("Lay out every single route from n0 to n10 for me.", "enumerate_paths", set()),
    ("Do signals n1 and n2 end up computing the very same function?", "equivalent_signals", set()),
    ("Is the circuit right now still behaving like the one we first loaded?", "equivalent_to_original", set()),
    ("Is n8 just stuck at a fixed value no matter the inputs?", "always_constant", set()),
    ("Does input n1 actually influence output n8 in any way?", "depends_on", set()),
    ("Express output n16 as a Boolean formula over the primary inputs.", "boolean_expression", set()),
    ("Is the function at n11 unchanged if I swap inputs n3 and n9?", "symmetric", set()),
    ("What are all the input ports and how wide is each?", "list_primary_inputs", set()),
    ("How many I/O ports does this design have in total?", "count_pi_po", set()),
    ("Which flip-flops are clocked by n0?", "dffs_by_clock", set()),
    ("Which output bit is the hardest to produce -- the deepest cone?", "deepest_output", set()),
    ("Pop in buffers so that no signal ever drives more than 8 loads.", "limit_fanout", set()),
    ("Get rid of any back-to-back inverter pairs.", "collapse_inverters", set()),
    ("Fold together gates that are functionally identical.", "merge_duplicates", set()),
    ("Strip out logic that doesn't reach any output.", "sweep_dangling", set()),
    ("Rebuild the whole thing using just NAND and NOT gates.", "remap_basis", set()),
    ("Break every XOR apart into NAND gates.", "decompose", set()),
    ("Restructure to shorten the critical path.", "optimize", set()),
    ("Point out any AND gates that have one input tied to 0.", "gates_with_const", set()),
    ("Rename the net n74 to renamed_wire everywhere.", "rename_net", set()),
]


def _load_env():
    p = os.path.join(REPO, ".env")
    if os.path.isfile(p):
        for ln in io.open(p, encoding="utf-8", errors="replace"):
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="openai", choices=("openai", "anthropic"))
    args = ap.parse_args(argv)
    _load_env()
    import llm_client
    import tools
    import agent

    model = "gpt-4o-mini" if args.provider == "openai" else "claude-haiku-4-5"
    llm = llm_client.LLMClient({"provider": args.provider, args.provider: {"model": model},
                                "generation": {"temperature": 0.2, "max_output_tokens": 1024}})
    if not llm.available():
        print("No API key for provider '%s'." % args.provider)
        return 2

    ok = 0
    fails = []
    for prompt, expected, alts in CASES:
        llm.begin_response()
        res = llm.complete(agent.SYSTEM_PROMPT, prompt, tools.TOOL_SCHEMAS)
        name = res[1] if (res and res[0] == "tool") else None
        if name == expected or name in alts:
            ok += 1
        else:
            fails.append((expected, name, prompt))
    n = len(CASES)
    print("\n== %s HIDDEN-style routing: %d/%d correct ==" % (model, ok, n))
    for e, g, p in fails:
        print("  want %-22s got %-22s | %s" % (e, g, p[:52]))
    u = llm.usage
    print("\nusage: %d calls, est $%.4f" % (u["calls"], u["cost"]))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
