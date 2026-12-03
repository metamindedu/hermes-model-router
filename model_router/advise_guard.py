"""The ask_advisor tool and the read-only guard on the advisor's child.

The agent that is working asks one question and waits for the answer in the
same tool call. The answer comes from a native ``delegate_task`` child routed
to the ``advise`` slot, dispatched synchronously through the registered
tool-execution middleware so the runtime limit and every other delegation
observer apply as they do to an ordinary call.

The child may read but never change anything: every tool call from its session
outside ``READ_ONLY_TOOLS`` is blocked by a ``pre_tool_call`` hook, and so is a
later ``continue`` of that child. The guard binds the child's exact native
session and subagent ids from ``subagent_start`` and follows the session across
compaction. Bindings live in a process-wide store that outlives a plugin reload,
and any child whose goal carries the advisor marker is bound even without an
in-flight call record. The store is bounded: an in-flight call pins its ids,
completed ids expire after 24 hours, and each profile keeps at most 4,096 ids
per kind (an active pin may temporarily exceed that cap; release trims it).
If the child of a call cannot be bound, its answer is discarded and the call
reports the refusal.

Nothing here writes settings or Hermes state; the bindings live in memory.
"""
from __future__ import annotations

import contextvars
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time
import types
from typing import Any, Callable, Mapping
from uuid import uuid4

from .slots import ADVISE_SLOT

logger = logging.getLogger(__name__)

TOOL_NAME = "ask_advisor"
# Reading and looking up only. Everything else (terminal, code execution, file
# writes, browser, delegation, the deferred tool bridge, MCP tools) is blocked.
READ_ONLY_TOOLS = frozenset({
    "read_file", "search_files", "web_search", "web_extract", "skill_view", "skills_list", "vision_analyze",
})
ADVISE_TARGET_SECONDS = 300
# The advisor has no fixed per-call runtime cap: about five minutes is the target, not a limit.
# The native task carries 0 (no plugin total), and the host's generic tool deadline is raised by the
# per-tool deadline floor below so a long-but-valid consultation can finish and return its result.
ADVISE_TIMEOUT_SECONDS = 0
ADVISE_DEADLINE_FLOOR_SECONDS = 24 * 60 * 60
# Bindings are process-wide so a reload keeps blocking a released advisor child.
# They are bounded: an in-flight call's ids stay pinned, completed ids expire
# after a generous continuation window, and each profile keeps at most this many
# ids per kind (oldest first) so a long-lived Gateway cannot grow without bound.
BINDING_TTL_SECONDS = 24 * 60 * 60
BINDING_MAX_IDS = 4096
BINDING_SWEEP_SECONDS = 60
QUESTION_LIMIT = 4000
CONTEXT_LIMIT = 24000
# Every advisor child's goal starts with this marker. The goal is fixed text: the question rides in the
# context, which the host's batch template-marker check does not inspect.
GOAL_MARKER = re.compile(r"Advisor consultation [0-9a-f]{12}\. ")
BLOCK_MESSAGE = ("Blocked by Model Router: the advisor is read-only. Only {tools} are available; "
                 "answer from what you can read and leave every change to the agent that asked.")
CONTINUE_BLOCK_MESSAGE = ("Blocked by Model Router: an advisor child cannot be continued. "
                          "Ask a new question with ask_advisor instead.")
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "recommendation": {"type": "string", "description": "What to do next, stated directly."},
        "reasons": {"type": "array", "items": {"type": "string"}, "description": "Why, in short points."},
        "risks": {"type": "array", "items": {"type": "string"}, "description": "What could go wrong or still needs checking."},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    },
    "required": ["recommendation", "confidence"],
}
# A module name outside this plugin's package, so a plugin reload (which evicts the package's
# modules and re-registers fresh hooks) finds the same bindings again.
_STORE_MODULE = "_hermes_model_router_advisor_bindings"

_ACTIVE_CALL: contextvars.ContextVar["_AdvisorCall | None"] = contextvars.ContextVar(
    "model_router_advisor_call", default=None,
)


