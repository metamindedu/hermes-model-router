"""Cooperatively stop over-budget native ``delegate_task`` children.

This observer owns only its timer and private timeout-cause evidence. Native
Hermes remains the source of ownership and lifecycle truth through
``delegate_task(action='list'/'stop')``.
"""
from __future__ import annotations

import contextvars
from dataclasses import dataclass, field
from importlib import import_module
import json
import logging
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Mapping, TypeGuard
from uuid import uuid4

from . import continuation_receipts as cr

logger = logging.getLogger(__name__)

POLL_SECONDS = 1.0
MAX_EVIDENCE_RECORDS = 128
MAX_EVIDENCE_BYTES = 64 * 1024
EVIDENCE_NAME = "native-watchdog.jsonl"

_ACTIVE_DISPATCH: contextvars.ContextVar["_DispatchBinding | None"] = contextvars.ContextVar(
    "model_router_native_watchdog_dispatch", default=None,
)


AUTO_ROUTING_SUPPORTED = True


def _subagent_module(name: str, legacy: str):
    """Use the pre-0.23.6 path only when the relocated module itself is absent."""
    current = f'agent.subagents.{name}'
    try:
        return import_module(current)
    except ModuleNotFoundError as exc:
        if exc.name not in ('agent.subagents', current):
            raise  # A missing dependency is not evidence of an older host.
    return import_module(legacy)


def _subagent_registry():
    return _subagent_module('registry', 'tools.delegate_tool_registry')


def _dispatch_backend(parent: Any) -> str:
    from agent.delegation_backends import pinned_backend
    from agent.delegation_registry import configured_backend
    return pinned_backend(parent) or configured_backend(
        _subagent_module('config', 'tools.delegate_tool_config')._load_config()
    )


def _routed_policies(home: Path, args: Mapping[str, Any], backend: str = 'model-router', ordinary_total: int | float = 0) -> dict[str, tuple[str, int | float]]:
    """Preflight the native-normalized goals before *any* child can be built."""
    from .native_delegation import PURPOSE_SLOTS, auto_execution, _origin, _timeout
    from .service import Service
    from tools.delegate_tool_tasks import _normalize_task_list
    service = Service()
    profile = _origin(home, service)
    config = {}
    if backend in ('model-router', 'model-router-auto'):
        try:
            config = service.routing_config(profile)
        except Exception:
            if backend == 'model-router':
                raise
    if backend == 'model-router' and config.get('enabled') is not True:
        raise ValueError('routing disabled')
    tasks, error = _normalize_task_list(args.get('goal'), args.get('context'), args.get('tasks'),
                                        args.get('output_schema'), '', 2**31 - 1)
    if error or not tasks:
        raise ValueError('invalid tasks')
    policies = {}
    for task in tasks:
        goal = task.get('goal')
        purpose = task.get('purpose')
        execution = 'model' if backend == 'model-router' else 'profile'
        if backend == 'model-router-auto':
            try:
                execution = auto_execution(task)
            except (ValueError, TypeError):
                continue  # Native provider owns per-task refusal, preserving valid siblings.
            if execution == 'model' and config.get('enabled') is not True:
                continue
        # Custom purposes are known from the routing config (the store's defined custom slots).
        slots = config.get('purpose_slots') or PURPOSE_SLOTS
        slot = (slots.get(purpose) if isinstance(purpose, str) else None) if execution == 'model' else 'profile'
        if not isinstance(goal, str):
            raise ValueError('invalid routed task')
        if slot is None:
            # Native per-task validation/provider refusal owns this task. It
            # must not prevent valid siblings from being routed.
            continue
        limits = config.get('slot_timeout_seconds') or {}
        budget = task.get('total_timeout_seconds', limits.get(slot) if execution == 'model' else ordinary_total)
        if not _timeout(budget):
            continue  # provider refuses it before a child can be constructed
        policy = (slot, budget)
        if goal in policies and policies[goal] != policy:
            raise ValueError('ambiguous routed goal')
        policies[goal] = policy
    return policies


def verify_routed_binding(home: Path, goal: Any, slot: str, budget: int | float) -> bool:
    """A route may proceed only in its verified, same-process native dispatch."""
    binding = _ACTIVE_DISPATCH.get()
    try:
        return bool(binding is not None and not binding.closed and not binding.watchdog.closed
                    and binding.claim is None and binding.routed_policies is not None and isinstance(goal, str)
                    and binding.routed_policies.get(goal) == (slot, budget)
                    and _home_key(_canonical_home(home)) == binding.watchdog._home_key
                    and binding.watchdog._same_home()
                    and binding.watchdog.get_active_parent() is binding.parent_agent
                    and (budget == 0 or binding.watchdog._scheduler is not None))
    except Exception:
        return False


def verify_provider_binding(home, task, slot, budget):
    """A continued native provider call is not a spawn grant for a matching goal."""
    binding = _ACTIVE_DISPATCH.get()
    if not binding or not binding.claim:
        return verify_routed_binding(home, task.get('goal'), slot, budget)
    row = binding.claim
    watchdog = binding.watchdog
    if (binding.closed or watchdog.closed or not watchdog._same_home() or _canonical_home(home) != watchdog.home
            or watchdog.get_active_parent() is not binding.parent_agent or binding.started
            or binding.parent_agent.session_id != binding.parent_session_id
            or row['goal'] != cr.digest(task.get('goal')) or row['slot'] != slot or row['budget'] != budget
            or row['explicit'] != ('total_timeout_seconds' in task) or (budget and watchdog._scheduler is None)):
        return False
    if not binding.preflight:
        # _durable_spec re-resolves only AFTER Core has claimed the exact row.
        native = _native_record(home, row['sid'])
        if native['state'] != 'claimed' or _native_generation({**native, 'state': 'completed'}) != row['native_run']:
            return False
    return True


