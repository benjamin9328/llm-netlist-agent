"""
planner.py - L4 plan-compose executor (typed IR over the L2 basis).

The composition fallback (ARCHITECTURE.md §4, BORROW-1 / AutoEDA): when the
router has no confident single capability, the LLM emits a typed PLAN -- a
sequence of steps, each calling ONE whitelisted basis primitive with typed args
and binding the result to a handle that later steps reference.  The executor
runs the plan DETERMINISTICALLY over primitives; the LLM never touches the data,
only authors the composition.

Plan shape (plain JSON, grammar-constrainable):
    {
      "steps": [
        {"op": "all_nets",   "args": {"d": "$design"},                       "out": "nets"},
        {"op": "metric_map", "args": {"d": "$design", "kind": "fanout",
                                       "domain": "$nets"},                    "out": "fmap"},
        {"op": "select",     "args": {"mapping": "$fmap", "op": ">", "k": 4}, "out": "sel"},
        {"op": "keys",       "args": {"mapping": "$sel"},                     "out": "result"}
      ],
      "render": {"kind": "list", "handle": "$result",
                 "title": "Nets with fanout > 4"}
    }

Handles: "$design" = the current design, "$ctx" = the session, "$<name>" = a
prior step's `out`.  Args are JSON literals or handle refs.  Only ops in
OP_REGISTRY may be called (closed action space -- no arbitrary code, no
hallucinated primitives).
"""
from __future__ import annotations

import inspect
import json
from typing import Any, Dict, List, Optional

import capabilities as cap
import primitives as p

LIST_INLINE_CAP = 100   # lists longer than this should be spilled to file (A16)


class PlanError(Exception):
    """A malformed/invalid plan (unknown op/handle, bad args)."""


# --------------------------------------------------------------------------
# closed action space: the ONLY callables a plan may invoke
# --------------------------------------------------------------------------
OP_REGISTRY = {
    # sources
    "all_gates": p.all_gates, "all_nets": p.all_nets, "all_pi": p.all_pi,
    "all_po": p.all_po, "all_dff": p.all_dff, "dff_pin_net": p.dff_pin_net,
    # metrics
    "fanout": p.fanout, "depth": p.depth, "cone_gates": p.cone_gate_count,
    "net_count": p.net_count, "metric_map": p.metric_map,
    # traversal
    "fanin_cone": p.fanin_cone, "fanout_cone": p.fanout_cone,
    "reachable": p.reachable, "shared_fanin": p.shared_fanin,
    "is_cut": p.is_cut, "articulation_points": p.articulation_points,
    "path_exists": p.path_exists, "every_path_through": p.every_path_through,
    "longest_path": p.longest_path, "path_count": p.path_count,
    # functional
    "equivalent": p.equivalent, "constant": p.constant, "depends": p.depends,
    "boolean_expr": p.boolean_expr, "equivalent_designs": p.equivalent_designs,
    # relational glue
    "select": p.select, "sort_desc": p.sort_desc, "top_k": p.top_k,
    "argmax": p.argmax, "count": p.count, "keys": p.keys,
    "group_by": p.group_by,
    # state / history (take $ctx)
    "delta_of_last_edit": cap.delta_of_last_edit,
}


def _resolve(v: Any, env: Dict[str, Any], ctx) -> Any:
    """Resolve an arg: a "$handle" ref, or a JSON literal as-is."""
    if isinstance(v, str) and v.startswith("$"):
        name = v[1:]
        if name == "design":
            if getattr(ctx, "design", None) is None:
                raise PlanError("no design is loaded")
            ctx.design.ensure_index()
            return ctx.design
        if name == "ctx":
            return ctx
        if name in env:
            return env[name]
        raise PlanError("unknown handle ${}".format(name))
    return v


def run_plan(plan: Dict[str, Any], ctx) -> Dict[str, Any]:
    """Execute a plan's steps deterministically; return the handle env."""
    if not isinstance(plan, dict) or "steps" not in plan:
        raise PlanError("plan must be an object with a 'steps' list")
    env: Dict[str, Any] = {}
    for i, step in enumerate(plan["steps"]):
        op = step.get("op")
        fn = OP_REGISTRY.get(op)
        if fn is None:
            raise PlanError("step {}: unknown op {!r}".format(i, op))
        raw_args = step.get("args", {})
        if not isinstance(raw_args, dict):
            raise PlanError(
                "step {} ({}): 'args' must be an object {{name: value}}, got {}"
                .format(i, op, type(raw_args).__name__))
        try:
            args = {k: _resolve(v, env, ctx) for k, v in raw_args.items()}
        except PlanError as e:
            raise PlanError("step {} ({}): {}".format(i, op, e))
        try:
            res = fn(**args)
        except PlanError:
            raise
        except Exception as e:           # any primitive failure (bad args, wrong
            raise PlanError("step {} ({}): {}: {}".format(  # handle type, ...)
                i, op, type(e).__name__, e))  # -> clean PlanError -> informed retry
        env[step.get("out", "_{}".format(i))] = res
    return env