class _BindingMap(dict):
    """dict[id -> expiry] with the pre-reload set.add() alias.

    A plugin reload can overlap an old hook that still calls ``.add()`` on the
    previous set; accepting that call keeps the old guard working. ``active``
    is the owning ``_Bindings`` active map, so the alias also honours the cap.
    """

    def __init__(self, *args: Any, active: dict[str, set[str]] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.active = active if active is not None else {}

    def add(self, value: str) -> None:
        self[value] = time.monotonic() + BINDING_TTL_SECONDS
        while len(self) > BINDING_MAX_IDS:
            victim = next((key for key in self if key not in self.active), None)
            if victim is None:
                break  # All remaining ids are pinned; active pins may exceed the cap.
            self.pop(victim, None)


@dataclass
class _Bindings:
    lock: threading.Lock = field(default_factory=threading.Lock)
    sessions: _BindingMap = field(default_factory=_BindingMap)
    subagents: _BindingMap = field(default_factory=_BindingMap)
    # id -> set of call tokens currently keeping it pinned against the cap.
    active_sessions: dict[str, set[str]] = field(default_factory=dict)
    active_subagents: dict[str, set[str]] = field(default_factory=dict)
    calls: dict[str, Any] = field(default_factory=dict)
    next_sweep: float = 0.0

    def __post_init__(self) -> None:
        self.sessions.active = self.active_sessions
        self.subagents.active = self.active_subagents


@dataclass
class _AdvisorCall:
    guard: "AdviseGuard"
    goal: str
    parent_session_id: str
    token: str = field(default_factory=lambda: uuid4().hex)
    started: int = 0
    unbound: bool = False
    closed: bool = False
    pinned_sessions: set[str] = field(default_factory=set)
    pinned_subagents: set[str] = field(default_factory=set)


def _normalise_bindings(entry: Any) -> None:
    """Migrate bindings created by an earlier plugin load without losing them.

    Called with ``entry.lock`` held by ``_bindings``. An old guard's pinned
    sets cannot be attributed to a surviving call, so they are dropped while
    their ids remain bound in ``sessions``/``subagents`` for the TTL.
    """
    now = time.monotonic()
    for name in ("active_sessions", "active_subagents"):
        if not isinstance(getattr(entry, name, None), dict):
            setattr(entry, name, {})
    for name, active_name in (("sessions", "active_sessions"), ("subagents", "active_subagents")):
        value = getattr(entry, name, None)
        if isinstance(value, set):
            value = _BindingMap({item: now + BINDING_TTL_SECONDS for item in value})
            setattr(entry, name, value)
        elif isinstance(value, dict) and not isinstance(value, _BindingMap):
            value = _BindingMap(value)
            setattr(entry, name, value)
        elif not isinstance(value, dict):
            value = _BindingMap()
            setattr(entry, name, value)
        value.active = getattr(entry, active_name)
    if not isinstance(getattr(entry, "calls", None), dict):
        entry.calls = {}
    entry.next_sweep = 0.0
    _prune(entry, now)


def _bindings(home_key: str) -> Any:
    """This profile's process-wide bindings; created once, shared by every load of the plugin."""
    store = sys.modules.get(_STORE_MODULE)
    if store is None:
        fresh = types.ModuleType(_STORE_MODULE)
        fresh.lock = threading.Lock()
        fresh.homes = {}
        store = sys.modules.setdefault(_STORE_MODULE, fresh)
    with store.lock:
        entry = store.homes.get(home_key)
        if entry is None:
            entry = store.homes[home_key] = _Bindings()
        with entry.lock:
            _normalise_bindings(entry)
        return entry


def _pin(bindings: Any, kind: str, value: str, owner: str) -> None:
    getattr(bindings, "active_" + kind).setdefault(value, set()).add(owner)


def _unpin(bindings: Any, kind: str, value: str, owner: str) -> None:
    active = getattr(bindings, "active_" + kind)
    owners = active.get(value)
    if owners is None:
        return
    owners.discard(owner)
    if not owners:
        active.pop(value, None)


def _bound(bindings: Any, kind: str, value: str, now: float) -> bool:
    """Whether an id is a live binding: pinned by a call, or not yet expired.

    Read paths call this so an expired key is not treated as live just because
    no new binding happened to trigger a prune. An expired unpinned key is
    removed here; an expired key still pinned stays for its call.
    """
    mapping = getattr(bindings, kind)
    active = getattr(bindings, "active_" + kind)
    expires = mapping.get(value)
    if expires is None:
        return False
    if expires <= now and value not in active:
        mapping.pop(value, None)
        return False
    return True


def _prune(bindings: Any, now: float) -> None:
    """Drop expired ids and, beyond the per-kind cap, the oldest unpinned ids.

    A size-only trim does not advance the shared TTL deadline: a map that keeps
    exceeding the cap must not postpone expiry cleanup for the other map.
    """
    ttl_due = now >= bindings.next_sweep
    for kind, active_kind in (("sessions", "active_sessions"), ("subagents", "active_subagents")):
        mapping = getattr(bindings, kind)
        active = getattr(bindings, active_kind)
        if not ttl_due and len(mapping) <= BINDING_MAX_IDS:
            continue
        if ttl_due:
            for key, expires in list(mapping.items()):
                if expires <= now and key not in active:
                    mapping.pop(key, None)
        excess = len(mapping) - BINDING_MAX_IDS
        if excess > 0:
            for key in list(mapping):
                if excess <= 0:
                    break
                if key not in active:
                    mapping.pop(key, None)
                    excess -= 1
    if ttl_due:
        bindings.next_sweep = now + BINDING_SWEEP_SECONDS


def _remember(bindings: Any, kind: str, value: str, now: float) -> None:
    getattr(bindings, kind)[value] = now + BINDING_TTL_SECONDS
    _prune(bindings, now)


def _advisor_goal(subagent_id: str) -> str:
    """The core's live/recent goal for a subagent id, or "" when unknown.

    A lookup failure is not "no record": the caller blocks the continuation
    instead of treating an unreadable registry as permission.
    """
    from .native_watchdog import _subagent_registry
    record = _subagent_registry().get_subagent_attribution(subagent_id)
    return str(record.get("goal") or "") if isinstance(record, dict) else ""


def _identifier(value: Any) -> str | None:
    if (not isinstance(value, str) or not value or len(value) > 256 or value != value.strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        return None
    return value


def _home_key(path: Any) -> str:
    return os.path.normcase(str(Path(path).resolve(strict=True)))


def advisor_call_active(home: Any, goal: Any) -> bool:
    """Whether ``goal`` is the in-flight ask_advisor call of this profile, asked by the current parent."""
    call = _ACTIVE_CALL.get()
    try:
        if not (call is not None and not call.closed and call.guard.ready and isinstance(goal, str)
                and goal == call.goal and _home_key(home) == call.guard.home_key):
            return False
        # Inside the advisor child's own turn the active parent is the child, not the asker.
        parent = call.guard.get_active_parent()
        return _identifier(getattr(parent, "session_id", None)) == call.parent_session_id
    except Exception:
        return False


def _reply(status: str, **fields: Any) -> str:
    return json.dumps({"status": status, **fields}, ensure_ascii=False)


def _same_model(route: Mapping[str, Any], parent: Any) -> bool:
    model = getattr(parent, "model", None)
    provider = getattr(parent, "provider", None)
    return (isinstance(model, str) and isinstance(provider, str)
            and route.get("model", "").casefold() == model.casefold()
            and route.get("provider", "").casefold() == provider.casefold())


def _goal(nonce: str) -> str:
    return (f"Advisor consultation {nonce}. Another agent is doing the work and asks for your judgment on one "
            "question, given in the context. Answer it directly; do not do the work yourself.")


def _context(question: str, context: str) -> str:
    rules = ("You are read-only. You may read files and look things up; any tool that changes files, runs "
             "commands, drives a browser or delegates is blocked. Keep the answer short (about 700 tokens at "
             "most): a recommendation, the reasons, the risks, and your confidence.")
    text = rules + "\n\nQuestion:\n" + question
    return text + ("\n\nWhat the asking agent knows so far:\n" + context if context else "")


def _refusal_text(value: Any) -> str:
    return str(value)[:500] if value else "refused"


class AdviseGuard:
    """Session-bound read-only guard plus the synchronous advisor dispatch."""

    def __init__(
        self,
        home: str | Path,
        *,
        get_active_parent: Callable[[], Any],
        dispatch_backend: Callable[[Any], str],
        resolve_route: Callable[[], dict[str, Any]],
        run_delegation: Callable[[dict[str, Any], Any, Mapping[str, Any]], Any],
        routing_enabled: Callable[[], bool] = lambda: True,
    ) -> None:
        self.home_key = _home_key(home)
        self.get_active_parent = get_active_parent
        self.dispatch_backend = dispatch_backend
        self.resolve_route = resolve_route
        self.run_delegation = run_delegation
        self.routing_enabled = routing_enabled
        # Bound for the life of the process and shared across plugin reloads: a released session
        # could otherwise be continued with every tool. Holding a dead id only ever blocks more.
        self.bindings = _bindings(self.home_key)
        self.ready = False

    # ---- hooks -------------------------------------------------------------------------------

    def on_subagent_start(self, **payload: Any) -> None:
        goal = payload.get("child_goal")
        call = _ACTIVE_CALL.get()
        owned = (call is not None and call.guard is self and goal == call.goal
                 and payload.get("parent_session_id") == call.parent_session_id)
        # A child carrying the advisor marker is bound even without this call record (a reload,
        # a rebuilt or continued child): binding too much only blocks more.
        marked = isinstance(goal, str) and GOAL_MARKER.match(goal) is not None
        if not (owned or marked):
            return
        session_id = _identifier(payload.get("child_session_id"))
        subagent_id = _identifier(payload.get("child_subagent_id"))
        with self.bindings.lock:
            now = time.monotonic()
            # Re-check ownership under the lock: a release that won this lock
            # must leave a late start bound by TTL only, never registered/pinned.
            ours = owned and not call.closed
            if ours:
                call.started += 1
                self.bindings.calls[call.token] = call
                if session_id is not None:
                    _pin(self.bindings, "sessions", session_id, call.token)
                    call.pinned_sessions.add(session_id)
                if subagent_id is not None:
                    _pin(self.bindings, "subagents", subagent_id, call.token)
                    call.pinned_subagents.add(subagent_id)
            if session_id is not None:
                _remember(self.bindings, "sessions", session_id, now)
            if subagent_id is not None:
                _remember(self.bindings, "subagents", subagent_id, now)
            if session_id is None or subagent_id is None:
                if ours:
                    call.unbound = True
                return

    def on_post_compaction(self, session_id: Any = None, old_session_id: Any = None, **_: Any) -> None:
        new, old = _identifier(session_id), _identifier(old_session_id)
        if new is None or old is None:
            return
        with self.bindings.lock:
            now = time.monotonic()
            if _bound(self.bindings, "sessions", old, now):
                old_expires = self.bindings.sessions.get(old)
                owners = list(self.bindings.active_sessions.get(old, ()))
                for owner in owners:
                    call = self.bindings.calls.get(owner)
                    if call is not None:
                        _pin(self.bindings, "sessions", new, owner)
                        call.pinned_sessions.add(new)
                if owners:
                    # Pin first, then insert: otherwise a cap trim can evict the
                    # new session before its owners protect it, leaving the guard
                    # checking a session map that no longer contains it.
                    _remember(self.bindings, "sessions", new, now)
                elif old_expires is not None:
                    # With no owner, a compaction inherits the old session's
                    # absolute deadline instead of restarting the 24-hour
                    # clock. An already later deadline on the target wins.
                    current = self.bindings.sessions.get(new)
                    self.bindings.sessions[new] = (
                        old_expires if current is None or current < old_expires else current
                    )
                    _prune(self.bindings, now)

    def pre_tool_call(self, tool_name: Any = None, args: Any = None, session_id: Any = None,
                      task_id: Any = None, **_: Any) -> Any:
        try:
            with self.bindings.lock:
                # The child's conversation task id is its subagent id and survives a session rotation
                # whose compaction event was lost.
                now = time.monotonic()
                bound = ((isinstance(session_id, str) and _bound(self.bindings, "sessions", session_id, now))
                         or (isinstance(task_id, str) and _bound(self.bindings, "subagents", task_id, now)))
                if bound:
                    if tool_name in READ_ONLY_TOOLS:
                        return None
                    return {"action": "block", "message": BLOCK_MESSAGE.format(tools=", ".join(sorted(READ_ONLY_TOOLS)))}
                if tool_name == "delegate_task" and isinstance(args, dict):
                    action, target = args.get("action"), args.get("subagent_id")
                    if isinstance(action, str) and action.strip().lower() == "continue" and isinstance(target, str):
                        target = target.strip()
                        if _bound(self.bindings, "subagents", target, now):
                            return {"action": "block", "message": CONTINUE_BLOCK_MESSAGE}
                        try:
                            goal = _advisor_goal(target)
                        except Exception:
                            return {"action": "block", "message": CONTINUE_BLOCK_MESSAGE}
                        if GOAL_MARKER.match(goal):
                            return {"action": "block", "message": CONTINUE_BLOCK_MESSAGE}
            return None
        except Exception:
            # Block on our own internal errors, whatever the host does with a raising hook.
            logger.warning("advisor guard check failed; blocking the call", exc_info=False)
            return {"action": "block", "message": BLOCK_MESSAGE.format(tools=", ".join(sorted(READ_ONLY_TOOLS)))}

    # ---- tool --------------------------------------------------------------------------------

    def available(self) -> bool:
        """Offer the tool only when the guard is active and this profile routes task slots."""
        try:
            return self.ready and bool(self.routing_enabled())
        except Exception:
            return False

    def tool(self, args: Any, **kwargs: Any) -> str:
        try:
            return self._tool(args, kwargs)
        except Exception:
            logger.warning("ask_advisor failed", exc_info=False)
            return _reply("refused", error="advisor_unavailable",
                          message="The advisor could not run. Decide yourself; nothing was changed.")

    def _tool(self, args: Any, kwargs: Mapping[str, Any]) -> str:
        if not self.ready:
            return _reply("refused", error="guard_unavailable", message="The read-only advisor guard is not active.")
        if not isinstance(args, dict) or set(args) - {"question", "context"}:
            return _reply("refused", error="invalid_params", message="Send question and, optionally, context.")
        question, context = args.get("question"), args.get("context", "")
        if not isinstance(question, str) or not question.strip() or len(question) > QUESTION_LIMIT:
            return _reply("refused", error="invalid_question", message=f"question must be 1-{QUESTION_LIMIT} characters.")
        if not isinstance(context, str) or len(context) > CONTEXT_LIMIT:
            return _reply("refused", error="invalid_context", message=f"context must be at most {CONTEXT_LIMIT} characters.")
        if _ACTIVE_CALL.get() is not None:
            return _reply("refused", error="nested_advisor", message="An advisor call is already in progress here.")
        parent = self.get_active_parent()
        parent_session_id = _identifier(getattr(parent, "session_id", None))
        if parent is None or parent_session_id is None or kwargs.get("session_id") != parent_session_id:
            return _reply("refused", error="bound_parent_required", message="The advisor runs only for the agent that asked.")
        backend = self.dispatch_backend(parent)
        if backend not in ("model-router", "model-router-auto"):
            return _reply("refused", error="routing_backend_required",
                          message="This session does not delegate through Model Router task slots.")
        route = self.resolve_route()
        if _same_model(route, parent):
            return _reply("skipped", reason="same_model", model=route.get("model"),
                          message="The advise slot runs on your own model; decide yourself instead of asking.")

        goal = _goal(uuid4().hex[:12])
        task: dict[str, Any] = {"goal": goal, "context": _context(question.strip(), context.strip()),
                                "purpose": ADVISE_SLOT, "total_timeout_seconds": ADVISE_TIMEOUT_SECONDS}
        if backend == "model-router-auto":
            task["execution"] = "model"
        request = {"tasks": [task], "output_schema": OUTPUT_SCHEMA}
        call = _AdvisorCall(guard=self, goal=goal, parent_session_id=parent_session_id)
        token = _ACTIVE_CALL.set(call)
        try:
            raw = self.run_delegation(request, parent, kwargs)
        finally:
            try:
                self._release_call(call)
            finally:
                _ACTIVE_CALL.reset(token)
        return self._result(call, raw)

    def _release_call(self, call: "_AdvisorCall") -> None:
        try:
            with self.bindings.lock:
                # Close under the same lock the start hook uses, so a start
                # that lost the race cannot register a closed call.
                call.closed = True
                now = time.monotonic()
                for session_id in call.pinned_sessions:
                    _unpin(self.bindings, "sessions", session_id, call.token)
                    # A synchronous return is not proof the worker stopped: a
                    # timed-out dispatch can leave its thread running. Keep the
                    # binding for a fresh TTL from this return; only the cap pin
                    # is released.
                    self.bindings.sessions[session_id] = now + BINDING_TTL_SECONDS
                for subagent_id in call.pinned_subagents:
                    _unpin(self.bindings, "subagents", subagent_id, call.token)
                    self.bindings.subagents[subagent_id] = now + BINDING_TTL_SECONDS
                self.bindings.calls.pop(call.token, None)
                _prune(self.bindings, now)
        except Exception:
            logger.debug("advisor binding release failed", exc_info=True)

    def _refused(self, message: Any) -> str:
        text = _refusal_text(message)
        if "max_spawn_depth" in text:
            return _reply("refused", error="depth_limit",
                          message="This agent is already a delegated child at the depth limit; it cannot ask the advisor.")
        return _reply("refused", error="dispatch_refused", message=text)

    def _result(self, call: _AdvisorCall, raw: Any) -> str:
        if call.unbound or call.started > 1:
            return _reply("refused", error="guard_unbound",
                          message="The advisor child could not be bound to the read-only guard; its answer was discarded.")
        payload = raw if isinstance(raw, dict) else None
        if payload is None and isinstance(raw, str):
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError):
                payload = None
        if not isinstance(payload, dict):
            return _reply("refused", error="no_result", message="The advisor returned no readable result.")
        results = payload.get("results")
        if not isinstance(results, list):
            # A whole-call refusal (preflight, depth, pause): no child was built.
            return self._refused(payload.get("error"))
        if len(results) != 1 or not isinstance(results[0], dict):
            return _reply("refused", error="no_result", message="The advisor returned no readable result.")
        entry = results[0]
        route = entry.get("route")
        if isinstance(route, dict) and route.get("refused") is True:
            # The route refused this task: no child was built for it.
            return self._refused(entry.get("error"))
        if call.started == 0:
            # A result entry without a bound start means a child ran unguarded.
            return _reply("refused", error="guard_unbound",
                          message="The advisor child could not be bound to the read-only guard; its answer was discarded.")
        status = entry.get("status")
        reply: dict[str, Any] = {
            "advice": entry.get("summary"),
            "schema_valid": entry.get("schema_valid"),
            "model": entry.get("model"),
            "route": route,
            "duration_seconds": entry.get("duration_seconds"),
        }
        if entry.get("error"):
            reply["error"] = _refusal_text(entry["error"])
        if entry.get("schema_note"):
            reply["schema_note"] = entry["schema_note"]
        reply["note"] = "Advice is input to your decision, not a verified fact or approval."
        return _reply("ok" if status == "completed" else "failed", **reply)


SCHEMA = {
    "name": TOOL_NAME,
    "description": (
        "Ask a stronger model for advice at a decision point while you keep doing the work yourself. Use it "
        "sparingly: before committing to an approach, after the same failure twice, or before declaring a hard task "
        "done. The advisor is read-only (it can read files and look things up but cannot change anything) and does "
        "not see this conversation, so put the decision, what you tried, the evidence and the relevant absolute paths "
        "or excerpts in context. About five minutes is the target, but there is no fixed five-minute cut-off: "
        "the call waits for the advisor to finish and returns its answer even when that takes longer. If the advise slot runs "
        "on your own model the call is skipped; decide yourself. A delegated child at the delegation depth limit "
        "cannot ask. Advice is input, not approval or verified fact."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "question": {"type": "string", "description": "The one decision you want advice on."},
            "context": {"type": "string", "description": "What the advisor needs: goal, findings so far, options considered, absolute file paths or excerpts."},
        },
        "required": ["question"],
    },
}


