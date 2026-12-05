"""
config.py  -  Load the LLM configuration file (Section 6.2 / Figure 6).

The expected format is:

    provider: "openai"          # or "anthropic"
    openai:
      api_key: <KEY>
      model: "gpt-4o-mini"
    anthropic:
      api_key: <KEY>
      model: "claude-haiku-4-5"
    generation:
      temperature: 0.2
      max_output_tokens: 4096

We use PyYAML if it is installed, otherwise a tiny built-in parser that
handles exactly this two-level structure (the evaluation environment is
offline, so we cannot rely on pip — Q5.2/Q6.1b).
"""

from __future__ import annotations

from typing import Any, Dict


DEFAULTS = {
    "provider": "openai",
    "openai": {"api_key": "", "model": "gpt-4o-mini",
               "host": "https://api.openai.com"},
    "anthropic": {"api_key": "", "model": "claude-haiku-4-5",
                  "host": "https://api.anthropic.com"},
    "generation": {"temperature": 0.2, "max_output_tokens": 4096},
}


def load_config(path: str) -> Dict[str, Any]:
    text = ""
    if path:
        try:
            with open(path, "r") as fh:
                text = fh.read()
        except OSError:
            text = ""
    data = _parse(text)
    return _merge(DEFAULTS, data)


def _parse(text: str) -> Dict[str, Any]:
    try:
        import yaml  # type: ignore
        parsed = yaml.safe_load(text)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        pass
    return _mini_yaml(text)


def _mini_yaml(text: str) -> Dict[str, Any]:
    root: Dict[str, Any] = {}
    section: Dict[str, Any] = None  # type: ignore
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indented = line[0] in " \t"
        key, _, val = line.strip().partition(":")
        key = key.strip()
        val = _scalar(val.strip())
        if indented and section is not None:
            section[key] = val
        else:
            if val == "" or val is None:
                section = {}
                root[key] = section
            else:
                root[key] = val
                section = None
    return root


def _scalar(s: str) -> Any:
    if s == "":
        return ""
    s = s.strip().strip('"').strip("'")
    low = s.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        return s


def _merge(base: Dict, over: Dict) -> Dict:
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out
