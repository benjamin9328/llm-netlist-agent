#!/usr/bin/env python3
"""
llm_fallback_test.py  -  Measure the REAL LLM's tool-routing accuracy.

The deterministic router handles known wordings; the LLM is the fallback for
novel/hidden phrasings.  This sends each labelled paraphrase straight to the
model (bypassing the router) and checks whether it picks the correct tool --
i.e. how reliable the fallback is on its own.  Reports per-case result, overall
accuracy, failure modes, and the token/cost total (gpt-4o-mini is ~$0.0002/call).

Needs a key: put CADA_OPENAI_KEY (or OPENAI_API_KEY / the anthropic vars) in a
gitignored .env at the repo root, or export it.  Run:
    python harness/llm_fallback_test.py [--provider openai|anthropic] [--n N]
"""
import argparse
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "cada1043", "src"))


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
    ap.add_argument("--n", type=int, default=0, help="limit to first N cases (0=all)")
    args = ap.parse_args(argv)

    _load_env()
    import router_paraphrases as rp
    import llm_client
    import tools
    import agent

    model = "gpt-4o-mini" if args.provider == "openai" else "claude-haiku-4-5"
    cfg = {"provider": args.provider,
           args.provider: {"model": model},
           "generation": {"temperature": 0.2, "max_output_tokens": 1024}}
    llm = llm_client.LLMClient(cfg)
    if not llm.available():
        print("No API key for provider '%s' (set CADA_%s_KEY in .env)."
              % (args.provider, args.provider.upper()))
        return 2

    cases = rp.CASES if not args.n else rp.CASES[:args.n]
    ok = wrong = notool = 0
    fails = []
    for case in cases:
        prompt, expected = case[0], case[1]
        llm.begin_response()
        res = llm.complete(agent.SYSTEM_PROMPT, prompt, tools.TOOL_SCHEMAS)
        if res is None:
            notool += 1
            fails.append((prompt, expected, "API error/none"))
            continue
        kind, name = res[0], (res[1] if len(res) > 1 else None)
        if kind != "tool":
            notool += 1
            fails.append((prompt, expected, "no tool (text)"))
        elif name == expected:
            ok += 1
        else:
            wrong += 1
            fails.append((prompt, expected, "got " + str(name)))

    n = len(cases)
    print("\n== %s tool-routing accuracy: %d/%d correct ==" % (model, ok, n))
    if fails:
        print("misses (%d):" % len(fails))
        for p, e, why in fails:
            print("  want %-22s %-22s | %s" % (e, why, p[:54]))
    u = llm.usage
    print("\nusage: %d calls, prompt=%d completion=%d tokens, est $%.4f"
          % (u["calls"], u["prompt_tokens"], u["completion_tokens"], u["cost"]))
    return 0 if wrong == 0 and notool == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