def _run_delegation(request: dict[str, Any], parent: Any, kwargs: Mapping[str, Any]) -> Any:
    """The synchronous native call, through every registered tool-execution middleware."""
    from hermes_cli.middleware import run_tool_execution_middleware
    from .native_watchdog import _delegate_task

    def terminal(args: Any) -> Any:
        return _delegate_task(**dict(args), parent_agent=parent, background=False)

    context = {name: kwargs.get(name) or "" for name in ("task_id", "tool_call_id", "turn_id", "api_request_id", "conversation_id")}
    return run_tool_execution_middleware("delegate_task", request, terminal,
                                         session_id=getattr(parent, "session_id", "") or "", **context)


def advisor_deadline_floor(_args: Mapping[str, Any] | None = None) -> float:
    """How long one advisor call may legitimately block, for the host's generic tool deadline."""
    return float(ADVISE_DEADLINE_FLOOR_SECONDS)


def _install_advisor_deadline_floor(handler: Any, *, scope: str | None = None) -> bool:
    """Raise the host's generic tool deadline for this one tool, without a core patch.

    ``PluginContext.register_tool`` does not yet forward ``ToolEntry.deadline_floor``, but the
    registry entry supports it for plugin tools. Set it only on the entry that still holds this
    exact handler; if the field is unavailable, fail open to the host's generic deadline.
    """
    try:
        from tools.registry import registry

        entry = registry.get_entry(TOOL_NAME, scope=scope) if scope else registry.get_entry(TOOL_NAME)
        if entry is None or getattr(entry, "handler", None) is not handler or not hasattr(entry, "deadline_floor"):
            return False
        entry.deadline_floor = advisor_deadline_floor
        return True
    except Exception:
        logger.debug("advisor deadline floor unavailable", exc_info=True)
        return False


