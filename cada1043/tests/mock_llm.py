"""
mock_llm.py  -  A drop-in fake LLM for tests, so unit/regression tests NEVER
hit a real API (cost + determinism).

The Agent only needs an object with `available()` and
`complete(system, user, tools) -> ("tool", name, args) | ("text", content)`.
MockLLM returns a canned decision per request -- effectively feeding the agent
an intent JSON directly, e.g.

    llm = MockLLM({"how deep is out3 from in0?":
                   ("tool", "depth_between", {"src": "in0", "dst": "out3"})})
    agent = Agent(ctx, llm=llm, mode="llm_first")

Default (no mapping match) returns a plain-text reply so the agent path is
exercised without any network call.  Tracks call count for assertions.
"""
from typing import Dict, List, Optional, Tuple


class MockLLM:
    def __init__(self, responses: Optional[Dict[str, Tuple]] = None,
                 default: Optional[Tuple] = None):
        # responses: request-substring -> ("tool", name, args) | ("text", str)
        self.responses = responses or {}
        self.default = default or ("text", "")
        self.calls: List[str] = []
        self.usage = {"calls": 0, "prompt_tokens": 0,
                      "completion_tokens": 0, "cost": 0.0}

    def available(self) -> bool:
        return True

    def complete(self, system: str, user: str, tools: List[Dict]) -> Tuple:
        self.calls.append(user)
        self.usage["calls"] += 1            # no tokens, no cost: it is a mock
        for key, decision in self.responses.items():
            if key in user:
                return decision
        return self.default


if __name__ == "__main__":
    # self-check: the agent routes through the mock with zero network calls
    import os
    import sys
    HERE = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(HERE, "..", "src"))
    import agent as agent_mod
    import tools as tools_mod

    ctx = tools_mod.Context()
    m = MockLLM({"frobnicate the widget":
                 ("tool", "total_gate_count", {})})
    ag = agent_mod.Agent(ctx, llm=m, mode="llm_first")
    out = ag.handle("frobnicate the widget")
    assert m.calls, "mock LLM was not consulted"
    print("[PASS] agent consulted MockLLM (no real API); calls=%d" % len(m.calls))
    print("       response:", str(out)[:80])
