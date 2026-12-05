"""
agent.py  -  The orchestrator that turns one natural-language request into a
concrete EDA operation and a natural-language answer.

Design philosophy (chosen to maximise contest score under non-deterministic
small models, Q14.2):
  * The deterministic ROUTER is the primary interpreter.  When it matches a
    request (it covers every released phrasing and the spec examples), its
    decision is authoritative.
  * The LLM is the FALLBACK for wording the router does not recognise
    (e.g. novel hidden prompts, Q6.2).  It is asked to pick one of our tools
    via function-calling; we then run that tool in our deterministic engine.
  * ALL computation happens in the engine, never in the LLM, so every answer
    is exact and reproducible regardless of LLM wording or availability.

Modes (config 'agent.mode'):
  router_first (default) - router, then LLM fallback
  llm_first              - LLM first, router validates / fills gaps
  router_only            - never call the LLM (fully offline determinism)
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import sys
import time
from typing import Optional

import entity_guard
import router
import tools
from tools import Context, ToolError
from response_budget import (
    BASIC_TOOLS,
    AdvancedDeadlineExceeded,
    AdvancedHardWatchdog,
    AdvancedResponseBudget,
    BasicDeadlineExceeded,
    BasicHardWatchdog,
    BasicResponseBudget,
)

SYSTEM_PROMPT = (
    "You are the front-end of a gate-level netlist EDA engine. The user sends "
    "one natural-language request about a Verilog netlist (analysis, "
    "transformation or optimization). Choose exactly ONE of the provided "
    "tools and fill its arguments with the signal/gate/file names mentioned. "
    "Do not compute the answer yourself; the engine does that. If several "
    "tools could apply, pick the most specific. Always call a tool. A phrase "
    "like 'for this testcase, do X' is still a normal request to do X; use "
    "begin_testcase only for messages that announce a new testcase name/log. "
    "Apply these tool-selection distinctions: (1) an objective asking to "
    "minimize or reduce depth or gate count uses optimize; area or size "
    "objectives use optimize with the gate-count metric. A "
    "specific requested rewrite uses that transformation tool. (2) report, "
    "list, count, inspect, or verify requests are read-only, while simplify, "
    "remove, insert, rewrite, or rename requests mutate the design. (3) a "
    "follow-up asking how many items a previous operation added, removed, "
    "found, reported, or changed uses last_count or gates_added_of_type; do "
    "not repeat the previous transformation."
)

# required arguments per tool, derived from the schemas -- used to validate the
# LLM's choice before dispatching (and to retry naming the missing argument).
_REQUIRED = {t["name"]: list(t["parameters"].get("required", []))
             for t in tools.TOOL_SCHEMAS}


class Agent:
    def __init__(self, ctx: Context, llm=None, mode: str = "router_first"):
        self.ctx = ctx
        self.llm = llm
        self.mode = mode

    def handle(self, request: str) -> str:
        request = request.strip()
        if not request:
            return "Empty request ignored."

        request_started = time.monotonic()
        if self.llm and hasattr(self.llm, "begin_response"):
            self.llm.begin_response(request_started)
        decision, source, trace_extra, usage_before = self.plan(request)

        if decision is None:
            self._attach_usage(trace_extra, usage_before)
            self._trace(request, source, "", {}, trace_extra)
            return self._plan_fallback(request)

        tool, args = decision
        try:
            args = self._validate_or_repair_entities(request, tool, args)
        except ToolError as exc:
            return "Unable to complete the request: {}.".format(exc)
        self._attach_usage(trace_extra, usage_before)
        self._trace(request, source, tool, args, trace_extra)
        try:
            return self._dispatch_tool(
                tool, args, request_started)
        except AdvancedDeadlineExceeded:
            return ("The advanced operation reached its 300-second response "
                    "limit. The last safe design state was retained; no "
                    "unverified partial result was committed.")
        except BasicDeadlineExceeded:
            return ("Unable to complete the basic operation safely within its "
                    "60-second response limit; no partial design or output "
                    "was committed.")
        except ToolError as exc:
            # one INFORMED LLM retry: tell the model what went wrong so it picks
            # a different tool/argument instead of repeating the same failure.
            if self.mode != "router_only" and self.llm and self.llm.available():
                hint = ("A previous attempt called '%s' and it failed: %s. "
                        "Choose a different tool or correct the arguments."
                        % (tool, exc))
                alt = self._ask_llm(request, hint)
                if alt and alt != decision:
                    try:
                        self._trace(request, "llm_retry_ok", alt[0], alt[1])
                        return self._dispatch_tool(
                            alt[0], alt[1], request_started)
                    except AdvancedDeadlineExceeded:
                        return (
                            "The advanced operation reached its 300-second "
                            "response limit. The last safe design state was "
                            "retained; no unverified partial result was "
                            "committed.")
                    except BasicDeadlineExceeded:
                        return ("Unable to complete the basic operation safely "
                                "within its 60-second response limit; no "
                                "partial design or output was committed.")
                    except ToolError:
                        pass
            return "Unable to complete the request: {}.".format(exc)
        except Exception as exc:                     # never crash the loop
            return "Internal error while processing the request: {}.".format(exc)

    def _dispatch_tool(self, tool: str, args: dict,
                       request_started: float) -> str:
        # Q&A A89 and A93: the 60-second basic limit covers ANALYSIS requests
        # as well -- "including full result/file/log finalization, and an
        # incomplete result at timeout is scored as incorrect".  Only the
        # transformation and optimization tools get the 300-second budget, so
        # the mutating set is the right discriminator rather than the three
        # protocol/IO tools in BASIC_TOOLS.
        #
        # Erring the other way is worse than losing one answer: a request that
        # believes it has 300 seconds can be cut off by the harness part-way
        # through writing its log, which costs the rest of the case, whereas a
        # request that stops itself at 52 seconds still prints a response and
        # its #END and the case carries on.  Measured over all 91 official
        # cases, the slowest non-mutating request is 29.4s, so this changes
        # nothing on the released set.
        if tool in tools._MUTATING_TOOLS:
            budget = AdvancedResponseBudget(request_started)
            state = self._session_state()
            previous_budget = getattr(self.ctx, "response_budget", None)
            self.ctx.response_budget = budget
            try:
                with AdvancedHardWatchdog(budget):
                    return tools.dispatch(tool, args, self.ctx)
            except AdvancedDeadlineExceeded:
                self._restore_session_state(state)
                if budget.verified_checkpoint is not None:
                    self.ctx.design = budget.verified_checkpoint
                    self.ctx.last_pre = state["design"]
                    for key, value in \
                            budget.verified_checkpoint_state.items():
                        setattr(self.ctx, key, value)
                raise
            finally:
                self.ctx.response_budget = previous_budget
        budget = BasicResponseBudget(request_started)
        state = self._session_state()
        previous_budget = getattr(self.ctx, "response_budget", None)
        self.ctx.response_budget = budget
        try:
            with BasicHardWatchdog(budget):
                return tools.dispatch(tool, args, self.ctx)
        except BasicDeadlineExceeded:
            self._restore_session_state(state)
            raise
        finally:
            self.ctx.response_budget = previous_budget

    def _session_state(self) -> dict:
        return {
            "design": self.ctx.design,
            "original": self.ctx.original,
            "case_name": self.ctx.case_name,
            "testcase_generation": self.ctx.testcase_generation,
            "last_value": self.ctx.last_value,
            "last_report": self.ctx.last_report,
            "notes": self.ctx.notes,
            "snapshots": self.ctx.snapshots,
            "last_pre": self.ctx.last_pre,
        }

    def _restore_session_state(self, state: dict) -> None:
        for key, value in state.items():
            setattr(self.ctx, key, value)

    def _validate_or_repair_entities(self, request: str, tool: str, args: dict) -> dict:
        try:
            return entity_guard.validate_or_repair(request, tool, args, self.ctx)
        except entity_guard.RepairNeeded as needed:
            repaired = self._ask_entity_repair(request, needed)
            if repaired is not None:
                return repaired
            first = needed.invalid[0]
            if first["kind"] == "gate":
                raise ToolError("no such gate '{}'".format(first["value"]))
            raise ToolError(
                "no such net '{}' in the current design".format(first["value"]))

    def plan(self, request: str):
        request = request.strip()
        usage_before = self._usage_snapshot()
        decision = None
        source = "none"
        trace_extra = {}
        if self.mode == "llm_first" and self.llm and self.llm.available():
            llm_decision = self._ask_llm(request)
            router_decision, router_confidence = router.route_with_confidence(request)
            if router_decision is None:
                decision = llm_decision
                source = "llm_ok" if decision else "unrecognized"
                trace_extra = {"llm": self._trace_decision(llm_decision),
                               "router": None,
                               "router_confidence": router_confidence}
            else:
                decision, source, trace_extra = self._arbitrate_llm_router(
                    request, llm_decision, router_decision,
                    router_confidence)
        else:
            router_decision, router_confidence = router.route_with_confidence(request)
            if router_decision is not None and (
                    router_confidence == "strong" or self.mode == "router_only"):
                decision = router_decision
                source = "router"
                trace_extra = {"router_confidence": router_confidence}
            elif router_decision is not None and self.llm and self.llm.available():
                llm_decision = self._ask_llm(request)
                decision, source, trace_extra = self._arbitrate_llm_router(
                    request, llm_decision, router_decision, router_confidence)
            else:
                decision = router_decision
                source = "router" if decision else "none"
            if decision is None and self.mode != "router_only" \
                    and self.llm and self.llm.available():
                decision = self._ask_llm(request)
                source = "llm_ok" if decision else "unrecognized"
        return decision, source, trace_extra, usage_before

    # ------------------------------------------------------------------ #
    def _arbitrate_llm_router(self, request: str, llm_decision,
                              router_decision, router_confidence: str = "strong"):
        if llm_decision is None:
            meta = {
                "llm": None,
                "router": self._trace_decision(router_decision),
            }
            err = getattr(self.llm, "last_error", "") if self.llm else ""
            if err:
                meta["llm_error"] = err
            return router_decision, "llm_schema_fail_fallback", meta
        if llm_decision == router_decision:
            return router_decision, "llm_router_confirmed", {
                "llm": self._trace_decision(llm_decision),
                "router": self._trace_decision(router_decision)}

        llm_mut = self._is_mutating(llm_decision)
        router_mut = self._is_mutating(router_decision)
        meta = {"llm": self._trace_decision(llm_decision),
                "router": self._trace_decision(router_decision),
                "llm_mutating": llm_mut,
                "router_mutating": router_mut,
                "router_confidence": router_confidence}
        if llm_mut != router_mut:
            if llm_mut:
                return router_decision, "llm_mutation_blocked_router_readonly", meta
            history = self._history_followup_decision(request, llm_decision,
                                                      router_decision)
            if history == llm_decision:
                meta["history_followup"] = self._trace_decision(history)
                return llm_decision, "mutation_blocked_by_history_followup", meta
            if history == router_decision:
                meta["history_followup"] = self._trace_decision(history)
                return router_decision, "mutation_kept_by_history_followup", meta
            if router_confidence == "strong" and self._explicit_mutation_request(request):
                return router_decision, "router_mutation_confirmed_by_action", meta
            mode = self._confirm_mutation_mode(
                request, llm_decision, router_decision)
            meta["mutation_confirmation"] = mode
            if mode == "MUTATE":
                return router_decision, "router_mutation_confirmed_by_mode", meta
            if mode == "QUERY":
                return llm_decision, "router_mutation_blocked_by_mode_query", meta
            return llm_decision, "router_mutation_inconclusive_query_default", meta

        if not llm_mut and not router_mut:
            history = self._history_followup_decision(request, llm_decision,
                                                      router_decision)
            if history == router_decision:
                meta["history_followup"] = self._trace_decision(history)
                return router_decision, "readonly_history_router_guard", meta
            if history == llm_decision:
                meta["history_followup"] = self._trace_decision(history)
                return llm_decision, "readonly_history_llm_guard", meta
            semantic = self._readonly_semantic_decision(request, llm_decision,
                                                        router_decision)
            if semantic == router_decision:
                meta["readonly_semantic"] = self._trace_decision(semantic)
                return router_decision, "readonly_semantic_router_guard", meta
            if semantic == llm_decision:
                meta["readonly_semantic"] = self._trace_decision(semantic)
                return llm_decision, "readonly_semantic_llm_guard", meta
            confirmed, confirm_meta = self._confirm_readonly_disagreement(
                request, llm_decision, router_decision)
            meta["confirmation_order"] = confirm_meta
            meta["confirmation"] = self._trace_decision(confirmed)
            if confirmed == router_decision:
                return router_decision, "readonly_confirmed_router", meta
            if confirmed == llm_decision:
                return llm_decision, "readonly_confirmed_llm", meta
            # Both candidates are read-only, so choosing the LLM preserves the
            # hidden-prompt generalisation path without risking netlist mutation.
            return llm_decision, "readonly_disagreement_llm_default", meta

        if llm_mut and router_mut and llm_decision and router_decision \
                and llm_decision[0] == router_decision[0]:
            merged = dict(llm_decision[1] or {})
            for key, val in (router_decision[1] or {}).items():
                if val not in (None, ""):
                    merged[key] = val
            return (router_decision[0], merged), \
                "mutating_same_tool_args_merged", meta

        # Both candidates mutate and disagree.  A strong router match protects
        # public-case exact semantics; weak matches are only advisory because
        # fuzz showed they can misread timing language as basis remapping.
        if router_confidence == "strong":
            return router_decision, "mutating_disagreement_router_guard", meta
        # Do not let a weak router match regain overwrite authority through a
        # second LLM call.  Targeted fuzz showed A/B confirm can prefer the
        # weak basis route over the correct optimize route for "less serial".
        return llm_decision, "mutating_weak_router_llm_default", meta

    def _is_mutating(self, decision) -> bool:
        return bool(decision and decision[0] in tools._MUTATING_TOOLS)

    def _history_followup_decision(self, request: str, llm_decision,
                                   router_decision):
        low = request.lower()
        if not re.search(r"\b(were|was)\b.*\b(added|removed|eliminated|"
                         r"merged|collapsed|found|inserted|deleted|introduced)\b", low) \
                and not re.search(r"\b(count|how many|what number of)\b.*"
                                  r"\b(found|reported|vanished|disappeared|"
                                  r"removed|remove|find|add|introduce)\b", low) \
                and not re.search(r"\b(added|introduced|increase|delta)\b.*"
                                  r"(?:\b(how many|count|number)\b|\?)", low) \
                and not re.search(r"\b(how many|count|number)\b.*"
                                  r"\b(added|introduced|increase|delta)\b", low) \
                and not re.search(r"\b(just|previous|prior|that)\b.*"
                                  r"\b(removed|reported|found)\b", low) \
                and not re.search(r"\bfrom\b.*\breport\b.*\bhow many\b", low) \
                and "disappeared" not in low:
            return None
        history_tools = {"last_count", "gates_added_of_type"}
        if router_decision and router_decision[0] in history_tools:
            return router_decision
        if llm_decision and llm_decision[0] in history_tools:
            return llm_decision
        return None

    def _readonly_semantic_decision(self, request: str, llm_decision,
                                    router_decision):
        low = request.lower()
        candidates = [d for d in (router_decision, llm_decision) if d]

        if re.search(r"\b(now|current(?:ly)?|after|restructured)\b", low):
            for dec in candidates:
                if dec[0] == "count_type_now":
                    return dec

        if re.search(r"\b(how many|number of|count)\b", low) and \
                re.search(r"\b(logic cone|cone of)\b", low):
            for dec in candidates:
                if dec[0] == "fanin_cone_count":
                    return dec
        if re.search(r"\b(list|enumerate|full gate list|give the full gate list)\b", low) \
                and re.search(r"\b(feed|logic cone|fanin|fan-in)\b", low):
            for dec in candidates:
                if dec[0] == "transitive_fanin":
                    return dec
        return None

    def _explicit_mutation_request(self, request: str) -> bool:
        low = request.lower()
        # These are imperative/objective words from transformation and
        # optimization requests.  Deliberately avoid passive history words such
        # as "removed" or "found"; those are read-only follow-up queries.
        return bool(re.search(
            r"\b(optimi[sz](?:e|ation|ing)|minimi[sz](?:e|ation|ing)|"
            r"reduc(?:e|ing)|restructur(?:e|ing)|"
            r"reconstruct|rewrite|remap|convert|replace|decompose|simplify|"
            r"propagat(?:e|ing)|remove|delete|eliminate|insert|buffer|"
            r"limit fanout|balance|collapse|sweep|merge|transform)\b",
            low))

    def _confirm_readonly_disagreement(self, request: str, llm_decision,
                                       router_decision):
        swap = int(hashlib.sha256(request.encode("utf-8", "replace"))
                   .hexdigest()[:2], 16) & 1
        options = [("A", router_decision), ("B", llm_decision)]
        roles = {"A": "router", "B": "llm"}
        if swap:
            options = [("A", llm_decision), ("B", router_decision)]
            roles = {"A": "llm", "B": "router"}
        hint = (
            "Two read-only tool choices were proposed for this request.\n"
            "Candidate A: {at} {aa}\n"
            "Candidate B: {bt} {ba}\n"
            "Pick the one that best matches the user's request. Reply with "
            "only A or B. The candidate labels are anonymous and may be "
            "presented in either order."
        ).format(at=options[0][1][0], aa=options[0][1][1],
                 bt=options[1][1][0], ba=options[1][1][1])
        ans = self._ask_text(
            "You choose between two read-only EDA tool candidates.", 
            request + "\n\n" + hint)
        if ans:
            m = re.search(r"\b([AB])\b", ans.strip().upper())
            if m:
                label = m.group(1)
                return options[0][1] if label == "A" else options[1][1], roles
        return None, roles

    def _confirm_mutating_disagreement(self, request: str, llm_decision,
                                       router_decision):
        if not self.llm or not self.llm.available():
            return None, {}
        swap = int(hashlib.sha256(("mut:" + request).encode("utf-8", "replace"))
                   .hexdigest()[:2], 16) & 1
        options = [("A", router_decision), ("B", llm_decision)]
        roles = {"A": "router", "B": "llm"}
        if swap:
            options = [("A", llm_decision), ("B", router_decision)]
            roles = {"A": "llm", "B": "router"}
        hint = (
            "Two mutating EDA tool choices were proposed for this request.\n"
            "Candidate A: {at} {aa}\n"
            "Candidate B: {bt} {ba}\n"
            "Pick the one whose operation and arguments best match the user's "
            "requested design change. Reply with only A or B."
        ).format(at=options[0][1][0], aa=options[0][1][1],
                 bt=options[1][1][0], ba=options[1][1][1])
        ans = self._ask_text(
            "You choose between two mutating EDA tool candidates.",
            request + "\n\n" + hint)
        if ans:
            m = re.search(r"\b([AB])\b", ans.strip().upper())
            if m:
                label = m.group(1)
                return options[0][1] if label == "A" else options[1][1], roles
        return None, roles

    def _confirm_mutation_mode(self, request: str, llm_decision,
                               router_decision):
        if not self.llm or not self.llm.available():
            return None
        prompt = (
            "Classify the user's request as exactly one word.\n"
            "MUTATE: the request asks to modify, rewrite, optimize, simplify, "
            "remove, insert, or otherwise change the current netlist/design.\n"
            "QUERY: the request only asks to inspect, count, report, verify, "
            "or describe the current design without changing it.\n"
            "Do not explain. Reply with only MUTATE or QUERY.\n\n"
            "Request: {req}\n"
            "Read-only candidate: {lt} {la}\n"
            "Mutating candidate: {rt} {ra}"
        ).format(req=request, lt=llm_decision[0], la=llm_decision[1] or {},
                 rt=router_decision[0], ra=router_decision[1] or {})
        try:
            res = self.llm.complete(
                "You classify EDA requests as MUTATE or QUERY.", prompt, [])
        except Exception:
            return None
        if not res:
            return None
        if res[0] == "text":
            text = str(res[1] or "").strip().upper()
            if re.search(r"\bMUTATE\b", text):
                return "MUTATE"
            if re.search(r"\bQUERY\b", text):
                return "QUERY"
            return None
        if res[0] == "tool":
            return "MUTATE" if self._is_mutating((res[1], res[2] or {})) \
                else "QUERY"
        return None

    def _trace_decision(self, decision):
        if not decision:
            return None
        return {"tool": decision[0], "args": decision[1] or {}}

    def _usage_snapshot(self) -> dict:
        if not self.llm:
            return {}
        usage = getattr(self.llm, "usage", {}) or {}
        return dict(usage)

    def _attach_usage(self, trace_extra: dict, before: dict) -> None:
        if not self.llm or not before:
            return
        usage = getattr(self.llm, "usage", {}) or {}
        delta = {}
        for key, val in usage.items():
            if isinstance(val, (int, float)):
                old = before.get(key, 0)
                diff = val - old
                if diff:
                    delta[key] = diff
        if delta:
            trace_extra["llm_usage"] = delta

    # ------------------------------------------------------------------ #
    def _trace(self, request: str, source: str, tool: str, args: dict,
               extra: Optional[dict] = None) -> None:
        if not os.environ.get("CADA_TRACE_ROUTING"):
            return
        try:
            payload = {
                "source": source,
                "tool": tool,
                "args": args or {},
                "request": request,
            }
            if extra:
                payload.update(extra)
            sys.stderr.write("[route-trace] " + json.dumps(
                payload, sort_keys=True) + "\n")
            sys.stderr.flush()
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    def _ask_llm(self, request: str, hint: str = ""):
        state = self._state_summary()
        msg = request + "\n\n" + state
        if hint:
            msg += "\n\n" + hint
        try:
            res = self.llm.complete(SYSTEM_PROMPT, msg, tools.TOOL_SCHEMAS)
        except Exception:
            return None
        if not res or res[0] != "tool":
            return None
        _, name, args = res
        args = args or {}
        if name not in tools._TOOLS:
            return None
        if name == "begin_testcase" and not self._is_begin_testcase_request(request):
            if not hint:
                return self._ask_llm(
                    request,
                    "This is NOT a testcase-initialization message. Do not use "
                    "begin_testcase just because the request says 'for this "
                    "testcase'; choose the actual EDA operation being requested.")
            return None
        # validate the model filled every REQUIRED argument; if not, give it one
        # informed retry naming the missing args (small models sometimes pick the
        # right tool but drop an argument).  Avoids dispatching a doomed call.
        missing = [r for r in _REQUIRED.get(name, [])
                   if not str(args.get(r, "")).strip()]
        if missing:
            if not hint:
                h = ("The '%s' operation needs argument(s) %s -- take them "
                     "from the request." % (name, ", ".join(missing)))
                return self._ask_llm(request, h)
            # The informed retry was still schema-incomplete.  Do not pass a
            # predictably invalid tool call to dispatch; let router/planner
            # fallback handle the request instead.
            return None
        return (name, args)

    def _is_begin_testcase_request(self, request: str) -> bool:
        low = request.lower()
        return bool("beginning of" in low or "case name is" in low or
                    "start of testcase" in low or "new testcase" in low)

    def _state_summary(self) -> str:
        parts = [
            "Current deterministic state summary:",
            "case_name={}".format(self.ctx.case_name),
            "design_loaded={}".format("yes" if self.ctx.design is not None else "no"),
        ]
        if self.ctx.last_value is not None:
            parts.append("previous_operation_count={}".format(self.ctx.last_value))
        if self.ctx.last_report:
            parts.append("previous_report_items={}".format(len(self.ctx.last_report)))
        if self.ctx.last_pre is not None:
            parts.append("previous_transform_snapshot_available=yes")
        if self.ctx.snapshots:
            parts.append("named_snapshots={}".format(
                ",".join(sorted(self.ctx.snapshots.keys()))))
        return "\n".join(parts)

    def _ask_text(self, system: str, user: str) -> str:
        try:
            res = self.llm.complete(system, user, [])
        except Exception:
            return ""
        if not res:
            return ""
        if res[0] == "text":
            return str(res[1] or "")
        if res[0] == "tool":
            return str(res[1] or "")
        return ""

    def _ask_entity_repair(self, request: str, needed) -> Optional[dict]:
        if self.mode == "router_only" or not self.llm or not self.llm.available():
            return None
        candidates = entity_guard.describe_candidates(request, self.ctx)
        prompt = (
            "A deterministic router selected this EDA tool call, but one or "
            "more entity arguments do not exist in the current parsed design.\n"
            "Do not choose a different tool. Do not compute the EDA answer. "
            "Only repair entity argument values using names from the original "
            "request and current design candidates.\n\n"
            "Request: {request}\n"
            "Tool: {tool}\n"
            "Current args: {args}\n"
            "Invalid args: {invalid}\n"
            "Valid net names mentioned in the request: {nets}\n"
            "Valid gate names mentioned in the request: {gates}\n\n"
            "Reply as JSON only: {{\"tool\": \"{tool}\", \"args\": {{...}}}}"
        ).format(
            request=request,
            tool=needed.tool,
            args=json.dumps(needed.current_args, sort_keys=True),
            invalid=json.dumps(needed.invalid, sort_keys=True),
            nets=json.dumps(candidates["nets"], sort_keys=True),
            gates=json.dumps(candidates["gates"], sort_keys=True),
        )
        try:
            res = self.llm.complete(
                "You repair invalid EDA tool-call entity arguments.", prompt, [])
        except Exception:
            return None
        parsed = self._parse_entity_repair_response(res)
        if parsed is None or parsed[0] != needed.tool:
            return None
        merged = dict(needed.current_args)
        invalid_args = {item["arg"] for item in needed.invalid}
        for key in invalid_args:
            if key in parsed[1]:
                merged[key] = parsed[1][key]
        if not self._entity_repair_uses_mentioned_candidates(
                merged, needed.invalid, candidates):
            return None
        try:
            return entity_guard.validate_only(parsed[0], merged, self.ctx)
        except ToolError:
            return None

    def _entity_repair_uses_mentioned_candidates(
            self, args: dict, invalid: list, candidates: dict) -> bool:
        nets = set(candidates.get("nets", []))
        gates = set(candidates.get("gates", []))
        for item in invalid:
            value = args.get(item["arg"])
            if not isinstance(value, str) or not value.strip():
                return False
            value = value.strip()
            if item["kind"] == "net" and value not in nets:
                return False
            if item["kind"] == "gate" and value not in gates:
                return False
        return True

    def _parse_entity_repair_response(self, res):
        if not res:
            return None
        if res[0] == "tool":
            return res[1], res[2] or {}
        if res[0] != "text":
            return None
        text = str(res[1] or "").strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.S).strip()
        try:
            obj = json.loads(text)
        except Exception:
            return None
        if not isinstance(obj, dict):
            return None
        name = obj.get("tool")
        args = obj.get("args", {})
        if not isinstance(name, str) or not isinstance(args, dict):
            return None
        return name, args

    def _plan_fallback(self, request: str) -> str:
        """Open-world fallback (ARCHITECTURE.md §4): when neither the router nor
        the LLM tool-pick matched a single capability, let the LLM author a typed
        PLAN over the basis (planner.solve) and execute it deterministically.
        Fires ONLY on otherwise-unrecognised requests, so it can never regress a
        routed case; with no LLM (offline/router_only) it degrades to the old
        unrecognised message."""
        if self.mode != "router_only" and self.llm and self.llm.available():
            try:
                import planner
                return planner.solve(request, self.llm, self.ctx)
            except Exception:
                pass
        return self._unrecognised(request)

    def _unrecognised(self, request: str) -> str:
        return ("Request understood as a query, but it did not match any known "
                "EDA operation. Please rephrase using netlist terms (paths, "
                "cones, depth, fanout, equivalence, buffering, remapping, "
                "optimization).")
