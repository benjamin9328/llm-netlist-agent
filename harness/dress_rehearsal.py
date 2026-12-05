#!/usr/bin/env python3
"""
dress_rehearsal.py - interactive stdin/stdout protocol rehearsal.

This harness drives cada1043/src/main.py like the contest harness: send one
prompt line, wait until the matching "#END <id>" appears, then send the next
line.  It records per-request latency and flags protocol failures that a
batch stdin runner can miss.

Examples:
  python harness/dress_rehearsal.py --cases test01,test29 --providers router_only
  python harness/dress_rehearsal.py --providers router_only,openai,anthropic
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional


HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, ".."))
CASES_DIR = os.path.join(REPO, "testcases", "cases")
MAIN_PY = os.path.join(REPO, "cada1043", "src", "main.py")
RESULTS_DIR = os.path.join(REPO, "results", "dress_rehearsal")
BLOCK_RE = re.compile(r"#RESPONSE\s+(\d+)\s*\n(.*?)\n#END\s+(\d+)", re.DOTALL)
COMPLETED_CASE_EXIT_GRACE_S = 30.0
FAILED_CASE_EXIT_GRACE_S = 5.0
KILLED_PROCESS_EXIT_GRACE_S = 5.0

sys.path.insert(0, HERE)
import indep  # noqa: E402
sys.path.insert(0, os.path.join(REPO, "cada1043", "src"))
import router  # noqa: E402

PROVIDER_CONFIG = {
    "router_only": 'provider: "openai"\nagent:\n  mode: "router_only"\n',
    "openai": (
        'provider: "openai"\n'
        'agent:\n  mode: "router_first"\n'
        'openai:\n  model: "gpt-4o-mini"\n'
        'generation:\n  temperature: 0.2\n  max_output_tokens: 4096\n'
    ),
    "anthropic": (
        'provider: "anthropic"\n'
        'agent:\n  mode: "router_first"\n'
        'anthropic:\n  model: "claude-haiku-4-5"\n'
        'generation:\n  temperature: 0.2\n  max_output_tokens: 4096\n'
    ),
}

FAULT_LLM = r'''"""
Fault-injection LLM client used only by harness/dress_rehearsal.py scratch runs.
"""
from __future__ import annotations

import os
import random
import time


class LLMClient:
    def __init__(self, cfg):
        self.provider = (cfg.get("provider") or "openai").lower()
        self.mode = os.environ.get("CADA_FAULT_LLM_MODE", "garbage")
        self.rate = float(os.environ.get("CADA_FAULT_LLM_RATE", "1.0"))
        self.rng = random.Random(int(os.environ.get("CADA_FAULT_LLM_SEED", "1")))
        self.usage = {"calls": 0, "prompt_tokens": 0,
                      "completion_tokens": 0, "cost": 0.0}

    def available(self):
        return True

    def complete(self, system, user, tools):
        self.usage["calls"] += 1
        if self.rng.random() > self.rate:
            return None
        mode = self.mode
        if mode == "random":
            mode = self.rng.choice(["garbage", "timeout", "http500"])
        if mode == "timeout":
            raise TimeoutError("injected LLM timeout")
        if mode == "http500":
            raise OSError("injected HTTP 500")
        if mode == "sleep":
            time.sleep(float(os.environ.get("CADA_FAULT_LLM_SLEEP", "2.0")))
            raise TimeoutError("injected delayed timeout")
        return ("text", "{not valid tool json")
'''


@dataclass
class RequestResult:
    case: str
    provider: str
    request_id: int
    latency_s: float
    ok: bool
    prompt: str
    timeout_s: Optional[float]
    routing_path: str = ""
    expected_intent: str = ""
    routed_intent: str = ""
    routed_args: str = ""
    router_intent: str = ""
    router_args: str = ""
    llm_intent: str = ""
    llm_args: str = ""
    confirmation_intent: str = ""
    confirmation_args: str = ""
    confirmation_order: str = ""
    llm_error: str = ""
    llm_prompt_tokens: str = ""
    llm_completion_tokens: str = ""
    llm_cache_creation_tokens: str = ""
    llm_cache_read_tokens: str = ""
    llm_cost: str = ""
    warning: str = ""
    note: str = ""


@dataclass
class CaseResult:
    case: str
    provider: str
    ok: bool = False
    timed_out: bool = False
    exit_code: Optional[int] = None
    requests: List[RequestResult] = field(default_factory=list)
    opt_events: List[Dict[str, str]] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def n_ok(self) -> int:
        return sum(1 for r in self.requests if r.ok)

    @property
    def n_req(self) -> int:
        return len(self.requests)

    @property
    def max_latency(self) -> float:
        return max((r.latency_s for r in self.requests), default=0.0)

    @property
    def n_warn(self) -> int:
        return sum(1 for r in self.requests if r.warning) + len(self.warnings)


def _case_names(selected: str) -> List[str]:
    if selected:
        return [c.strip() for c in selected.split(",") if c.strip()]
    return sorted(d for d in os.listdir(CASES_DIR)
                  if d.startswith("test")
                  and os.path.isdir(os.path.join(CASES_DIR, d)))


def _load_dotenv() -> None:
    path = os.path.join(REPO, ".env")
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and val:
                os.environ.setdefault(key, val)


def _prompt_lines(case: str) -> List[str]:
    path = os.path.join(CASES_DIR, case, "prompt.txt")
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return [ln.strip().lstrip("\ufeff") for ln in fh if ln.strip()]


def _official_timeout(prompt: str) -> float:
    dec = router.route(prompt)
    if dec is None:
        return 300.0
    tool = dec[0]
    # Q&A A21.5: only Section 4.1 basic operations have a 60 s limit.
    # Analysis (including complete path enumeration), transformations, and
    # optimizations are all "other requests" and therefore have 300 s.
    return 60.0 if tool in {
        "begin_testcase", "load_design", "write_design",
    } else 300.0


def _expected_intent(prompt: str) -> str:
    dec = router.route(prompt)
    return dec[0] if dec else ""


def _timeout_margin(timeout_s: float) -> float:
    return 40.0 if timeout_s >= 300.0 else 10.0


def _provider_config(provider: str, fault_llm: str, llm_first: bool) -> str:
    if fault_llm == "none":
        cfg = PROVIDER_CONFIG[provider]
        return cfg.replace('mode: "router_first"', 'mode: "llm_first"') \
            if llm_first else cfg
    if provider == "router_only":
        provider = "openai"
    cfg = PROVIDER_CONFIG[provider]
    return cfg.replace('mode: "router_first"', 'mode: "llm_first"')


def _copy_fault_src(scratch: str) -> str:
    src = os.path.join(REPO, "cada1043", "src")
    dst = os.path.join(scratch, "fault_src")
    def ignore(_dir, names):
        return {n for n in names if n == "__pycache__" or n.endswith(".pyc")}
    shutil.copytree(src, dst, ignore=ignore)
    with open(os.path.join(dst, "llm_client.py"), "w", encoding="utf-8") as fh:
        fh.write(FAULT_LLM)
    return os.path.join(dst, "main.py")


class _MockApiHandler(BaseHTTPRequestHandler):
    mode = "garbage"

    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        if self.mode == "http500":
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"mock 500")
            return
        if self.mode == "timeout":
            time.sleep(60)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"{not valid json")


def _start_mock_api(mode: str):
    if mode == "none":
        return None, ""
    _MockApiHandler.mode = mode
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockApiHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:{}".format(srv.server_address[1])


def _stage(case: str, provider: str, fault_llm: str,
           llm_first: bool,
           scratch_root: Optional[str] = None) -> tuple[str, str]:
    if scratch_root:
        os.makedirs(scratch_root, exist_ok=True)
    scratch = tempfile.mkdtemp(
        prefix="dress_{}_{}_".format(provider, case),
        dir=scratch_root)
    dst = os.path.join(scratch, "testcase", case)
    os.makedirs(dst, exist_ok=True)
    shutil.copy(os.path.join(CASES_DIR, case, case + ".v"),
                os.path.join(dst, case + ".v"))
    cfg = _provider_config(provider, fault_llm, llm_first)
    with open(os.path.join(scratch, "cfg.yaml"), "w", encoding="utf-8") as fh:
        fh.write(cfg)
    main_py = _copy_fault_src(scratch) if fault_llm != "none" else MAIN_PY
    return scratch, main_py


def _reader(pipe, outq: "queue.Queue[Optional[str]]") -> None:
    try:
        for line in iter(pipe.readline, ""):
            outq.put(line)
    finally:
        outq.put(None)


def _wait_end(outq: "queue.Queue[Optional[str]]", rid: int,
              timeout: Optional[float]) -> tuple[bool, str, List[str]]:
    deadline = None if timeout is None else time.time() + timeout
    lines: List[str] = []
    saw_response = False
    while True:
        try:
            if deadline is None:
                line = outq.get()
            else:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False, "timeout waiting for #END {}".format(rid), lines
                line = outq.get(timeout=remaining)
        except queue.Empty:
            return False, "timeout waiting for #END {}".format(rid), lines
        if line is None:
            return False, "process stdout closed before #END {}".format(rid), lines
        text = line.rstrip("\n")
        lines.append(text)
        if text.strip() == "#RESPONSE {}".format(rid):
            saw_response = True
        if text.strip() == "#END {}".format(rid):
            if not saw_response:
                return False, "#END {} seen before matching #RESPONSE".format(rid), lines
            return True, "", lines


def _close_stdin_and_wait(proc: subprocess.Popen,
                          completed_all_requests: bool,
                          completed_timeout: float = COMPLETED_CASE_EXIT_GRACE_S,
                          failed_timeout: float = FAILED_CASE_EXIT_GRACE_S,
                          killed_timeout: float = KILLED_PROCESS_EXIT_GRACE_S
                          ) -> tuple[int, bool, float]:
    """Close testcase input and wait for a clean process exit.

    A large successful testcase may need several seconds after its final
    ``#END`` to finish response-log I/O and release the in-memory design.
    Completed cases get a longer grace period; failed cases retain a short
    recovery timeout so one stuck request does not delay the full run.
    """
    try:
        if proc.stdin is not None:
            proc.stdin.close()
    except Exception:
        pass

    grace = completed_timeout if completed_all_requests else failed_timeout
    try:
        return proc.wait(timeout=grace), False, grace
    except subprocess.TimeoutExpired:
        proc.kill()
        return proc.wait(timeout=killed_timeout), True, grace


def _expected_write_outputs(prompts: List[str], scratch: str) -> List[str]:
    out = []
    for prompt in prompts:
        low = prompt.lower()
        if not (("write" in low or "save" in low or "dump" in low)
                and ".v" in low):
            continue
        paths = re.findall(r"[\w./\\-]+\.v", prompt)
        if not paths:
            continue
        path = paths[-1].replace("\\", os.sep).replace("/", os.sep)
        out.append(path if os.path.isabs(path) else os.path.join(scratch, path))
    return out


def _check_protocol_artifacts(res: CaseResult, scratch: str,
                              prompts: List[str],
                              stdout_lines: List[str]) -> None:
    stdout_text = "\n".join(stdout_lines)
    blocks = BLOCK_RE.findall(stdout_text)
    ids = [int(h) for h, _, _ in blocks]
    tails = [int(t) for _, _, t in blocks]
    if len(blocks) != len(prompts):
        res.notes.append("stdout block count {}/{}".format(
            len(blocks), len(prompts)))
    if ids != list(range(1, len(blocks) + 1)):
        res.notes.append("stdout response ids not monotonic")
    if ids != tails:
        res.notes.append("stdout #RESPONSE/#END id mismatch")
    if blocks:
        first = blocks[0][1].lower()
        if "initialized testcase" not in first and "acknowledged" not in first:
            res.notes.append("response 1 does not look like testcase init")
    else:
        res.notes.append("missing response 1")

    log_path = os.path.join(scratch, res.case + ".log")
    if not os.path.exists(log_path):
        res.notes.append("missing log file {}".format(res.case + ".log"))
    else:
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
                log_text = fh.read()
            log_blocks = BLOCK_RE.findall(log_text)
            log_ids = [int(h) for h, _, _ in log_blocks]
            log_tails = [int(t) for _, _, t in log_blocks]
            if len(log_blocks) != len(prompts):
                res.notes.append("log block count {}/{}".format(
                    len(log_blocks), len(prompts)))
            if log_ids != ids or log_tails != tails:
                res.notes.append("log ids differ from stdout ids")
        except OSError as exc:
            res.notes.append("could not read log: {}".format(exc))

    orig_path = os.path.join(CASES_DIR, res.case, res.case + ".v")
    orig_nl = None
    try:
        orig_nl = indep.parse_file(orig_path)
    except Exception as exc:
        res.warnings.append("could not parse original for artifact CEC: {}".format(exc))

    for path in _expected_write_outputs(prompts, scratch):
        if not os.path.exists(path):
            res.notes.append("missing expected output {}".format(
                os.path.relpath(path, scratch)))
            continue
        try:
            out_nl = indep.parse_file(path)
        except Exception as exc:
            res.notes.append("output does not reload: {} ({})".format(
                os.path.relpath(path, scratch), exc))
            continue
        if orig_nl is not None:
            try:
                eq = indep.equiv(orig_nl, out_nl)
            except Exception as exc:
                res.warnings.append("artifact equivalence check errored: {}".format(exc))
                continue
            if eq.equivalent is False:
                res.notes.append("output not equivalent: {} ({})".format(
                    os.path.relpath(path, scratch), eq.detail))
            elif eq.equivalent is None:
                res.warnings.append("output equivalence review: {} ({})".format(
                    os.path.relpath(path, scratch), eq.detail))


def run_case(case: str, provider: str, request_timeout: Optional[float],
             keep_scratch: bool = False, fault_llm: str = "none",
             fault_rate: float = 1.0, llm_first: bool = False,
             entrypoint: Optional[str] = None,
             mock_api_fault: str = "none",
             no_request_timeout: bool = False,
             scratch_root: Optional[str] = None) -> CaseResult:
    res = CaseResult(case=case, provider=provider)
    scratch, main_py = _stage(
        case, provider, fault_llm, llm_first, scratch_root)
    prompts = _prompt_lines(case)
    outq: "queue.Queue[Optional[str]]" = queue.Queue()
    errq: "queue.Queue[Optional[str]]" = queue.Queue()
    stdout_lines: List[str] = []
    proc = None
    mock_srv = None
    routing_path = "router_only" if provider == "router_only" and fault_llm == "none" \
        else ("fallback_router_forced" if fault_llm != "none" else "provider_runtime")
    try:
        env = os.environ.copy()
        env["CADA_TRACE_ROUTING"] = "1"
        opt_events_path = os.path.join(scratch, "opt_events.csv")
        env["CADA_OPT_EVENTS_PATH"] = opt_events_path
        mock_srv, mock_base = _start_mock_api(mock_api_fault)
        if mock_base:
            env["CADA_API_BASE"] = mock_base
        if fault_llm != "none":
            env["CADA_FAULT_LLM_MODE"] = fault_llm
            env["CADA_FAULT_LLM_RATE"] = str(fault_rate)
            env.setdefault("CADA_ABC", os.path.join(REPO, "cada1043", "bin", "abc"))
        if entrypoint:
            env.setdefault("CADA_ABC", os.path.join(REPO, "cada1043", "bin", "abc"))
            cmd = [entrypoint, "-config", os.path.join(scratch, "cfg.yaml")]
        else:
            cmd = [sys.executable, main_py, "-config",
                   os.path.join(scratch, "cfg.yaml")]
        proc = subprocess.Popen(
            cmd, cwd=scratch,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        threading.Thread(target=_reader, args=(proc.stdout, outq), daemon=True).start()
        threading.Thread(target=_reader, args=(proc.stderr, errq), daemon=True).start()

        for rid, prompt in enumerate(prompts, 1):
            timeout_s = None if no_request_timeout else (
                request_timeout if request_timeout is not None
                else _official_timeout(prompt))
            t0 = time.time()
            try:
                proc.stdin.write(prompt + "\n")
                proc.stdin.flush()
            except OSError as exc:
                dt = time.time() - t0
                res.requests.append(RequestResult(
                    case, provider, rid, dt, False, prompt,
                    timeout_s, routing_path, _expected_intent(prompt), "",
                    "", "", "", "", "", "", "", "", "",
                    "stdin write failed: {}".format(exc)))
                break
            ok, note, lines = _wait_end(outq, rid, timeout_s)
            stdout_lines.extend(lines)
            dt = time.time() - t0
            warning = ""
            if timeout_s is not None \
                    and ok and dt > timeout_s - _timeout_margin(timeout_s):
                warning = "latency {:.3f}s within {:.0f}s margin of {:.0f}s timeout".format(
                    dt, _timeout_margin(timeout_s), timeout_s)
            elif timeout_s is not None and ok and dt > 0.75 * timeout_s:
                warning = "latency {:.3f}s exceeds 75% of {:.0f}s timeout".format(
                    dt, timeout_s)
            expected = _expected_intent(prompt)
            routed = expected if routing_path in ("router_only", "fallback_router_forced") else ""
            res.requests.append(RequestResult(case, provider, rid, dt, ok,
                                              prompt, timeout_s, routing_path,
                                              expected, routed, warning, note))
            if warning:
                res.warnings.append("request {}: {}".format(rid, warning))
            if not ok:
                res.timed_out = "timeout" in note
                break

        completed_all = (len(res.requests) == len(prompts)
                         and all(r.ok for r in res.requests))
        res.exit_code, killed, exit_grace = _close_stdin_and_wait(
            proc, completed_all)
        if killed:
            res.notes.append(
                "process killed after stdin close (did not exit within "
                "{:.0f}s)".format(exit_grace))

        stderr_lines: List[str] = []
        while True:
            try:
                item = errq.get_nowait()
            except queue.Empty:
                break
            if item is None:
                continue
            stderr_lines.append(item)
        stderr_text = "".join(stderr_lines)
        traces = []
        for line in stderr_text.splitlines():
            if not line.startswith("[route-trace] "):
                continue
            try:
                traces.append(json.loads(line[len("[route-trace] "):]))
            except Exception:
                pass
        for rr, tr in zip(res.requests, traces):
            rr.routing_path = str(tr.get("source") or rr.routing_path)
            rr.routed_intent = str(tr.get("tool") or rr.routed_intent)
            rr.routed_args = json.dumps(tr.get("args") or {},
                                        sort_keys=True)
            rdec = tr.get("router") or {}
            ldec = tr.get("llm") or {}
            cdec = tr.get("confirmation") or {}
            rr.router_intent = str(rdec.get("tool") or "")
            rr.router_args = json.dumps(rdec.get("args") or {},
                                        sort_keys=True)
            rr.llm_intent = str(ldec.get("tool") or "")
            rr.llm_args = json.dumps(ldec.get("args") or {},
                                     sort_keys=True)
            rr.confirmation_intent = str(cdec.get("tool") or "")
            rr.confirmation_args = json.dumps(cdec.get("args") or {},
                                              sort_keys=True)
            rr.confirmation_order = json.dumps(
                tr.get("confirmation_order") or {}, sort_keys=True)
            rr.llm_error = str(tr.get("llm_error") or "")
            usage = tr.get("llm_usage") or {}
            rr.llm_prompt_tokens = str(usage.get("prompt_tokens", ""))
            rr.llm_completion_tokens = str(usage.get("completion_tokens", ""))
            rr.llm_cache_creation_tokens = str(
                usage.get("cache_creation_input_tokens", ""))
            rr.llm_cache_read_tokens = str(
                usage.get("cache_read_input_tokens", ""))
            rr.llm_cost = str(usage.get("cost", ""))
        if len(traces) < len(res.requests):
            res.warnings.append("routing trace count {}/{}".format(
                len(traces), len(res.requests)))
        if "Traceback (most recent call last)" in stderr_text:
            res.notes.append("traceback on stderr")
        if res.exit_code not in (0, None):
            res.notes.append("exit code {}".format(res.exit_code))
        if len(res.requests) != len(prompts):
            res.notes.append("completed {}/{} requests".format(
                len(res.requests), len(prompts)))
        if os.path.exists(opt_events_path):
            try:
                with open(opt_events_path, newline="", encoding="utf-8") as fh:
                    res.opt_events = list(csv.DictReader(fh))
            except OSError as exc:
                res.warnings.append("could not read opt events: {}".format(exc))
        _check_protocol_artifacts(res, scratch, prompts, stdout_lines)
        res.ok = (len(res.requests) == len(prompts)
                  and all(r.ok for r in res.requests)
                  and res.exit_code == 0
                  and not res.notes)
        return res
    finally:
        if mock_srv is not None:
            mock_srv.shutdown()
            mock_srv.server_close()
        if proc is not None and proc.poll() is None:
            proc.kill()
        if not keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)
        else:
            res.notes.append("scratch kept at " + scratch)


def _write_results(cases: List[CaseResult], out_dir: str) -> None:
    os.makedirs(out_dir, exist_ok=True)
    case_csv = os.path.join(out_dir, "cases.csv")
    req_csv = os.path.join(out_dir, "requests.csv")
    disagree_csv = os.path.join(out_dir, "routing_disagreements.csv")
    opt_csv = os.path.join(out_dir, "opt_events.csv")
    md_path = os.path.join(out_dir, "summary.md")
    with open(case_csv, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["provider", "case", "ok", "requests_ok", "requests",
                    "warnings", "max_latency_s", "exit_code", "notes"])
        for r in cases:
            w.writerow([r.provider, r.case, r.ok, r.n_ok, r.n_req,
                        r.n_warn, "{:.3f}".format(r.max_latency),
                        r.exit_code, "; ".join(r.notes)])
    with open(req_csv, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["provider", "case", "request_id", "ok", "latency_s",
                    "timeout_s", "routing_path", "expected_intent",
                    "routed_intent", "routed_args", "router_intent",
                    "router_args", "llm_intent", "llm_args",
                    "confirmation_intent", "confirmation_args",
                    "confirmation_order", "llm_error", "warning", "note",
                    "llm_prompt_tokens", "llm_completion_tokens",
                    "llm_cache_creation_tokens", "llm_cache_read_tokens",
                    "llm_cost", "prompt"])
        for c in cases:
            for r in c.requests:
                w.writerow([r.provider, r.case, r.request_id, r.ok,
                            "{:.3f}".format(r.latency_s),
                            ("none" if r.timeout_s is None
                             else "{:.0f}".format(r.timeout_s)),
                            r.routing_path, r.expected_intent,
                            r.routed_intent, r.routed_args,
                            r.router_intent, r.router_args,
                            r.llm_intent, r.llm_args,
                            r.confirmation_intent, r.confirmation_args,
                            r.confirmation_order, r.llm_error, r.warning,
                            r.note, r.llm_prompt_tokens,
                            r.llm_completion_tokens,
                            r.llm_cache_creation_tokens,
                            r.llm_cache_read_tokens, r.llm_cost, r.prompt])
    with open(disagree_csv, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["provider", "case", "request_id", "routing_path",
                    "routed_intent", "routed_args", "router_intent",
                    "router_args", "llm_intent", "llm_args",
                    "confirmation_intent", "confirmation_args",
                    "confirmation_order", "llm_error", "llm_prompt_tokens",
                    "llm_completion_tokens", "llm_cache_creation_tokens",
                    "llm_cache_read_tokens", "llm_cost", "prompt"])
        for c in cases:
            for r in c.requests:
                if not r.router_intent or not r.llm_intent:
                    continue
                if r.router_intent == r.llm_intent and r.router_args == r.llm_args:
                    continue
                w.writerow([r.provider, r.case, r.request_id, r.routing_path,
                            r.routed_intent, r.routed_args,
                            r.router_intent, r.router_args,
                            r.llm_intent, r.llm_args,
                            r.confirmation_intent, r.confirmation_args,
                            r.confirmation_order, r.llm_error,
                            r.llm_prompt_tokens, r.llm_completion_tokens,
                            r.llm_cache_creation_tokens,
                            r.llm_cache_read_tokens, r.llm_cost, r.prompt])
    with open(opt_csv, "w", newline="", encoding="utf-8") as fh:
        fields = ["provider", "case", "stage", "backend", "map_mode",
                  "recipe", "flow", "timeout_s", "elapsed_s", "status",
                  "cost", "secondary", "note"]
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for c in cases:
            for ev in c.opt_events:
                row = dict(ev)
                row["provider"] = c.provider
                row["case"] = c.case
                w.writerow(row)
    lines = ["# Dress Rehearsal", "",
             "| provider | case | ok | requests | warnings | max latency | notes |",
             "|---|---:|---:|---:|---:|---:|---|"]
    for r in cases:
        note = "; ".join(r.notes)
        if r.warnings:
            note = (note + "; " if note else "") + "WARN: " + "; ".join(r.warnings[:3])
            if len(r.warnings) > 3:
                note += "; ... {} more".format(len(r.warnings) - 3)
        lines.append("| {} | {} | {} | {}/{} | {} | {:.3f}s | {} |".format(
            r.provider, r.case, "yes" if r.ok else "no", r.n_ok, r.n_req,
            r.n_warn, r.max_latency, note))
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main(argv: Optional[List[str]] = None) -> int:
    _load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="",
                    help="comma-separated cases; default runs all public cases")
    ap.add_argument("--providers", default="router_only",
                    help="comma-separated: router_only,openai,anthropic")
    ap.add_argument("--request-timeout", type=float, default=None,
                    help="override per-request timeout; default uses official 60s/300s policy")
    ap.add_argument("--no-request-timeout", action="store_true",
                    help="wait indefinitely for each #END while still recording latency")
    ap.add_argument("--keep-scratch", action="store_true")
    ap.add_argument("--scratch-root", default="",
                    help="directory for per-case scratch/log/netlist artifacts")
    ap.add_argument("--fault-llm", default="none",
                    choices=("none", "garbage", "timeout", "http500", "sleep", "random"),
                    help="inject LLM failures via a scratch llm_client wrapper")
    ap.add_argument("--fault-rate", type=float, default=1.0)
    ap.add_argument("--llm-first", action="store_true",
                    help="run provider modes with agent.mode=llm_first")
    ap.add_argument("--out-dir", default=RESULTS_DIR,
                    help="directory for summary.md, cases.csv, and requests.csv")
    ap.add_argument("--entrypoint", default="",
                    help="optional executable entrypoint instead of python src/main.py")
    ap.add_argument("--mock-api-fault", default="none",
                    choices=("none", "garbage", "http500", "timeout"),
                    help="local mock API fault through CADA_API_BASE")
    args = ap.parse_args(argv)
    if args.no_request_timeout and args.request_timeout is not None:
        ap.error("--no-request-timeout cannot be combined with --request-timeout")

    providers = [p.strip() for p in args.providers.split(",") if p.strip()]
    bad = [p for p in providers if p not in PROVIDER_CONFIG]
    if bad:
        raise SystemExit("unknown provider(s): " + ", ".join(bad))
    cases = _case_names(args.cases)
    scratch_root = os.path.abspath(args.scratch_root) \
        if args.scratch_root else None
    out_dir = os.path.abspath(args.out_dir)
    results: List[CaseResult] = []
    for provider in providers:
        for case in cases:
            print("[run] {} {}".format(provider, case), flush=True)
            r = run_case(case, provider, args.request_timeout, args.keep_scratch,
                         args.fault_llm, args.fault_rate, args.llm_first,
                         os.path.abspath(args.entrypoint) if args.entrypoint else None,
                         args.mock_api_fault, args.no_request_timeout,
                         scratch_root)
            results.append(r)
            print("      ok={} requests={}/{} warn={} max={:.3f}s {}".format(
                r.ok, r.n_ok, r.n_req, r.n_warn, r.max_latency,
                "; ".join(r.notes)), flush=True)
            # Checkpoint after every case.  In unlimited-wait mode a later
            # request may legitimately run for a very long time; completed
            # cases and their timing data must already be durable on disk.
            _write_results(results, out_dir)
    failed = [r for r in results if not r.ok]
    print("wrote {}".format(os.path.join(out_dir, "summary.md")))
    print("wrote {}".format(os.path.join(out_dir, "cases.csv")))
    print("wrote {}".format(os.path.join(out_dir, "requests.csv")))
    print("wrote {}".format(os.path.join(out_dir, "routing_disagreements.csv")))
    print("wrote {}".format(os.path.join(out_dir, "opt_events.csv")))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
