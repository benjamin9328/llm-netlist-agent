#!/usr/bin/env python3
"""
main.py  -  Entry point for the contest executable (cada1043_<stage>).

Invoked by the evaluation environment as:
    ./cada1043_alpha -config <config_file_path>

Protocol (Problem-A Section 3.3):
  * Natural-language requests arrive on stdin, one per line.
  * For each request we print to stdout:
        #RESPONSE <id>
        <answer text>
        #END <id>
    where <id> increments from 1 per testcase.  stdout is flushed after each
    #END so the harness sends the next line.
  * Every response is ALSO appended to <case_name>.log (the beginning-of-
    testcase line is response 1).

Robustness: any exception while handling a request is caught and reported in
its own #RESPONSE/#END block, so the loop never dies mid-testcase.
"""

from __future__ import annotations

import argparse
import os
import sys

import config as config_mod
from tools import Context
from agent import Agent

try:
    from llm_client import LLMClient
except Exception:                      # pragma: no cover
    LLMClient = None


def build_agent(cfg) -> Agent:
    work_dir = os.getcwd()
    # search roots help locate the design file regardless of how the path is
    # phrased in the prompt (Q5.3 — everything relative to the working dir)
    roots = [work_dir, os.path.join(work_dir, "testcase"),
             os.path.join(work_dir, "testcases"), "."]
    ctx = Context(work_dir=work_dir, search_roots=roots)

    llm = None
    mode = (cfg.get("agent", {}) or {}).get("mode", "router_first")
    if LLMClient is not None:
        try:
            llm = LLMClient(cfg)
        except Exception:
            llm = None
    return Agent(ctx, llm=llm, mode=mode)


class ResponseLog:
    """Mirrors all responses into <case_name>.log."""

    def __init__(self, ctx: Context):
        self.ctx = ctx
        self.blocks = []     # list of formatted #RESPONSE..#END strings
        self.path = None

    def add(self, block: str):
        self.blocks.append(block)
        # (re)resolve the log path from the (possibly just-set) case name
        name = self.ctx.case_name or "case"
        self.path = self.ctx.resolve_output(name + ".log")
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)),
                        exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(self.blocks) + "\n")
        except OSError:
            pass

    def reset(self):
        self.blocks = []
        self.path = None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="cada1043 netlist agent")
    ap.add_argument("-config", "--config", dest="config", default="",
                    help="path to the LLM configuration file")
    args, _ = ap.parse_known_args(argv)

    # force UTF-8 on stdio so answers are never mangled by a legacy codepage
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            if stream is sys.stdout:
                stream.reconfigure(encoding="utf-8", errors="replace",
                                   line_buffering=True)
            else:
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    cfg = config_mod.load_config(args.config)
    agent = build_agent(cfg)
    log = ResponseLog(agent.ctx)

    rid = 0
    for raw in sys.stdin:
        line = raw.strip().lstrip("﻿")
        if not line:
            continue
        # The request is handled before `rid` is committed below.  Publish the
        # pending id so any large-list artifact can be named case_responseN.txt
        # and matched directly to the eventual log block.
        agent.ctx.current_response_id = rid + 1
        generation = agent.ctx.testcase_generation
        try:
            answer = agent.handle(line)
        except Exception as exc:                     # absolute safety net
            answer = "Internal error: {}".format(exc)
        if agent.ctx.testcase_generation != generation:
            rid = 0
            log.reset()
        rid += 1
        agent.ctx.current_response_id = rid
        block = "#RESPONSE {0}\n{1}\n#END {0}".format(rid, answer)
        # Persist the mirrored response before publishing #END.  The contest
        # harness sends the next request as soon as it observes #END, so this
        # ordering keeps the completed log write within the current response.
        log.add(block)
        sys.stdout.write(block + "\n")
        sys.stdout.flush()

    return 0


if __name__ == "__main__":
    sys.exit(main())
