"""Offline integration through real Core build/claim/transcript/run/stop paths.

Only AIAgent's model-facing object and credential resolution are substituted.
No live profile, provider request, plugin install or activation is exercised.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from model_router import native_delegation as nd, native_watchdog as nw
from test_native_delegation import Service
from test_native_watchdog import ManualScheduler


class ScriptedAgent:
    def __init__(self, owner):
        self.owner = owner
        self.builds = []
        self.turns = []

    def __call__(self, **kw):
        from persistence.conversation.messages import NewMessage
        from persistence.conversation.sessions import NewSession

        child = MagicMock()
        child.session_id = kw.get('session_id') or f'fixture-child-{len(self.builds)}'
        child.model, child.provider = kw.get('model'), kw.get('provider')
        child._parent_session_id = kw.get('parent_session_id')
        child._session_db = child.persistence = kw['session_db']
        child._persist_disabled = False
        child._session_init_model_config = {}
        child._credential_pool = None
        child._cache_ttl = '5m'
        child._delegate_auto_cancelled = None
        child.session_estimated_cost_usd = 0
        child.get_activity_summary.return_value = {
            'api_call_count': 0, 'current_tool': None, 'last_activity_ts': time.time(),
        }
        db = child.persistence

        def run_conversation(user_message, conversation_history=None, **_):
            # The real native registry is running now. Observe it rather than
            # inventing a running_seconds record for continuation accounting.
            self.owner.watchdog.poll_once()
            callback = getattr(self.owner, 'on_running', None)
            if callback is not None:
                self.owner.on_running = None
                callback()
            time.sleep(.025)
            db.sessions.create(NewSession(session_id=child.session_id, source='subagent',
                                          parent_session_id=kw.get('parent_session_id')))
            reply = 'synthetic offline reply'
            for message in ({'role': 'user', 'content': user_message},
                            {'role': 'assistant', 'content': reply}):
                db.messages.append(child.session_id, NewMessage.from_live(message))
            self.turns.append({'session_id': child.session_id, 'message': user_message,
                               'history': conversation_history})
            return {'final_response': reply, 'completed': True, 'api_calls': 0}

        child.run_conversation.side_effect = run_conversation
        child.close.side_effect = db.close
        self.builds.append(kw)
        return child


def _parent(home, session_id='fixture-parent'):
    from persistence_assembly import open_persistence, profile_scope
    from persistence.conversation.sessions import NewSession
    from persistence.core.identity import SessionId

    parent = MagicMock()
    parent.session_id, parent._delegate_depth = session_id, 0
    parent._delegation_backend, parent._subagent_id = 'model-router', None
    parent._interrupt_requested = False
    parent.base_url, parent.api_key, parent.provider = 'https://fixture.invalid/v1', 'no-key-required', 'openai'
    parent.api_mode, parent.model, parent.platform = 'chat_completions', 'fixture-main', 'cli'
    parent.providers_allowed = parent.providers_ignored = parent.providers_order = parent.provider_sort = None
    parent.enabled_toolsets, parent.disabled_toolsets = ['file'], []
    parent._session_db = parent.persistence = open_persistence(profile_scope(home=home))
    parent.persistence.sessions.create(NewSession(session_id=SessionId(session_id), source='cli'))
    parent._active_children, parent._active_children_lock = [], threading.Lock()
    parent._print_fn = parent.tool_progress_callback = parent.thinking_callback = None
    return parent


@pytest.fixture
def core_host(tmp_path, monkeypatch):
    from agent.subagents import config, registry, routes, spawn
    from hermes_cli import plugins
    from hermes_cli.plugins_manifest import parse_manifest_file
    import run_agent
    import httpx

    home = tmp_path.resolve()
    (home / 'config.yaml').write_text('{}', encoding='utf-8')
    monkeypatch.setattr('hermes_constants.get_hermes_home', lambda: home)
    monkeypatch.setattr('hermes_constants.get_default_hermes_root', lambda: home)
    native_config = {'backend': 'model-router', 'max_iterations': 5}
    monkeypatch.setattr(config, '_load_config', lambda: native_config)
    service = Service(home)
    for slot, route in service.config['slots'].items():
        route.update(provider='openai', model='fixture-' + slot)
    monkeypatch.setattr('model_router.service.Service', lambda: service)
    provider = nd.ModelRouterProvider(home, lambda: service)
    monkeypatch.setattr(routes, '_active_provider', lambda cfg: provider)
    monkeypatch.setattr(routes, '_resolve_delegation_credentials', lambda route, parent: {
        'provider': route['provider'], 'model': route['model'], 'base_url': 'https://fixture.invalid/v1',
        'api_key': 'no-key-required', 'api_mode': 'chat_completions',
    })
    monkeypatch.setattr(spawn, '_resolve_child_credential_pool', lambda *args, **kwargs: None)

    def no_network(*args, **kwargs):
        raise AssertionError('provider/network use is forbidden in offline continuation tests')

    monkeypatch.setattr(httpx.Client, 'send', no_network)
    monkeypatch.setattr(httpx.AsyncClient, 'send', no_network)
    saved_recent = dict(registry._recent_subagents)
    saved_active = dict(registry._active_subagents)
    registry._recent_subagents.clear()
    registry._active_subagents.clear()
    host = SimpleNamespace(home=home, service=service, native_config=native_config,
                           parents=[], managers=[], starts=[], limits=[])
    host.parent = _parent(home)
    host.parents.append(host.parent)
    host.model = ScriptedAgent(host)
    monkeypatch.setattr(run_agent, 'AIAgent', host.model)
    root = Path(__file__).resolve().parents[1]
    manifest = parse_manifest_file(root / 'plugin.yaml', root, 'user', '')
    assert manifest is not None

    def register():
        manager = plugins.PluginManager(scope_key=str(home))
        ctx = plugins.PluginContext(manifest, manager)
        host.watchdog = nw.NativeWatchdog(home, 0, scheduler_factory=ManualScheduler)
        ctx.register_middleware('tool_execution', host.watchdog.middleware)
        ctx.register_hook('subagent_start', host.watchdog.on_subagent_start)
        ctx.register_hook('subagent_stop', host.watchdog.on_subagent_stop)
        ctx.on_unload(host.watchdog.close)

        def observe_start(**payload):
            host.starts.append(dict(payload))
            watch = host.watchdog.children.get(payload.get('child_subagent_id'))
            host.limits.append(watch.total_seconds if watch is not None else None)

        ctx.register_hook('subagent_start', observe_start)
        host.manager = manager
        host.managers.append(manager)
        monkeypatch.setattr(plugins, '_delivery_manager', lambda: manager)

    host.register = register
    register()

    def invoke(args, parent=None):
        from agent.subagent_lifecycle import bind_subagent_parent
        from hermes_cli.middleware import run_tool_execution_middleware
        parent = parent or host.parent
        with bind_subagent_parent(parent):
            raw = run_tool_execution_middleware('delegate_task', args, lambda value: spawn.delegate_task(
                **value, parent_agent=parent, background=False), session_id=parent.session_id)
        return json.loads(raw)

    host.invoke = invoke
    yield host
    for manager in host.managers:
        manager.unload('model-router')
    for parent in host.parents:
        parent.persistence.close()
    registry._recent_subagents.clear()
    registry._recent_subagents.update(saved_recent)
    registry._active_subagents.clear()
    registry._active_subagents.update(saved_active)


def _spawn(host):
    result = host.invoke({'tasks': [{'goal': 'synthetic saved original task', 'purpose': 'mechanical'}]})
    assert result.get('results') and result['results'][0]['status'] == 'completed', result
    assert len(host.starts) == 1, result
    return host.starts[0]['child_subagent_id']


@pytest.mark.parametrize('durable', [False, True], ids=['cached-route', 'durable-route'])
def test_real_native_continue_preserves_ids_transcript_and_residual_budget(core_host, monkeypatch, durable):
    from agent.subagents import continuation, registry
    h = core_host
    sid = _spawn(h)
    first_session = h.model.turns[0]['session_id']
    assert h.limits == [7200]
    if durable:
        # A completed receipt is the only plugin state retained. The Core row
        # and transcript remain genuine; drop its in-process resume shortcut.
        registry._recent_subagents.clear()
        h.watchdog.close()
        h.manager.unload('model-router')
        h.parent = _parent(h.home)
        h.parents.append(h.parent)
        h.register()
    claim = continuation._claim
    calls = []

    def observe_claim(*args, **kwargs):
        calls.append((args[0], args[1]))
        return claim(*args, **kwargs)

    monkeypatch.setattr(continuation, '_claim', observe_claim)
    # Changing today's default is not permission to reset an old child's limit.
    h.service.config['slot_timeout_seconds']['code-simple'] = 0
    for text in ('synthetic second turn', 'synthetic third turn'):
        output = h.invoke({'action': 'continue', 'subagent_id': sid, 'message': text})
        assert output.get('results') and output['results'][0]['status'] == 'completed', output
    assert len(calls) == 2 and all(child_id == sid and parent is h.parent for child_id, parent in calls)
    assert [p['child_subagent_id'] for p in h.starts] == [sid] * 3
    assert [p['child_session_id'] for p in h.starts] == [first_session] * 3
    assert [turn['session_id'] for turn in h.model.turns] == [first_session] * 3
    assert h.model.turns[1]['message'] == 'synthetic second turn'
    assert any(m['role'] == 'assistant' for m in h.model.turns[1]['history'])
    assert all(isinstance(limit, (int, float)) for limit in h.limits), 'a continuation was unmonitored'
    assert 0 < h.limits[2] < h.limits[1] < h.limits[0] == 7200
    assert [b['model'] for b in h.model.builds] == ['fixture-code-simple'] * 3
    assert [b['provider'] for b in h.model.builds] == ['openai'] * 3


def test_real_native_owner_rejection_does_not_consume_the_rightful_child(core_host):
    from agent.subagents import spawn
    h = core_host
    sid = _spawn(h)
    intruder = _parent(h.home, 'fixture-unrelated-parent')
    h.parents.append(intruder)
    args = {'action': 'continue', 'subagent_id': sid, 'message': 'synthetic next turn'}
    refused = h.invoke(args, intruder)
    assert refused.get('error'), refused
    # Core itself remains the ownership authority: no guard was replaced by
    # copying or adopting a registry row to make the plugin happy.
    refused_core = json.loads(spawn.delegate_task(**args, parent_agent=intruder, background=False))
    assert refused_core.get('error') and len(h.model.builds) == 1
    resumed = h.invoke(args)
    assert resumed.get('results') and resumed['results'][0]['status'] == 'completed', resumed
    assert len(h.model.builds) == 2


@pytest.mark.parametrize('change', ['model', 'reasoning', 'routing-off', 'consent-revoked', 'consent-invalid'])
def test_cached_route_is_not_reused_after_model_or_cost_policy_changes(core_host, change):
    h = core_host
    policy = {}
    if change.startswith('consent-'):
        chain = [{'provider': 'openai', 'model': 'fixture-spare'}]
        policy = {'schema': 2, 'fallbacks': {
            slot: {'mode': 'off', 'chain': [], 'consent': None} for slot in nd.BUILTIN_SLOTS}}
        policy['fallbacks']['code-simple'] = {
            'mode': 'custom', 'chain': chain,
            'consent': nd.make_slot_continuation_consent('default', 'code-simple', chain)}
        h.native_config['backends'] = {'model-router': policy}
    sid = _spawn(h)
    if change == 'model':
        h.service.config['slots']['code-simple']['model'] = 'fixture-changed'
    elif change == 'reasoning':
        h.service.config['slots']['code-simple']['reasoning'] = 'none'
    elif change == 'routing-off':
        h.service.config['enabled'] = False
    elif change == 'consent-revoked':
        policy['fallbacks']['code-simple'] = {'mode': 'off', 'chain': [], 'consent': None}
    elif change == 'consent-invalid':
        policy['fallbacks']['code-simple']['consent']['digest'] = '0' * 64
    rejected = h.invoke({'action': 'continue', 'subagent_id': sid, 'message': 'synthetic next turn'})
    assert rejected.get('error'), rejected
    assert len(h.model.builds) == 1


def test_parent_compression_during_run_preserves_native_owned_continuation(core_host):
    from persistence.conversation.lineage import CompressionChild
    from persistence.conversation.messages import NewMessage
    from persistence.core.identity import SessionId
    h = core_host
    original_parent = h.parent.session_id
    tip = 'fixture-parent-compression-tip'

    def rotate_parent():
        # Seed a genuine compression lineage in the isolated store; no LLM
        # compression or replacement of Core ownership predicates is involved.
        h.parent.persistence.lineage.publish_compression_child(
            SessionId(original_parent), CompressionChild(SessionId(tip), 'cli'),
            [NewMessage.from_live({'role': 'user', 'content': 'synthetic parent handoff'})],
            require_compression_lease=False)
        h.parent.session_id = tip

    h.on_running = rotate_parent
    sid = _spawn(h)
    output = h.invoke({'action': 'continue', 'subagent_id': sid, 'message': 'synthetic next turn'})
    assert output.get('results') and output['results'][0]['status'] == 'completed', output
    assert h.starts[-1]['child_subagent_id'] == sid
    assert 0 < h.limits[-1] < 7200
