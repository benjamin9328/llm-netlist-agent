"""
llm_client.py  -  Unified OpenAI / Anthropic client with function-calling.

Uses only the Python standard library (urllib) so nothing has to be pip-
installed in the offline evaluation environment (Q5.2 / Q6.1b).  The two
supported endpoints are the ones the contest will use (Q4 / Q37):
    OpenAI    : https://api.openai.com/v1/chat/completions  (gpt-4o-mini)
    Anthropic : https://api.anthropic.com/v1/messages       (claude-haiku-4-5)

`complete(system, user, tools)` returns one of:
    ("tool", name, args_dict)   - the model chose a function call
    ("text", content)           - the model returned plain text
    None                        - call failed / no key / offline

The agent treats this as advisory: the deterministic router is authoritative
whenever it matches, so an LLM outage never breaks correctness.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

# Approximate API pricing (USD per 1M tokens) for cost estimation in dev logs.
# Only the two evaluation models matter; update if the rate card changes.
# Tuple: input, output, 5-minute cache write, cache read.
_PRICING = {
    "gpt-4o-mini":      (0.15, 0.60, 0.15, 0.15),
    "claude-haiku-4-5": (1.00, 5.00, 1.25, 0.10),
}


def _price(model: str) -> Tuple[float, float, float, float]:
    for key, rate in _PRICING.items():
        if key in (model or ""):
            return rate
    return (0.0, 0.0, 0.0, 0.0)


class LLMClient:
    def __init__(self, cfg: Dict[str, Any]):
        self.provider = (cfg.get("provider") or "openai").lower()
        self.gen = cfg.get("generation", {})
        self.oa = cfg.get("openai", {})
        self.an = cfg.get("anthropic", {})
        # Every response shares one LLM budget: the first HTTP request receives
        # at most 18 s and at most one repair/retry receives the remaining
        # portion of the 30 s total.  Agent.handle() resets this at request
        # receipt so routing time before the call also consumes the total.
        self.timeout = 18.0
        self._response_started = time.monotonic()
        self._llm_deadline = self._response_started + 30.0
        self._llm_http_calls = 0
        self._clock = time.monotonic
        self._sleep = time.sleep
        self.last_error = ""
        # cumulative token / cost accounting (per process); also logged
        # per-call to stderr when CADA_LLM_LOG is set (kept off stdout so the
        # #RESPONSE protocol is never corrupted, and off entirely in eval).
        self.usage = {"calls": 0, "prompt_tokens": 0,
                      "completion_tokens": 0,
                      "cache_creation_input_tokens": 0,
                      "cache_read_input_tokens": 0,
                      "cost": 0.0}
        self.last_usage: Dict[str, Any] = {}

    def _record(self, model: str, in_tok: int, out_tok: int,
                cache_create: int = 0, cache_read: int = 0) -> None:
        self.usage["calls"] += 1
        self.usage["prompt_tokens"] += in_tok
        self.usage["completion_tokens"] += out_tok
        self.usage["cache_creation_input_tokens"] += cache_create
        self.usage["cache_read_input_tokens"] += cache_read
        pin, pout, pcw, pcr = _price(model)
        cost = (in_tok / 1e6 * pin + out_tok / 1e6 * pout +
                cache_create / 1e6 * pcw + cache_read / 1e6 * pcr)
        self.usage["cost"] += cost
        self.last_usage = {
            "model": model,
            "prompt_tokens": in_tok,
            "completion_tokens": out_tok,
            "cache_creation_input_tokens": cache_create,
            "cache_read_input_tokens": cache_read,
            "cost": cost,
        }
        if os.environ.get("CADA_LLM_LOG"):
            sys.stderr.write(
                "[llm-usage] %s prompt=%d cache_write=%d cache_read=%d "
                "completion=%d est=$%.5f (cum: %d calls, $%.4f)\n" %
                (model, in_tok, cache_create, cache_read, out_tok, cost,
                 self.usage["calls"], self.usage["cost"]))

    # Resolve the API key: ENVIRONMENT VARIABLE first (so a real key never has
    # to be written into the tracked config.yaml), then the config value.
    # Placeholder strings ("<YOUR_..._KEY>") and blanks count as "no key".
    #   openai    : CADA_OPENAI_KEY    or OPENAI_API_KEY
    #   anthropic : CADA_ANTHROPIC_KEY / CADA_CLAUDE_KEY / ANTHROPIC_API_KEY
    def _key(self, provider: str) -> str:
        if provider == "anthropic":
            envs, cfg = ("CADA_ANTHROPIC_KEY", "CADA_CLAUDE_KEY",
                         "ANTHROPIC_API_KEY"), self.an
        else:
            envs, cfg = ("CADA_OPENAI_KEY", "OPENAI_API_KEY"), self.oa
        key = ""
        for name in envs:
            if os.environ.get(name):
                key = os.environ[name]
                break
        if not key:
            key = cfg.get("api_key", "") or ""
        return "" if key.startswith("<") else key

    def available(self) -> bool:
        return bool(self._key(self.provider))

    def begin_response(self, started_at: Optional[float] = None) -> None:
        """Reset the shared 30-second/two-HTTP-call routing budget."""
        now = self._clock() if started_at is None else float(started_at)
        self._response_started = now
        self._llm_deadline = now + 30.0
        self._llm_http_calls = 0
        self.last_error = ""

    def _remaining_llm_time(self) -> float:
        return max(0.0, self._llm_deadline - self._clock())

    def _prepare_http_attempt(self) -> bool:
        if self._llm_http_calls >= 2:
            self.last_error = "LLM response budget exhausted (maximum 2 HTTP calls)"
            return False
        remaining = self._remaining_llm_time()
        if remaining <= 0:
            self.last_error = "LLM response budget exhausted (30 seconds)"
            return False
        cap = 18.0 if self._llm_http_calls == 0 else 12.0
        self.timeout = max(0.001, min(cap, remaining))
        self._llm_http_calls += 1
        return True

    def _budgeted_backoff(self, requested: float) -> bool:
        remaining = self._remaining_llm_time()
        if self._llm_http_calls >= 2 or remaining <= 0:
            return False
        delay = min(float(requested), remaining)
        if delay > 0:
            self._sleep(delay)
        return self._remaining_llm_time() > 0

    # ------------------------------------------------------------------ #
    def complete(self, system: str, user: str,
                 tools: List[Dict]) -> Optional[Tuple]:
        self.last_error = ""
        while self._prepare_http_attempt():
            try:
                if self.provider == "anthropic":
                    return self._anthropic(system, user, tools)
                return self._openai(system, user, tools)
            except (urllib.error.URLError, urllib.error.HTTPError,
                    TimeoutError, OSError, ValueError, KeyError, TypeError,
                    IndexError, AttributeError) as exc:
                self.last_error = self._describe_error(exc)
                if not self._budgeted_backoff(1.5):
                    return None
        return None

    def _describe_error(self, exc: Exception) -> str:
        if isinstance(exc, urllib.error.HTTPError):
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:
                body = ""
            body = body.replace("\n", " ")[:500]
            return "HTTPError {} {} {}".format(exc.code, exc.reason, body)
        return "{}: {}".format(type(exc).__name__, str(exc))

    # ------------------------------------------------------------------ #
    def _post(self, url: str, headers: Dict[str, str], body: Dict) -> Dict:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    # ------------------------------------------------------------------ #
    def _openai(self, system: str, user: str, tools: List[Dict]) -> Optional[Tuple]:
        host = (os.environ.get("CADA_OPENAI_BASE") or
                os.environ.get("CADA_API_BASE") or
                self.oa.get("host", "https://api.openai.com")).rstrip("/")
        url = host + "/v1/chat/completions"
        oai_tools = [{"type": "function", "function": t} for t in tools]
        body = {
            "model": self.oa.get("model", "gpt-4o-mini"),
            "temperature": self.gen.get("temperature", 0.2),
            "max_tokens": self.gen.get("max_output_tokens", 1024),
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        }
        if oai_tools:                       # empty tools+tool_choice is rejected;
            body["tools"] = oai_tools       # omit for plain completions (plan
            body["tool_choice"] = "required"  # authoring asks with tools=[]).
        headers = {"Content-Type": "application/json",
                   "Authorization": "Bearer " + self._key("openai")}
        resp = self._post(url, headers, body)
        u = resp.get("usage") or {}
        self._record(body["model"], u.get("prompt_tokens", 0),
                     u.get("completion_tokens", 0))
        choice = resp["choices"][0]["message"]
        calls = choice.get("tool_calls")
        if calls:
            fn = calls[0]["function"]
            args = json.loads(fn.get("arguments") or "{}")
            if not isinstance(args, dict):
                raise ValueError("OpenAI tool arguments must be a JSON object")
            return ("tool", fn["name"], args)
        return ("text", choice.get("content") or "")

    # ------------------------------------------------------------------ #
    def _anthropic(self, system: str, user: str, tools: List[Dict]) -> Optional[Tuple]:
        host = (os.environ.get("CADA_ANTHROPIC_BASE") or
                os.environ.get("CADA_API_BASE") or
                self.an.get("host", "https://api.anthropic.com")).rstrip("/")
        url = host + "/v1/messages"
        an_tools = [{"name": t["name"], "description": t["description"],
                     "input_schema": t["parameters"]} for t in tools]
        if an_tools:
            an_tools[-1] = dict(an_tools[-1])
            an_tools[-1]["cache_control"] = {"type": "ephemeral"}
        body = {
            "model": self.an.get("model", "claude-haiku-4-5"),
            "max_tokens": self.gen.get("max_output_tokens", 1024),
            "temperature": self.gen.get("temperature", 0.2),
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        if an_tools:                        # omit empty tools for plain completions
            body["tools"] = an_tools
            body["tool_choice"] = {"type": "any"}
        headers = {"Content-Type": "application/json",
                   "x-api-key": self._key("anthropic"),
                   "anthropic-version": "2023-06-01"}
        resp = self._post(url, headers, body)
        u = resp.get("usage") or {}
        self._record(body["model"], u.get("input_tokens", 0),
                     u.get("output_tokens", 0),
                     u.get("cache_creation_input_tokens", 0),
                     u.get("cache_read_input_tokens", 0))
        for block in resp.get("content", []):
            if block.get("type") == "tool_use":
                args = block.get("input") or {}
                if not isinstance(args, dict):
                    raise ValueError(
                        "Anthropic tool arguments must be a JSON object")
                return ("tool", block["name"], args)
        texts = [b.get("text", "") for b in resp.get("content", [])
                 if b.get("type") == "text"]
        return ("text", "\n".join(texts))
