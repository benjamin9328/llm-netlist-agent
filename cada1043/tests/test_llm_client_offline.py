#!/usr/bin/env python3
"""Offline payload/response checks for both supported LLM providers."""

import contextlib
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import llm_client as lc  # noqa: E402


SCHEMA = {
    "name": "count_gates",
    "description": "Count gates.",
    "parameters": {"type": "object", "properties": {}},
}


class FakePostClient(lc.LLMClient):
    def __init__(self, cfg, responses):
        super().__init__(cfg)
        self.responses = list(responses)
        self.posts = []
        self.timeouts = []

    def _post(self, url, headers, body):
        self.posts.append((url, headers, body))
        self.timeouts.append(self.timeout)
        return self.responses.pop(0)


def main():
    failures = []
    cfg = {
        "provider": "openai",
        "openai": {"api_key": "oa-key", "model": "gpt-4o-mini"},
        "anthropic": {"api_key": "an-key", "model": "claude-haiku-4-5"},
        "generation": {"temperature": 0.2, "max_output_tokens": 4096},
    }

    oa = FakePostClient(cfg, [{
        "usage": {"prompt_tokens": 12, "completion_tokens": 3},
        "choices": [{"message": {"tool_calls": [{"function": {
            "name": "count_gates", "arguments": "{}"}}]}}],
    }])
    result = oa.complete("system", "user", [SCHEMA])
    url, headers, body = oa.posts[0]
    if result != ("tool", "count_gates", {}):
        failures.append(("openai-tool-result", result))
    if not url.endswith("/v1/chat/completions") \
            or headers.get("Authorization") != "Bearer oa-key":
        failures.append(("openai-endpoint-auth", url, headers))
    if body.get("tool_choice") != "required" or not body.get("tools"):
        failures.append(("openai-required-tool", body))
    if body.get("max_tokens") != 4096 or body.get("temperature") != 0.2:
        failures.append(("openai-generation", body))

    old_openai_key = os.environ.get("CADA_OPENAI_KEY")
    os.environ["CADA_OPENAI_KEY"] = "oa-env-key"
    try:
        if oa._key("openai") != "oa-env-key":
            failures.append(("openai-env-key-precedence", oa._key("openai")))
    finally:
        if old_openai_key is None:
            os.environ.pop("CADA_OPENAI_KEY", None)
        else:
            os.environ["CADA_OPENAI_KEY"] = old_openai_key

    an_cfg = dict(cfg)
    an_cfg["provider"] = "anthropic"
    an = FakePostClient(an_cfg, [{
        "usage": {"input_tokens": 20, "output_tokens": 4,
                  "cache_creation_input_tokens": 7,
                  "cache_read_input_tokens": 5},
        "content": [{"type": "tool_use", "name": "count_gates",
                     "input": {}}],
    }])
    result = an.complete("system", "user", [SCHEMA])
    url, headers, body = an.posts[0]
    if result != ("tool", "count_gates", {}):
        failures.append(("anthropic-tool-result", result))
    if not url.endswith("/v1/messages") or headers.get("x-api-key") != "an-key":
        failures.append(("anthropic-endpoint-auth", url, headers))
    if body.get("tool_choice") != {"type": "any"}:
        failures.append(("anthropic-required-tool", body))
    if body["tools"][-1].get("cache_control") != {"type": "ephemeral"}:
        failures.append(("anthropic-cache-breakpoint", body["tools"][-1]))
    if an.usage.get("cache_read_input_tokens") != 5:
        failures.append(("anthropic-cache-usage", an.usage))

    plain = FakePostClient(cfg, [{
        "usage": {}, "choices": [{"message": {"content": "plain"}}],
    }])
    result = plain.complete("system", "user", [])
    plain_body = plain.posts[0][2]
    if result != ("text", "plain") or "tools" in plain_body \
            or "tool_choice" in plain_body:
        failures.append(("plain-completion-omits-tools", result, plain_body))

    malformed = FakePostClient(cfg, [{
        "usage": {}, "choices": [{"message": {"tool_calls": [{"function": {
            "name": "count_gates", "arguments": "[]"}}]}}],
    }] * 2)
    malformed._sleep = lambda seconds: None
    malformed_result = malformed.complete("system", "user", [SCHEMA])
    if malformed_result is not None or len(malformed.posts) != 2 \
            or "JSON object" not in malformed.last_error:
        failures.append(("malformed-tool-args", malformed_result,
                         len(malformed.posts), malformed.last_error))

    shared = FakePostClient(cfg, [{
        "usage": {}, "choices": [{"message": {"content": "first"}}],
    }, {
        "usage": {}, "choices": [{"message": {"content": "repair"}}],
    }])
    shared.begin_response()
    first = shared.complete("system", "user", [])
    second = shared.complete("system", "repair", [])
    third = shared.complete("system", "forbidden third", [])
    if first != ("text", "first") or second != ("text", "repair") \
            or third is not None or len(shared.posts) != 2:
        failures.append(("shared-response-call-cap", first, second, third,
                         len(shared.posts)))
    if shared.timeouts != [18.0, 12.0]:
        failures.append(("shared-response-timeouts", shared.timeouts))

    old_log = os.environ.get("CADA_LLM_LOG")
    os.environ["CADA_LLM_LOG"] = "1"
    stdout, stderr = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            oa._record("gpt-4o-mini", 1, 1)
    finally:
        if old_log is None:
            os.environ.pop("CADA_LLM_LOG", None)
        else:
            os.environ["CADA_LLM_LOG"] = old_log
    if stdout.getvalue() or "[llm-usage]" not in stderr.getvalue():
        failures.append(("usage-log-stderr-only", stdout.getvalue(),
                         stderr.getvalue()))

    if failures:
        print("FAILURES ({}):".format(len(failures)))
        for failure in failures:
            print("  ", failure)
        return 1
    print("OpenAI/Anthropic payloads, parsing, caching, retry, and log "
          "isolation OK.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
