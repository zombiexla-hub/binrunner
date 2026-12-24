"""Human confirm before a write (MCP elicitation; the 2026-07-28 "input required" flow).

`apply=true` used to be the whole gate: the model set the flag and the write ran. A gated tool answers the
first apply=true call with "input required" instead; the client asks the editor and re-sends the call with
the answer. The tool body runs only on an accept.

    ~/.binrunner/config.yaml (or env BINRUNNER_CONFIRM_WRITES):
        confirm_writes: auto     # ask when the client can ask; otherwise the apply flag decides (default)
        confirm_writes: always   # a client that cannot ask gets a refusal, never a write
        confirm_writes: never    # do not ask

The question is built from the tool's own plan and ends with an id worked out from the WHOLE plan (every item, not
only the ones the line names). The SDK ties an answer to the exact wording it was asked with, and the tool compares
the id again with the plan it is about to run (changed_since_yes), so a yes to one plan cannot be spent on another. Which calls write, and each tool's line: gates.py.
The ask happens before the tool body runs, so nothing takes focus between Avid activate and DoCommand.
Limit: the client decides who answers. A client that answers elicitations by itself defeats this gate.
"""
import hashlib
import json
import time

from mcp.server.mcpserver import AcceptedElicitation, Elicit
from pydantic import BaseModel, Field

from . import config

MODES = ("auto", "always", "never")


class Confirm(BaseModel):
    apply: bool = Field(default=True, title="Apply this plan", description="Untick to leave the project untouched.")


class Skip(BaseModel):
    """No question was asked. `refused` is set when the write must not run."""
    reason: str
    refused: bool = False


def mode():
    v = config.setting("confirm_writes", "auto")
    if isinstance(v, bool):  # YAML reads a bare on/off/yes/no as a boolean
        v = "always" if v else "never"
    v = str(v).strip().lower()
    if v not in MODES:  # a typo must not silently drop the gate
        raise RuntimeError(f"confirm_writes must be one of {MODES}, not {v!r}")
    return v


def can_ask(ctx):
    """Did the client declare form elicitation? (A bare `elicitation: {}` counts; url-only does not.)"""
    caps = ctx.client_capabilities
    el = caps.elicitation if caps is not None else None
    return el is not None and (el.form is not None or el.url is None)


_seen = {}        # (tool, reuse key) -> (when, line, project name, plan id): what a slow plan said when last worked out
REUSE_S = 1800
_asked, _yes = {}, {}      # (tool, project) -> plan id: of the last question, of the last yes not yet used
VOLATILE = {"seconds", "mode", "scratch", "started", "backup", "stage", "ok", "applied"}    # differ between runs of one plan


def plan_id(plan):
    """Short id of everything a plan would do. Two plans with one changed item have two ids."""
    def clean(v):
        if isinstance(v, dict):
            return {str(k): clean(x) for k, x in v.items() if not str(k).startswith("_") and k not in VOLATILE}
        if isinstance(v, (set, frozenset)):
            return sorted((clean(x) for x in v), key=str)
        if isinstance(v, (list, tuple)):
            return [clean(x) for x in v]
        return v
    return hashlib.sha256(json.dumps(clean(plan), sort_keys=True, default=str).encode()).hexdigest()[:8]


def changed_since_yes(tool, project, plan):
    """Why the plan that is about to run is not the one the editor said yes to, or None. A yes is used once. None
    too when nobody was asked (confirm_writes never, or a client that cannot ask)."""
    yes = _yes.pop((tool, project), None)
    if yes is None or yes == plan_id(plan):
        return None
    return "the project changed after the editor said yes, so the plan is not the same any more; nothing was written. Run it again"


def note(tool, key, line, name=None, pid=None):
    """Keep a slow plan's line so the confirm that follows does not work the plan out again."""
    if key is not None and line is not None:
        _seen[(tool, key)] = (time.monotonic(), line, name, pid)


def forget(tool):
    for k in [k for k in _seen if k[0] == tool]:
        del _seen[k]


def ask(ctx, tool, writes, project, plan, describe, reuse=None):
    """The outcome of one gated call before its body runs: an `Elicit` (ask the editor) or a `Skip`.

    writes: does this call change a project? plan() -> the tool's own plan (apply=false); describe(plan) -> one
    line for the editor, or None when the plan changes nothing (no question then). A plan that raises fails the
    call: the gate never opens on an error.
    reuse: for plans that are slow to work out (audio sync, a scratch edit), a callable giving a hashable key
    that changes when the project's bins change. The line is kept under it for REUSE_S, so the retry after the
    editor answers does not measure everything again. Without reuse the plan is worked out on every round.
    """
    if not writes:
        return Skip(reason="plan only")
    m = mode()
    if m == "never":
        return Skip(reason="confirm_writes is never")
    key = reuse() if callable(reuse) else reuse
    hit = _seen.get((tool, key)) if key is not None else None
    if hit and time.monotonic() - hit[0] < REUSE_S:
        _, line, name, pid = hit
    else:
        p = plan()
        line = describe(p)
        name = p.get("project") if isinstance(p, dict) else None
        pid = plan_id(p)
        note(tool, key, line, name, pid)
    _yes.pop((tool, project), None)
    if line is None:
        return Skip(reason="nothing to change")
    if not can_ask(ctx):
        if m == "always":
            return Skip(reason="this client cannot ask the editor to confirm and confirm_writes is 'always'; "
                               "nothing was written", refused=True)
        return Skip(reason="client cannot ask; the apply flag decides")
    _asked[(tool, project)] = pid
    return Elicit(f"Binrunner wants to change the Avid project {name or project!r}.\n{tool}: {line}.\nPlan {pid}. Apply?",
                  Confirm)


def verdict(outcome, project=None, tool=None):
    """None when the call may go on; otherwise the dict the tool returns instead of writing."""
    if outcome is None:  # called in-process, not through MCP
        return None
    if isinstance(outcome, AcceptedElicitation):
        d = outcome.data
        if isinstance(d, Skip):
            return {"project": project, "ok": False, "refused": d.reason} if d.refused else None
        if isinstance(d, Confirm) and d.apply:
            if tool:
                forget(tool)  # the write changes the project: a kept line is stale from here on
                if _asked.get((tool, project)):
                    _yes[(tool, project)] = _asked.pop((tool, project))
            return None
        how = "left 'Apply this plan' unticked"
    else:
        how = {"decline": "declined", "cancel": "cancelled"}.get(outcome.action, outcome.action)
    return {"project": project, "ok": False, "declined": True,
            "refused": f"the editor {how}; nothing was written. Do not retry unless the editor asks."}


def client(ctx):
    """Who is on the other end and whether it can show a confirm (for `status`)."""
    params = ctx.request_context.session.client_params
    info = getattr(params, "client_info", None)
    return {"name": getattr(info, "name", None), "version": getattr(info, "version", None),
            "protocol": ctx.protocol_version, "can_confirm": can_ask(ctx), "confirm_writes": mode()}