def frozen_budget(task: Mapping[str, Any], current: Any) -> Any:
    """Only a continuation's *omitted* limit comes from the original dispatch."""
    binding = _ACTIVE_DISPATCH.get()
    if binding and binding.claim and 'total_timeout_seconds' not in task:
        return binding.claim['budget']
    return current


def observe_route(task, route, origin, slot, budget, definition=None):
    """Freeze only a genuine successful provider decision. Ambiguous goals get no receipt."""
    binding = _ACTIVE_DISPATCH.get()
    if not binding or binding.closed or binding.routed_policies is None:
        return
    goal = task['goal']
    execution = 'profile' if slot == 'profile' else 'model'
    data = dict(backend=binding.backend, origin=origin, execution=execution, slot=slot,
                selector=task.get('profile' if execution == 'profile' else 'purpose'), profile=route.get('profile'),
                budget=budget, explicit='total_timeout_seconds' in task, route=cr.digest([route, definition]),
                goal=cr.digest(goal))
    from .slots import is_custom_slot
    if binding.claim:
        if (any(binding.claim[k] != v for k, v in data.items()) or (is_custom_slot(slot) and not definition)):
            raise ValueError('continuation route changed')
        binding.validated = True
    elif ((is_custom_slot(slot) and not definition) or
          (goal in binding.decisions and binding.decisions[goal] != data)):
        binding.decisions[goal] = None
    else:
        binding.decisions[goal] = data


def _native_record(home, sid):
    """Read only the exact Core row. Never claim, recover, release, or edit it."""
    from persistence_assembly import open_persistence_reader
    with open_persistence_reader(home) as store:
        row = store.coordination.get_subagent(subagent_id=sid)
    if row is None or row.subagent_id != sid or row.document.get('subagent_id') != sid:
        raise ValueError('native record unavailable')
    return {**row.document, 'state': row.state.value}


def _native_tip(home, sid, previous):
    from agent.subagents.continuation import _segment_tip
    from persistence_assembly import open_persistence_reader
    with open_persistence_reader(home) as store:
        return _segment_tip(store, sid, previous)


def _session_child(home, session):
    from agent.subagents.sessions import SUBAGENT_ID_KEY
    from persistence_assembly import open_persistence_reader
    with open_persistence_reader(home) as store:
        segment = store.sessions.get(session)
    return segment.model_config.get(SUBAGENT_ID_KEY) if segment else None


def _native_generation(record):
    # Timestamps here are opaque generation markers, NEVER elapsed time.
    if record['state'] not in ('completed', 'resumable') or not record.get('run_started_at') or not record.get('stopped_at'):
        raise ValueError('native run not settled')
    return cr.digest([record[k] for k in ('subagent_id', 'session_id', 'run_started_at', 'stopped_at',
                                          'run_origin', 'outcome', 'model', 'endpoint', 'route_request', 'delegation_id')])


def _native_route(route):
    """Compare only native routing semantics, never rotating credentials or arbitrary config."""
    from urllib.parse import urlsplit
    from .native_delegation import _chain
    url = route.creds.get('base_url')
    if url:
        parts = urlsplit(url)
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError('unsupported endpoint')
    # Arbitrary request overrides / ACP args can change the billed model or contain secrets.
    if any(route.creds.get(key) for key in ('request_overrides', 'command', 'args')):
        raise ValueError('unsupported native route')
    chain = _chain(route.routing_cfg.get('fallback_providers') or [])
    return cr.digest([route.backend, route.label, route.request, str(route.profile_home), route.reasoning_effort,
                      chain, *[route.creds.get(k) for k in ('provider', 'model', 'api_mode', 'service_tier')], url])


def _cached_spec(sid):
    reg = _subagent_registry()
    with reg._active_subagents_lock:
        recent = reg._recent_subagents.get(sid)
        return recent.get('resume') if recent and recent.get('state') == 'resumable' else None


def _read_timeouts(home: Path) -> Mapping[str, Any]:
    """Read this profile's model-router settings without editing Hermes config."""
    from .timeouts import read_timeouts

    return read_timeouts(home)


def _get_hermes_home() -> Path:
    from hermes_constants import get_hermes_home

    return get_hermes_home()


def _get_active_parent() -> Any:
    from agent.subagent_lifecycle import get_active_subagent_parent

    return get_active_subagent_parent()


def _delegate_task(**kwargs: Any) -> Any:
    return _subagent_module('spawn', 'tools.delegate_tool').delegate_task(**kwargs)


def _valid_nonnegative_number(value: Any) -> TypeGuard[int | float]:
    """JSON integers are finite regardless of size; floats must be finite."""
    if type(value) is int:
        return value >= 0
    return type(value) is float and math.isfinite(value) and value >= 0


def _safe_identifier(value: Any) -> str | None:
    """Accept an exact host ID; never trim, normalize, or synthesize identifiers."""
    if (not isinstance(value, str) or not value or len(value) > 256
            or value != value.strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        return None
    return value


def _canonical_home(value: Any) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("profile home must be absolute")
    resolved = path.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError("profile home must be a directory")
    return resolved


def _home_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve(strict=True)))