def render(spec: Optional[Dict[str, Any]], env: Dict[str, Any]) -> str:
    """Format a plan result into the answer string."""
    if not spec:
        return ""
    name = spec.get("handle", "")
    val = env.get(name[1:] if name.startswith("$") else name)
    kind = spec.get("kind", "value")
    title = spec.get("title", "")
    if kind == "yesno":
        return "Yes" if val else "No"
    if kind == "count":
        n = len(val) if hasattr(val, "__len__") else val
        return "{}{}".format((title + ": ") if title else "", n)
    if kind == "value":
        return "{}{}".format((title + ": ") if title else "", val)
    if kind == "list":
        items = list(val) if val is not None else []
        head = "{} ({} item{})".format(title or "Result", len(items),
                                        "" if len(items) == 1 else "s")
        if len(items) <= LIST_INLINE_CAP:
            body = "\n".join("  - {}".format(it) for it in items)
            return head + (":\n" + body if items else ": none.")
        # large sets must spill to file (A16/A21.3) -- wired to tools._emit_list
        # when the planner is integrated; for now report the count honestly.
        return head + " (too large to inline; will be written to file)."
    return str(val)


def execute(plan: Dict[str, Any], ctx) -> str:
    """Run a plan and render its result -- the single entry point."""
    env = run_plan(plan, ctx)
    return render(plan.get("render"), env)


# ==========================================================================
# plan authoring (L4 + BORROW-1): NL request -> typed plan, via the LLM.
# The LLM only authors the composition; the executor above runs it. The system
# prompt is STABLE (the op catalog is fixed) so it is prompt-cacheable.
# ==========================================================================
def catalog() -> str:
    """Machine-readable op catalog for the prompt: 'op(args): one-line doc'."""
    lines = []
    for name, fn in OP_REGISTRY.items():
        try:
            params = [pn for pn in inspect.signature(fn).parameters]
        except (TypeError, ValueError):
            params = []
        doc = (fn.__doc__ or "").strip().splitlines()
        lines.append("- {}({}): {}".format(name, ", ".join(params),
                                            doc[0].strip() if doc else ""))
    return "\n".join(sorted(lines))


_SYSTEM_TEMPLATE = """You translate a gate-level-netlist question into a PLAN: a \
JSON object {{"steps":[...], "render":{{...}}}} that is executed deterministically \
over a FIXED set of primitives. Use ONLY the ops below; never invent an op or write \
code.

OPS  (op(args): description)
{catalog}

RULES
- step: {{"op": <op>, "args": {{<argname>: <literal or "$handle">}}, "out": <handle>}}
- `args` is ALWAYS an object keyed by parameter name -- even for a single arg,
  e.g. count is {{"op":"count","args":{{"x":"$h"}},"out":"n"}} (never "args":"$h").
- "$design" is the loaded design; "$<name>" is a previous step's `out`.
- metric_map kind in {{"fanout","depth","cone_gates"}}; select op in {{">",">=","<","<=","==","!="}}.
- render: {{"kind": "list"|"count"|"value"|"yesno", "handle": "$<handle>", "title": <str>}}
- Output ONLY the JSON plan object. No prose, no code fences.

EXAMPLE request: "List all nets that drive more than 4 loads."
{{"steps":[{{"op":"all_nets","args":{{"d":"$design"}},"out":"nets"}},\
{{"op":"metric_map","args":{{"d":"$design","kind":"fanout","domain":"$nets"}},"out":"m"}},\
{{"op":"select","args":{{"mapping":"$m","op":">","k":4}},"out":"sel"}},\
{{"op":"keys","args":{{"mapping":"$sel"}},"out":"result"}}],\
"render":{{"kind":"list","handle":"$result","title":"Nets with fanout > 4"}}}}"""


def system_prompt() -> str:
    return _SYSTEM_TEMPLATE.format(catalog=catalog())


def _extract_json(text: str) -> str:
    """Pull the first balanced {...} object out of an LLM reply."""
    start = text.find("{")
    if start < 0:
        raise PlanError("no JSON object in plan output")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    raise PlanError("unbalanced JSON in plan output")


def _plan_text(llm, system: str, user: str) -> str:
    """Ask the LLM for a plan (no tools); tolerate text/tool return shapes."""
    res = llm.complete(system, user, [])
    kind = res[0] if res else "text"
    if kind == "text" and len(res) >= 2:
        return res[1]
    if kind == "tool":
        raise PlanError("expected a JSON plan, got a tool call")
    return str(res[1]) if len(res) >= 2 else ""


def solve(request: str, llm, ctx, retries: int = 1) -> str:
    """Open-world fallback: have the LLM author a typed plan, execute it, render
    the answer.  One informed retry if the plan is malformed or fails."""
    system = system_prompt()
    user = request
    last = None
    for _ in range(retries + 1):
        try:
            plan = json.loads(_extract_json(_plan_text(llm, system, user)))
            return execute(plan, ctx)
        except (ValueError, PlanError) as e:
            last = e
            user = ("{}\n\nYour previous plan was invalid or failed: {}. "
                    "Return ONLY a corrected JSON plan.".format(request, e))
    raise PlanError("planner could not solve the request: {}".format(last))
