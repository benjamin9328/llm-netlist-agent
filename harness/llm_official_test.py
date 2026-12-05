#!/usr/bin/env python3
"""
llm_official_test.py  -  LLM routing vs the router on the OFFICIAL 40 prompts.

Unlike llm_fallback_test (my paraphrases) and llm_hidden_test (my invented
phrasings), this anchors on the ORGANISERS' actual prompt wording: every
non-empty line of every testcase prompt.txt.  The deterministic router's
decision on those lines is the reference (the router is verified correct on the
public set), and we measure how often the LLM, asked the same official prompt,
picks the same tool.  Disagreements pinpoint which tools the model confuses on
REAL wording -- the signal for tightening tool descriptions/boundaries.

Needs CADA_OPENAI_KEY in a gitignored .env.  Run:
    python harness/llm_official_test.py [--provider openai|anthropic]
"""
import argparse
import collections
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, ".."))
CASES = os.path.join(REPO, "testcases", "cases")
sys.path.insert(0, os.path.join(REPO, "cada1043", "src"))


def _load_env():
    p = os.path.join(REPO, ".env")
    if os.path.isfile(p):
        for ln in io.open(p, encoding="utf-8", errors="replace"):
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def _official_prompts():
    """Yield (case, prompt_line) for every non-empty official prompt line."""
    for i in range(1, 41):
        c = "test%02d" % i
        f = os.path.join(CASES, c, "prompt.txt")
        if not os.path.isfile(f):
            continue
        for ln in io.open(f, encoding="utf-8", errors="replace"):
            ln = ln.strip()
            if ln:
                yield c, ln


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="openai", choices=("openai", "anthropic"))
    ap.add_argument("--offset", type=int, default=0, help="skip the first N routed official prompt lines")
    ap.add_argument("--n", type=int, default=0, help="limit to N routed official prompt lines (0=all)")
    args = ap.parse_args(argv)
    _load_env()
    import router
    import llm_client
    import tools
    import agent

    model = "gpt-4o-mini" if args.provider == "openai" else "claude-haiku-4-5"
    llm = llm_client.LLMClient({"provider": args.provider, args.provider: {"model": model},
                                "generation": {"temperature": 0.2, "max_output_tokens": 1024}})
    if not llm.available():
        print("No API key for provider '%s'." % args.provider)
        return 2

    routed = []
    for case, prompt in _official_prompts():
        ref = router.route(prompt)
        if ref:
            routed.append((case, prompt, ref[0]))

    selected = routed[args.offset:]
    if args.n:
        selected = selected[:args.n]

    agree = disagree = 0
    confusions = collections.Counter()
    examples = {}
    for case, prompt, ref_tool in selected:
        llm.begin_response()
        res = llm.complete(agent.SYSTEM_PROMPT, prompt, tools.TOOL_SCHEMAS)
        got = res[1] if (res and res[0] == "tool") else None
        if got == ref_tool:
            agree += 1
        else:
            disagree += 1
            key = "%s -> %s" % (ref_tool, got)
            confusions[key] += 1
            examples.setdefault(key, (case, prompt))

    total = agree + disagree
    print("\n== %s vs router on OFFICIAL prompts: %d/%d agree ==" % (model, agree, total))
    print("slice: offset=%d n=%d routed_total=%d" % (args.offset, len(selected), len(routed)))
    if confusions:
        print("disagreements (router_tool -> llm_tool):")
        for k, n in confusions.most_common():
            c, p = examples[k]
            print("  %3dx  %-40s | %s: %s" % (n, k, c, p[:60]))
    print("\nusage: %d calls, est $%.4f" % (llm.usage["calls"], llm.usage["cost"]))
    return 0 if disagree == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