def _response_dict(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_owned_list(value: Any) -> dict[str, dict[str, Any]] | None:
    """Parse only the public native list contract; malformed results fail closed."""
    payload = _response_dict(value)
    if not payload or payload.get("action") != "list":
        return None
    count = payload.get("count")
    entries = payload.get("subagents")
    if type(count) is not int or count < 0 or not isinstance(entries, list) or count != len(entries):
        return None
    parsed: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        subagent_id = _safe_identifier(entry.get("subagent_id"))
        status = entry.get("status")
        if subagent_id is None or not isinstance(status, str) or not status:
            return None
        if subagent_id in parsed:
            return None
        running_seconds = entry.get("running_seconds")
        if not _valid_nonnegative_number(running_seconds):
            running_seconds = None
        parsed[subagent_id] = {"status": status, "running_seconds": running_seconds}
    return parsed


def _deadline_after_observation(now: float, total: int | float, running: int | float) -> float:
    """Represent the fixed monotonic deadline, preserving arbitrarily long finite limits.

    A duration larger than the platform float range is valid but cannot elapse
    during this process's lifetime; infinity is its practical monotonic deadline,
    not a configuration cap or rejection.
    """
    try:
        remaining = total - running
        if remaining <= 0:
            return now
        return now + float(remaining)
    except (OverflowError, TypeError, ValueError):
        return math.inf


@dataclass
class _DispatchBinding:
    watchdog: "NativeWatchdog"
    parent_agent: Any
    parent_session_id: str
    total_seconds: int | float = 0
    routed_policies: dict[str, tuple[str, int | float]] | None = None
    context: contextvars.Context | None = None
    child_ids: set[str] = field(default_factory=set)
    closed: bool = False
    backend: str = ""
    decisions: dict = field(default_factory=dict)
    claim: dict | None = None
    preflight: bool = False
    validated: bool = False
    started: bool = False


@dataclass
class _ChildWatch:
    subagent_id: str
    child_session_id: str
    parent_agent: Any
    parent_session_id: str
    total_seconds: int | float
    control_context: contextvars.Context
    scope: _DispatchBinding
    registered: bool = False
    first_running_seconds: int | float | None = None
    deadline: float | None = None
    stop_attempted: bool = False
    stop_outcome: str | None = None
    receipt: dict | None = None
    scope_closed: bool = False

    @property
    def key(self) -> tuple[int, str]:
        return id(self.parent_agent), self.subagent_id


class _ThreadScheduler:
    """One daemon polling thread per loaded profile plugin, never one per child."""

    def __init__(self, callback: Callable[[], None], interval: float, context: contextvars.Context):
        self.callback = callback
        self.interval = interval
        self.context = context.copy()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        def run() -> None:
            while not self.stop_event.wait(self.interval):
                try:
                    self.callback()
                except Exception:
                    # The native tool path and native child are never affected by observer failure.
                    logger.debug("native watchdog poll failed", exc_info=True)

        self.thread = threading.Thread(
            target=self.context.run, args=(run,), name="model-router-native-watchdog", daemon=True,
        )
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()


class NativeWatchdog:
    """Track exact children created inside ordinary native ``delegate_task`` calls."""

    def __init__(
        self,
        home: str | Path,
        total_seconds: int | float,
        *,
        get_hermes_home: Callable[[], Any] = _get_hermes_home,
        get_active_parent: Callable[[], Any] = _get_active_parent,
        delegate_task: Callable[..., Any] = _delegate_task,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        scheduler_factory: Callable[[Callable[[], None], float, contextvars.Context], Any] | None = None,
        poll_interval: float = POLL_SECONDS,
        read_timeouts_fn: Callable[[Path], Mapping[str, Any]] | None = None,
    ) -> None:
        if not _valid_nonnegative_number(total_seconds):
            raise ValueError("native watchdog requires a nonnegative finite total limit")
        if (type(poll_interval) not in (int, float) or not math.isfinite(poll_interval)
                or poll_interval <= 0):
            raise ValueError("poll interval must be positive and finite")
        self.home = _canonical_home(home)
        self._home_key = _home_key(self.home)
        self.receipts = cr.ReceiptStore(self.home)
        self.total_seconds = total_seconds
        self.read_timeouts_fn = read_timeouts_fn
        self.get_hermes_home = get_hermes_home
        self.get_active_parent = get_active_parent
        self.delegate_task = delegate_task
        self.monotonic = monotonic
        self.wall_clock = wall_clock
        self.scheduler_factory = scheduler_factory or _ThreadScheduler
        self.poll_interval = float(poll_interval)
        self._lock = threading.RLock()
        self._control_lock = threading.Lock()
        self._evidence_lock = threading.Lock()
        self._children: dict[tuple[int, str], _ChildWatch] = {}
        self._pending_dispatches: set[int] = set()
        self._settling = {}  # sid -> (receipt, observed ms); survives native list disappearance
        self._scheduler: Any = None
        self._closed = False

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def children(self) -> dict[str, _ChildWatch]:
        """Read-only-by-convention test/diagnostic snapshot keyed by native ID."""
        with self._lock:
            return {watch.subagent_id: watch for watch in self._children.values()}

    def _same_home(self) -> bool:
        try:
            return _home_key(_canonical_home(self.get_hermes_home())) == self._home_key
        except (OSError, RuntimeError, TypeError, ValueError):
            return False

    def _spawn_action(self, args: Any) -> bool:
        if not isinstance(args, dict):
            return False
        action = args.get("action")
        if action is None or action == "":
            return True
        if not isinstance(action, str):
            return False
        return action.strip().lower() == "spawn"

    def middleware(self, **kwargs: Any) -> Any:
        """Wrap the real native call without changing its arguments or result."""
        next_call = kwargs.get("next_call")
        if not callable(next_call):
            raise TypeError("tool_execution middleware requires next_call")
        args = kwargs.get('args')
        if (kwargs.get('tool_name') == 'delegate_task' and isinstance(args, dict)
                and isinstance(args.get('action'), str) and args['action'].strip().lower() == 'continue'):
            return self._continue(args, kwargs.get('session_id'), next_call)
        if kwargs.get("tool_name") != "delegate_task" or not self._spawn_action(args):
            return next_call()

        binding: _DispatchBinding | None = None
        token: contextvars.Token | None = None
        routed = False
        backend = ''
        try:
            parent = self.get_active_parent()
            try:
                backend = _dispatch_backend(parent)
                routed = backend in ('model-router', 'model-router-profiles', 'model-router-auto')
            except Exception:
                # The provider itself refuses a missing binding, even if backend discovery fails.
                routed = False
            if not self.closed and self._same_home():
                total_seconds = self.total_seconds
                if self.read_timeouts_fn is not None:
                    settings = self.read_timeouts_fn(self.home)
                    total_seconds = settings.get("delegate_total_seconds") if isinstance(settings, Mapping) else None
                if not _valid_nonnegative_number(total_seconds):
                    raise ValueError("native total-runtime settings cannot be verified")
                parent_session_id = _safe_identifier(getattr(parent, "session_id", None))
                tool_session_id = _safe_identifier(kwargs.get("session_id"))
                if ((total_seconds > 0 or routed or backend == "default") and parent is not None and parent_session_id is not None
                        and tool_session_id == parent_session_id):
                    binding = _DispatchBinding(self, parent, parent_session_id, total_seconds=total_seconds, backend=backend)
                    if routed:
                        binding.routed_policies = _routed_policies(self.home, kwargs.get('args'), backend, total_seconds)
                    token = _ACTIVE_DISPATCH.set(binding)
                    binding.context = contextvars.copy_context()
                    if routed and any(budget > 0 for _slot, budget in binding.routed_policies.values()):
                        with self._lock:
                            self._pending_dispatches.add(id(binding))
                        self._ensure_scheduler(binding.context)
                        if self._scheduler is None:
                            raise ValueError('watchdog scheduler unavailable')
        except Exception:
            # Instrumentation is fail-open; the exact original native call still runs once.
            logger.warning("native total-runtime observation unavailable; original delegation remains unchanged", exc_info=False)
            if token is not None:
                _ACTIVE_DISPATCH.reset(token)
                token = None
            if binding is not None:
                with self._lock:
                    self._pending_dispatches.discard(id(binding))
            binding = None

        if routed and binding is None:
            self._stop_scheduler_if_idle()
            return json.dumps({'error': 'Model Router delegation refused: watchdog binding or task policies could not be verified.'})
        if binding is None:
            return next_call()
        returned: Any = None
        try:
            returned = next_call()
            return returned
        finally:
            if token is not None:
                _ACTIVE_DISPATCH.reset(token)
            binding.closed = True
            with self._lock:
                self._pending_dispatches.discard(id(binding))
                for subagent_id in binding.child_ids:
                    watch = self._children.get((id(binding.parent_agent), subagent_id))
                    if watch is not None and watch.scope is binding:
                        watch.scope_closed = True
            payload = _response_dict(returned)
            # A native synchronous terminal result/preflight error cannot have
            # queued work left. Retire unobserved short-lived or refused builds;
            # retain dispatched or ambiguous work until native truth settles.
            if payload is not None and payload.get("status") != "dispatched" and (
                    isinstance(payload.get("results"), list) or "error" in payload):
                with self._lock:
                    for key, watch in list(self._children.items()):
                        if watch.scope is binding:
                            self._children.pop(key, None)
                self._stop_scheduler_if_idle()
            elif not binding.child_ids:
                self._stop_scheduler_if_idle()

    def _continue(self, args, session, next_call):
        # Keep the native call OUTSIDE the refusal handler. No replay, no
        # intercepted native result, no plugin-side rebuild or ownership claim.
        claim = token = binding = None
        result, entered = None, False
        sid = _safe_identifier(args.get('subagent_id'))
        refusal = ('Model Router continuation refused: original runtime or route cannot be verified. '
                   'Do not replace it with a fresh spawn without explicit approval.')
        try:
            try:
                parent = self.get_active_parent()
                backend = _dispatch_backend(parent)
                if self.closed or not self._same_home() or sid is None or not _safe_identifier(session) or session != getattr(parent, 'session_id', None):
                    raise ValueError('unbound')
                db = getattr(parent, '_session_db', None)
                db_home = getattr(getattr(db, 'scope', None), 'profile_dir', None)
                db_path = getattr(db, 'db_path', None)
                if not isinstance(db_home, (str, Path)) and isinstance(db_path, (str, Path)):
                    db_home = Path(db_path).parent
                if isinstance(db_home, (str, Path)) and _canonical_home(db_home) != self.home:
                    raise ValueError('different native store')
                row = self.receipts.lookup(sid)
                if row is None and backend not in (*cr.ROUTED, 'default'):
                    # A third-party backend owns its own policy. Only pass through an
                    # exact cached child of that backend, never an unclassified durable row.
                    cached = _cached_spec(sid)
                    if not cached or cached['route'].backend != backend:
                        raise ValueError('unknown route')
                else:
                    if not row or row['state'] != 'closed' or backend != row['backend']:
                        raise ValueError('receipt unavailable')
                    remaining = max(0, row['budget'] - row['consumed_ms'] / 1000)
                    if row['budget'] and remaining <= 0:
                        refusal = 'Model Router continuation refused: the original cumulative runtime budget is exhausted.'
                        raise ValueError('exhausted')
                    record = _native_record(self.home, sid)
                    if (_native_generation(record) != row['native_run'] or cr.digest(record['goal']) != row['goal']
                            or record['session_id'] != row['session'] or row['owner'] not in record['owners']):
                        raise ValueError('different native generation')
                    if not _subagent_registry()._owns_subagent_record({'ancestor_owner_session_ids': record['owners']}, parent):
                        raise ValueError('not owned')
                    request = record['route_request']
                    cached = _cached_spec(sid)
                    if cached and (cached['session_id'] != row['session'] or cr.digest(cached['goal']) != row['goal']
                                   or cached['model'] != record['model'] or cached['route'].request != request
                                   or cached['route'].backend != backend):
                        raise ValueError('cached spec mismatch')
                    claim = self.receipts.claim(row)
                    binding = _DispatchBinding(self, parent, session, total_seconds=remaining, backend=backend, claim=claim)
                    token = _ACTIVE_DISPATCH.set(binding)
                    binding.context = contextvars.copy_context()
                    if remaining:
                        with self._lock:
                            self._pending_dispatches.add(id(binding))
                        self._ensure_scheduler(binding.context)
                        if self._scheduler is None:
                            raise ValueError('scheduler unavailable')
                    if backend in cr.ROUTED:
                        binding.routed_policies = {record['goal']: (row['slot'], row['budget'])}
                        # Core's in-process path uses its cached TaskRoute without consulting the
                        # provider. Re-run its read-only routing decision before the native call.
                        from agent.subagents import routes, config
                        task = {'goal': record['goal'], **request}
                        binding.preflight = True
                        current, err = routes.resolve_task_routes([task], config._load_config(), parent)
                        binding.preflight = False
                        if (err or len(current) != 1 or current[0].error or not binding.validated
                                or current[0].backend != backend or current[0].creds.get('model') != record['model']
                                or _native_route(current[0]) != row['native_route']
                                or (cached and _native_route(cached['route']) != row['native_route'])):
                            raise ValueError('route or consent changed')
                    # Resolution can take time. Do not dispatch if an unbound native start,
                    # disposal, backend switch or competing generation invalidated the claim.
                    if (self.closed or not self._same_home() or self.get_active_parent() is not parent
                            or parent.session_id != session or _dispatch_backend(parent) != backend
                            or self.receipts.lookup(sid) != claim
                            or _native_generation(_native_record(self.home, sid)) != claim['native_run']):
                        raise ValueError('dispatch changed')
            except Exception:
                return json.dumps({'error': refusal})
            entered = True
            result = next_call()
            return result
        finally:
            if binding is not None:
                binding.closed = True
                with self._lock:
                    self._pending_dispatches.discard(id(binding))
            if token is not None:
                _ACTIVE_DISPATCH.reset(token)
            if claim and not (binding and binding.started):
                # Only a known refusal BEFORE the build is refundable. A lost
                # response after dispatch may hide a running child.
                native_error = _response_dict(result) or {}
                target = 'closed' if ('error' in native_error or not entered) else 'void'
                try:
                    self.receipts.move(claim, 'claimed', target)
                except Exception:
                    pass  # non-closed on disk is itself a refusal
            self._stop_scheduler_if_idle()

    def on_subagent_start(self, **payload: Any) -> None:
        """Bind IDs from the real native build hook; registration/clock starts later."""
        binding = _ACTIVE_DISPATCH.get()
        sid = _safe_identifier(payload.get('child_subagent_id'))
        if binding is None or binding.watchdog is not self or binding.closed or self.closed:
            # Scheduler/direct Core starts have no middleware grant. This hook
            # is an observer, not a way to stop such a native dispatch.
            if sid and not self.closed and self._same_home():
                try:
                    self.receipts.invalidate(sid)
                except Exception:
                    pass  # native_run also has to match on a later manual call
            return
        try:
            if (not self._same_home() or self.get_active_parent() is not binding.parent_agent
                    or _safe_identifier(getattr(binding.parent_agent, "session_id", None))
                    != binding.parent_session_id):
                return
        except Exception:
            return
        if _safe_identifier(payload.get("parent_session_id")) != binding.parent_session_id:
            return
        child_session_id = _safe_identifier(payload.get("child_session_id"))
        subagent_id = _safe_identifier(payload.get("child_subagent_id"))
        if child_session_id is None or subagent_id is None:
            return
        goal = payload.get('child_goal')
        total_seconds = binding.total_seconds
        receipt = None
        if binding.claim:
            claim = binding.claim
            binding.started = True  # never refund an ambiguous build
            if subagent_id != claim['sid'] or cr.digest(goal) != claim['goal'] or (binding.routed_policies and not binding.validated):
                return
            try:
                if child_session_id != claim['session'] and _native_tip(self.home, subagent_id, claim['session']) != child_session_id:
                    return
                receipt = self.receipts.move(claim, 'claimed', 'running', owner=binding.parent_session_id,
                                             session=child_session_id, runs=claim['runs'] + 1)
            except Exception:
                pass  # still watch this run; the claim can never be spent again
        else:
            frozen = None
            if binding.routed_policies is not None:
                if not isinstance(goal, str) or goal not in binding.routed_policies:
                    return
                total_seconds = binding.routed_policies[goal][1]
                frozen = binding.decisions.get(goal)
            elif binding.backend == 'default' and isinstance(goal, str):
                frozen = dict(backend='default', origin=None, execution='ordinary', slot='ordinary', selector=None,
                              profile=None, budget=total_seconds, explicit=False, route=None, goal=cr.digest(goal))
            if frozen:
                try:
                    receipt = self.receipts.spawn(subagent_id, frozen, binding.parent_session_id, child_session_id)
                except Exception:
                    pass  # evidence failure must not change native spawn semantics
        if receipt and receipt['state'] == 'running':
            with self._lock:
                self._settling[subagent_id] = [receipt, 0]
        if total_seconds == 0:
            return
        context = binding.context
        if context is None:
            context = contextvars.copy_context()
        watch = _ChildWatch(
            subagent_id=subagent_id,
            child_session_id=child_session_id,
            parent_agent=binding.parent_agent,
            parent_session_id=binding.parent_session_id,
            total_seconds=total_seconds,
            control_context=context.copy(),
            scope=binding, receipt=receipt,
        )
        with self._lock:
            if self._closed:
                return
            key = watch.key
            existing = self._children.get(key)
            if existing is not None:
                # Never merge a recycled native ID with a different child session.
                if existing.child_session_id != child_session_id:
                    return
                return
            self._children[key] = watch
            binding.child_ids.add(subagent_id)
        self._ensure_scheduler(context)

    def on_subagent_stop(self, **payload: Any) -> None:
        """Retire only the exact completed child under its exact parent session."""
        if self.closed or not self._same_home():
            return
        parent_session_id = _safe_identifier(payload.get("parent_session_id"))
        child_session_id = _safe_identifier(payload.get("child_session_id"))
        if parent_session_id is None or child_session_id is None:
            return
        def same_owner(row):
            if row['owner'] == parent_session_id:
                return True
            # A parent can compress while this child is running. Let Core's
            # ordinary lineage predicate recognize that SAME owner; do not
            # pair another parent's stop by child text or current profile.
            parent = self.get_active_parent()
            return (getattr(parent, 'session_id', None) == parent_session_id and
                    _subagent_registry()._owns_subagent_record(
                        {'ancestor_owner_session_ids': [row['owner']]}, parent))
        with self._lock:
            candidates = [item for item in self._settling.values() if item[0]['session'] == child_session_id
                          and same_owner(item[0])]
            if len(candidates) == 1:
                self._settling.pop(candidates[0][0]['sid'], None)
        if not candidates and self._settling:
            # Compression can also rotate DURING a run; the hook then has the
            # tip, not the session seen at build. Never pair by goal or parent alone.
            try:
                sid = _session_child(self.home, child_session_id)
                with self._lock:
                    item = self._settling.get(sid)
                if item and same_owner(item[0]) and _native_tip(self.home, sid, item[0]['session']) == child_session_id:
                    with self._lock:
                        if self._settling.get(sid) is item:
                            candidates = [self._settling.pop(sid)]
            except Exception:
                pass
        if len(candidates) == 1:
            item = candidates[0]
            self._settle_receipt(item[0], item[1], payload)
        with self._lock:
            for key, watch in list(self._children.items()):
                if ((watch.parent_session_id == parent_session_id or
                     (len(candidates) == 1 and watch.receipt is candidates[0][0]))
                        and (watch.child_session_id == child_session_id or
                             (len(candidates) == 1 and watch.receipt is candidates[0][0]))):
                    self._children.pop(key, None)
        self._stop_scheduler_if_idle()

    def _settle_receipt(self, row, observed_ms, payload):
        # Core can unregister a child before its abandoned worker has actually
        # finished. Neither list absence nor a stop-hook duration alone suffices.
        try:
            sid = row['sid']
            ms = payload.get('duration_ms')
            status = payload.get('child_status')
            if status not in ('completed', 'failed') or type(ms) is not int or ms <= 0:
                raise ValueError('ambiguous stop')
            native = _native_record(self.home, sid)
            cached = _cached_spec(sid)
            if (not cached or cached['route'].backend != row['backend'] or native['outcome'] != status
                    or native['run_origin'] != ('spawn' if row['runs'] == 1 else 'continue')
                    or native['session_id'] != payload['child_session_id'] or cached['session_id'] != native['session_id']
                    or row['owner'] not in native['owners'] or cr.digest(native['goal']) != row['goal']
                    or _native_generation(native) == row['native_run']):
                raise ValueError('native completion not established')
            route = _native_route(cached['route']) if row['backend'] in cr.ROUTED else None
            if row['runs'] > 1 and route != row['native_route']:
                raise ValueError('route changed')
            # Core rounds the genuine monotonic duration to centiseconds, then
            # truncates it to ms. Round outward, never refund those lost fractions.
            self.receipts.move(row, 'running', 'closed', consumed_ms=row['consumed_ms'] + max(ms + 6, observed_ms),
                               session=native['session_id'], native_route=route, native_run=_native_generation(native))
        except Exception:
            try:
                self.receipts.move(row, 'running', 'void')
            except Exception:
                pass  # running/unknown can never be claimed

    def _stop_scheduler_if_idle(self) -> None:
        with self._lock:
            if self._children or self._pending_dispatches or self._scheduler is None:
                return
            scheduler, self._scheduler = self._scheduler, None
        try:
            scheduler.stop()
        except Exception:
            logger.debug("idle native watchdog scheduler shutdown failed", exc_info=True)

    def _ensure_scheduler(self, context: contextvars.Context) -> None:
        with self._lock:
            if self._closed or self._scheduler is not None:
                return
            try:
                scheduler_context = context.copy()
                # A long-lived scheduler must not retain the dispatch binding
                # (and its whole parent agent) after the last child finishes.
                scheduler_context.run(_ACTIVE_DISPATCH.set, None)
                scheduler = self.scheduler_factory(self.poll_once, self.poll_interval, scheduler_context)
                self._scheduler = scheduler
                scheduler.start()
            except Exception:
                self._scheduler = None
                logger.debug("native watchdog scheduler could not start", exc_info=True)

    def _context_is_owned(self, watch: _ChildWatch) -> bool:
        try:
            if not self._same_home() or self.get_active_parent() is not watch.parent_agent:
                return False
            # The exact captured parent object/profile is authority. Its durable
            # session ID may legitimately rotate on compression; native list/stop
            # still verifies ownership of its spawn tree at the action boundary.
            return _safe_identifier(getattr(watch.parent_agent, "session_id", None)) is not None
        except Exception:
            return False

    def _call_control(self, watch: _ChildWatch, action: str) -> Any:
        """Invoke only the native owned control action in the captured profile context."""
        context = watch.control_context.copy()

        def invoke() -> Any:
            token = _ACTIVE_DISPATCH.set(None)
            try:
                if not self._context_is_owned(watch):
                    raise RuntimeError("native watchdog owner/profile binding changed")
                if action == "list":
                    return self.delegate_task(action="list", parent_agent=watch.parent_agent)
                if action == "stop":
                    return self.delegate_task(
                        action="stop", subagent_id=watch.subagent_id,
                        parent_agent=watch.parent_agent,
                    )
                raise ValueError("unsupported native delegate control action")
            finally:
                _ACTIVE_DISPATCH.reset(token)

        return context.run(invoke)

    def poll_once(self) -> None:
        """Poll each exact parent through native list; never read Hermes private registries."""
        with self._lock:
            if self._closed:
                return
            watches = list(self._children.values())
        groups: dict[int, tuple[Any, list[_ChildWatch]]] = {}
        for watch in watches:
            identity = id(watch.parent_agent)
            if identity not in groups:
                groups[identity] = (watch.parent_agent, [])
            groups[identity][1].append(watch)

        for _identity, (_parent, group) in groups.items():
            if not group:
                continue
            try:
                owned = _parse_owned_list(self._call_control(group[0], "list"))
            except Exception:
                owned = None
            if owned is None:
                continue
            try:
                now = float(self.monotonic())
                if not math.isfinite(now):
                    continue
            except (TypeError, ValueError, OverflowError):
                continue
            for watch in group:
                should_attempt = False
                with self._lock:
                    if self._closed or self._children.get(watch.key) is not watch:
                        continue
                    entry = owned.get(watch.subagent_id)
                    if entry is None:
                        if watch.registered:
                            self._children.pop(watch.key, None)
                        # Not yet registered means the native child may still be queued.
                        continue
                    watch.registered = True
                    item = self._settling.get(watch.subagent_id)
                    running = entry.get('running_seconds')
                    if (item and item[0] is watch.receipt and entry['status'] == 'running'
                            and _valid_nonnegative_number(running)):
                        item[1] = max(item[1], math.ceil(min(2**53, running) * 1000))
                    if watch.deadline is None and entry.get("status") != "queued":
                        running = entry.get("running_seconds")
                        if _valid_nonnegative_number(running):
                            watch.first_running_seconds = running
                            watch.deadline = _deadline_after_observation(
                                now, watch.total_seconds, running,
                            )
                    should_attempt = (
                        entry.get("status") == "running"
                        and watch.deadline is not None
                        and now >= watch.deadline
                        and not watch.stop_attempted
                    )
                if should_attempt:
                    self._attempt_timeout_stop(watch)
        self._stop_scheduler_if_idle()

    def _attempt_timeout_stop(self, watch: _ChildWatch) -> None:
        """Re-list immediately before stop, then report only request acceptance."""
        with self._lock:
            if (self._closed or self._children.get(watch.key) is not watch
                    or watch.stop_attempted or watch.deadline is None):
                return
        try:
            latest = _parse_owned_list(self._call_control(watch, "list"))
        except Exception:
            latest = None
        if latest is None:
            return
        current = latest.get(watch.subagent_id)
        if current is None:
            with self._lock:
                if self._children.get(watch.key) is watch and watch.registered:
                    self._children.pop(watch.key, None)
            return
        if current.get("status") != "running":
            return

        with self._control_lock:
            with self._lock:
                if (self._closed or self._children.get(watch.key) is not watch
                        or watch.stop_attempted or watch.deadline is None):
                    return
                try:
                    now = float(self.monotonic())
                except (TypeError, ValueError, OverflowError):
                    return
                if not math.isfinite(now) or now < watch.deadline:
                    return
                # A response loss/race must not cause repeated interrupt requests.
                watch.stop_attempted = True
                item = self._settling.get(watch.subagent_id)
                if item and item[0] is watch.receipt:
                    item[1] = max(item[1], math.ceil(min(2**53, watch.total_seconds) * 1000))
            try:
                response = self._call_control(watch, "stop")
                outcome = self._stop_request_outcome(response, watch.subagent_id)
            except Exception:
                outcome = "unknown"
            with self._lock:
                if self._children.get(watch.key) is watch:
                    watch.stop_outcome = outcome
            self._write_evidence({
                "parent_session_id": watch.parent_session_id,
                "child_session_id": watch.child_session_id,
                "child_subagent_id": watch.subagent_id,
                "total_seconds": watch.total_seconds,
                "running_seconds": watch.first_running_seconds,
                "request_outcome": outcome,
            })

    @staticmethod
    def _stop_request_outcome(response: Any, subagent_id: str) -> str:
        payload = _response_dict(response)
        if (payload and "error" not in payload and payload.get("action") == "stop"
                and payload.get("subagent_id") == subagent_id
                and payload.get("status") == "interrupt_requested"):
            return "accepted"
        if payload is not None and "error" in payload:
            return "rejected"
        return "unknown"

    def _evidence_path(self) -> Path:
        if self.home.is_symlink() or self.home.resolve(strict=True) != self.home:
            raise ValueError("unsafe profile home")
        current = self.home
        for part in ("plugin-data", "model-router"):
            parent = current
            current = parent / part
            try:
                current.mkdir(mode=0o700)
            except FileExistsError:
                pass
            if current.is_symlink():
                raise ValueError("unsafe evidence directory")
            resolved = current.resolve(strict=True)
            if os.path.normcase(str(resolved.parent)) != os.path.normcase(str(parent.resolve(strict=True))):
                raise ValueError("evidence directory escaped profile home")
            current = resolved
        path = current / EVIDENCE_NAME
        if path.is_symlink():
            raise ValueError("unsafe evidence file")
        if path.exists():
            resolved = path.resolve(strict=True)
            if os.path.normcase(str(resolved.parent)) != os.path.normcase(str(current)):
                raise ValueError("evidence file escaped profile home")
        return path

    def _clean_evidence(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, Mapping):
            return None
        parent_session_id = _safe_identifier(value.get("parent_session_id"))
        child_session_id = _safe_identifier(value.get("child_session_id"))
        subagent_id = _safe_identifier(value.get("child_subagent_id"))
        total = value.get("total_seconds")
        running = value.get("running_seconds")
        outcome = value.get("request_outcome")
        if (parent_session_id is None or child_session_id is None or subagent_id is None
                or not _valid_nonnegative_number(total)
                or (running is not None and not _valid_nonnegative_number(running))
                or not isinstance(outcome, str)
                or outcome not in {"accepted", "rejected", "unknown"}):
            return None
        try:
            timestamp = float(self.wall_clock())
            if not math.isfinite(timestamp):
                timestamp = 0.0
        except (TypeError, ValueError, OverflowError):
            timestamp = 0.0
        return {
            "schema": 1,
            "kind": "native_total_timeout_stop",
            "timestamp": timestamp,
            "parent_session_id": parent_session_id,
            "child_session_id": child_session_id,
            "child_subagent_id": subagent_id,
            "total_seconds": total,
            "running_seconds": running,
            "request_outcome": outcome,
        }

    def _write_evidence(self, value: Mapping[str, Any]) -> bool:
        """Atomically retain a bounded, prompt-free private JSONL timeout record."""
        row = self._clean_evidence(value)
        if row is None:
            return False
        with self._evidence_lock:
            temporary: Path | None = None
            try:
                path = self._evidence_path()
                rows: list[dict[str, Any]] = []
                if path.exists():
                    with path.open("rb") as stream:
                        raw = stream.read(MAX_EVIDENCE_BYTES + 1)
                    if len(raw) <= MAX_EVIDENCE_BYTES:
                        for line in raw.decode("utf-8", errors="strict").splitlines():
                            try:
                                prior = json.loads(line)
                            except (ValueError, json.JSONDecodeError):
                                continue
                            cleaned = self._clean_evidence(prior)
                            if (cleaned is not None and type(prior.get("schema")) is int
                                    and prior.get("schema") == 1
                                    and prior.get("kind") == "native_total_timeout_stop"):
                                # Preserve the original timestamp instead of restamping history.
                                cleaned["timestamp"] = prior.get("timestamp", cleaned["timestamp"])
                                if _valid_nonnegative_number(cleaned["timestamp"]):
                                    rows.append(cleaned)
                rows.append(row)
                encoded_rows: list[bytes] = []
                for item in rows[-MAX_EVIDENCE_RECORDS:]:
                    encoded_rows.append((json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
                while encoded_rows and sum(map(len, encoded_rows)) > MAX_EVIDENCE_BYTES:
                    encoded_rows.pop(0)
                content = b"".join(encoded_rows)
                temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.chmod(temporary, 0o600)
                except OSError:
                    pass
                if path.is_symlink():
                    raise ValueError("unsafe evidence file")
                os.replace(temporary, path)
                temporary = None
                return True
            except Exception:
                logger.debug("native watchdog timeout evidence could not be stored", exc_info=True)
                return False
            finally:
                if temporary is not None:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass

    def close(self) -> None:
        """Stop this plugin's monitor and release its references; never stop children."""
        with self._control_lock:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
                scheduler = self._scheduler
                self._scheduler = None
                self._children.clear()
                self._settling.clear()
            if scheduler is not None:
                try:
                    scheduler.stop()
                except Exception:
                    logger.debug("native watchdog scheduler shutdown failed", exc_info=True)


def register_native_watchdog(
    ctx: Any,
    home: str | Path,
    *,
    read_timeouts_fn: Callable[[Path], Mapping[str, Any]] | None = None,
    get_hermes_home_fn: Callable[[], Any] | None = None,
    get_active_parent_fn: Callable[[], Any] | None = None,
    delegate_task_fn: Callable[..., Any] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    wall_clock: Callable[[], float] = time.time,
    scheduler_factory: Callable[[Callable[[], None], float, contextvars.Context], Any] | None = None,
) -> NativeWatchdog | None:
    """Register a dormant profile-local observer; snapshot limits on each spawn.

    A zero policy starts no watcher. Keeping the observer registered lets later
    UI saves affect NEW children without changing existing budgets or needing
    a process restart. This function never edits Hermes config.yaml.
    """
    try:
        profile_home = _canonical_home(home)
        reader = read_timeouts_fn or _read_timeouts
        try:
            settings = reader(profile_home)
            total_seconds = settings.get("delegate_total_seconds") if isinstance(settings, Mapping) else 0
            if not _valid_nonnegative_number(total_seconds):
                total_seconds = 0
        except Exception:
            total_seconds = 0
            logger.warning("native total-runtime settings unavailable at registration; they will be checked on spawn")
        watchdog = NativeWatchdog(
            profile_home,
            total_seconds,
            get_hermes_home=get_hermes_home_fn or _get_hermes_home,
            get_active_parent=get_active_parent_fn or _get_active_parent,
            delegate_task=delegate_task_fn or _delegate_task,
            monotonic=monotonic,
            wall_clock=wall_clock,
            scheduler_factory=scheduler_factory,
            read_timeouts_fn=reader,
        )
    except Exception:
        # An unavailable settings module or malformed profile must not mutate
        # native config or alter real delegate_task execution.
        logger.debug("native total watchdog is unavailable for this profile", exc_info=True)
        return None

    registrations: list[Any] = []
    try:
        registrations.append(ctx.register_middleware("tool_execution", watchdog.middleware))
        registrations.append(ctx.register_hook("subagent_start", watchdog.on_subagent_start))
        registrations.append(ctx.register_hook("subagent_stop", watchdog.on_subagent_stop))
        registrations.append(ctx.on_unload(watchdog.close))
    except Exception:
        watchdog.close()
        for registration in reversed(registrations):
            dispose = getattr(registration, "dispose", None)
            if callable(dispose):
                try:
                    dispose()
                except Exception:
                    pass
        return None
    return watchdog
