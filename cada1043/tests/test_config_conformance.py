#!/usr/bin/env python3
"""Contest config-file conformance smoke tests."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src"
sys.path.insert(0, str(SRC))

import config  # noqa: E402
from llm_client import LLMClient  # noqa: E402


OFFICIAL_STYLE = """
provider: "anthropic"
openai:
  api_key: "openai-from-config"
  model: "gpt-4o-mini"
anthropic:
  api_key: "anthropic-from-config"
  model: "claude-haiku-4-5"
generation:
  temperature: 0.2
  max_output_tokens: 4096
"""


def _without_api_env():
    keys = [
        "CADA_OPENAI_KEY", "OPENAI_API_KEY",
        "CADA_ANTHROPIC_KEY", "CADA_CLAUDE_KEY", "ANTHROPIC_API_KEY",
    ]
    old = {k: os.environ.get(k) for k in keys}
    for k in keys:
        os.environ.pop(k, None)
    return old


def _restore_env(old):
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def main():
    failures = []

    cfg = config._merge(config.DEFAULTS, config._mini_yaml(OFFICIAL_STYLE))
    if cfg["provider"] != "anthropic":
        failures.append(("mini-provider", cfg["provider"]))
    if cfg["anthropic"]["api_key"] != "anthropic-from-config":
        failures.append(("mini-anthropic-key", cfg["anthropic"]))
    if cfg["openai"]["model"] != "gpt-4o-mini":
        failures.append(("mini-openai-model", cfg["openai"]))
    if cfg["generation"]["max_output_tokens"] != 4096:
        failures.append(("mini-generation", cfg["generation"]))

    old = _without_api_env()
    try:
        client = LLMClient(cfg)
        if client.provider != "anthropic":
            failures.append(("client-provider", client.provider))
        if client._key("anthropic") != "anthropic-from-config":
            failures.append(("client-anthropic-key", client._key("anthropic")))
        if client.gen.get("temperature") != 0.2:
            failures.append(("client-temperature", client.gen))
    finally:
        _restore_env(old)

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        cfg_path = tdp / "official_config.yaml"
        cfg_path.write_text(OFFICIAL_STYLE, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(SRC / "main.py"), "-config", str(cfg_path)],
            input=("This is the beginning of testcase smoke_case\n"
                   "Load the design from definitely_missing.v\n"
                   "This is the beginning of testcase second_case\n"),
            text=True,
            cwd=str(tdp),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
        )
        if proc.returncode != 0:
            failures.append(("main-returncode", proc.returncode, proc.stderr))
        if proc.stdout.count("#RESPONSE 1") != 2 \
                or proc.stdout.count("#END 1") != 2 \
                or proc.stdout.count("#RESPONSE 2") != 1 \
                or proc.stdout.count("#END 2") != 1:
            failures.append(("main-protocol", proc.stdout, proc.stderr))
        if not (tdp / "smoke_case.log").exists():
            failures.append(("main-log", sorted(p.name for p in tdp.iterdir())))
        else:
            first_text = (tdp / "smoke_case.log").read_text(encoding="utf-8")
            if first_text.count("#RESPONSE") != 2 \
                    or "definitely_missing.v" not in first_text:
                failures.append(("main-error-continuation-log", first_text))
        second_log = tdp / "second_case.log"
        if not second_log.exists():
            failures.append(("second-main-log",
                             sorted(p.name for p in tdp.iterdir())))
        else:
            second_text = second_log.read_text(encoding="utf-8")
            if "smoke_case" in second_text or second_text.count("#RESPONSE") != 1:
                failures.append(("main-log-isolation", second_text))

    if failures:
        print("FAILURES ({}):".format(len(failures)))
        for item in failures:
            print("  ", item)
        sys.exit(1)
    print("official-style config parsing and -config protocol smoke OK.")


if __name__ == "__main__":
    main()