def register_advise_guard(ctx: Any, home: str | Path, *, routing_enabled: Callable[[], bool] = lambda: False,
                          run_delegation: Callable[..., Any] | None = None) -> AdviseGuard | None:
    """Register the guard hooks first and the tool last; any failure leaves the tool unavailable."""
    from .native_watchdog import _dispatch_backend, _get_active_parent

    def resolve_route() -> dict[str, Any]:
        from hermes_constants import reset_hermes_home_override, set_hermes_home_override
        from .native_delegation import resolve_slot_route
        from .service import Service
        token = set_hermes_home_override(str(home))
        try:
            return resolve_slot_route(Path(home), Service(), ADVISE_SLOT)[0]
        finally:
            reset_hermes_home_override(token)

    try:
        guard = AdviseGuard(home, get_active_parent=_get_active_parent, dispatch_backend=_dispatch_backend,
                            resolve_route=resolve_route, run_delegation=run_delegation or _run_delegation,
                            routing_enabled=routing_enabled)
    except Exception:
        logger.debug("advisor guard unavailable for this profile", exc_info=True)
        return None
    handles: list[Any] = []
    try:
        handles.append(ctx.register_hook("pre_tool_call", guard.pre_tool_call))
        handles.append(ctx.register_hook("subagent_start", guard.on_subagent_start))
        handles.append(ctx.register_hook("post_compaction", guard.on_post_compaction))
        guard.ready = True  # only once every hook is registered
    except Exception:
        for handle in reversed(handles):
            dispose = getattr(handle, "dispose", None)
            if callable(dispose):
                try:
                    dispose()
                except Exception:
                    pass
        logger.warning("advisor guard hooks could not be registered; ask_advisor stays unavailable")
    handler = guard.tool
    ctx.register_tool(name=TOOL_NAME, toolset="model_router", schema=SCHEMA, handler=handler,
                      check_fn=guard.available)
    _install_advisor_deadline_floor(handler, scope=getattr(getattr(ctx, "_manager", None), "scope_key", None))
    return guard
