"""Hermes 0.23.6 moved registry, spawn and config; the two registries must never mix."""
import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

from model_router import advise_guard as ag
from model_router import native_watchdog as watchdog
from model_router.execution_roster import ExecutionRoster


MODULES = {
    'registry': ('agent.subagents.registry', 'tools.delegate_tool_registry'),
    'spawn': ('agent.subagents.spawn', 'tools.delegate_tool'),
    'config': ('agent.subagents.config', 'tools.delegate_tool_config'),
}
MARKED = 'Advisor consultation 0123456789ab. Read only.'


def module(monkeypatch, name, **attrs):
    host = ModuleType(name)
    vars(host).update(attrs)
    monkeypatch.setitem(sys.modules, name, host)
    return host


@pytest.fixture(params=['modern', 'both', 'legacy'])
def generation(monkeypatch, request):
    layout = request.param
    if layout == 'legacy':
        # The entire package, not just its leaf, is absent on older hosts.
        monkeypatch.setitem(sys.modules, 'agent.subagents', None)

    def expose(kind, **attrs):
        new, old = MODULES[kind]
        if layout == 'legacy':
            monkeypatch.delitem(sys.modules, new, raising=False)
            return module(monkeypatch, old, **attrs)
        if layout == 'both':
            module(monkeypatch, old)  # present but not authoritative
        else:
            monkeypatch.setitem(sys.modules, old, None)
        return module(monkeypatch, new, **attrs)
    return expose


@pytest.fixture
def guard(tmp_path):
    return ag.AdviseGuard(tmp_path, get_active_parent=lambda: None, dispatch_backend=lambda _: '',
                          resolve_route=lambda: {}, run_delegation=lambda *args: None)


def check_continue(guard, sid):
    return guard.pre_tool_call('delegate_task', {'action': 'continue', 'subagent_id': sid}, session_id='parent')


def test_continue_and_roster_use_same_host_attribution(generation, guard, tmp_path):
    records = {'advisor': {'goal': MARKED, 'delegation_id': 'advisor-unit'},
               'ordinary': {'goal': 'Check the build', 'delegation_id': 'other-unit'}}
    generation('registry', get_subagent_attribution=records.get)
    # No local binding: the native record must distinguish both kinds even after reload or expiry.
    assert check_continue(guard, 'ordinary') is None
    assert check_continue(guard, 'advisor')['action'] == 'block'
    assert check_continue(guard, 'unknown') is None  # successful lookup, no record
    roster = ExecutionRoster(None, tmp_path)
    assert roster._advisor_lookup([('advisor', 'row-1'), ('ordinary', 'row-2')]) == {
        'row-1': ('advisor', 'advisor-unit')}


def test_watchdog_and_advisor_dispatch_use_host_entrypoints(generation, monkeypatch):
    from hermes_cli import middleware

    generation('spawn', delegate_task=lambda **kwargs: kwargs)
    generation('config', _load_config=lambda: {'backend': 'model-router-auto'})
    parent = SimpleNamespace(session_id='parent')
    assert watchdog._dispatch_backend(parent) == 'model-router-auto'
    assert watchdog._delegate_task(action='list', parent_agent=parent) == {'action': 'list', 'parent_agent': parent}

    def chain(name, args, terminal, **context):
        assert name == 'delegate_task' and context['session_id'] == 'parent'
        return terminal(args)
    monkeypatch.setattr(middleware, 'run_tool_execution_middleware', chain)
    request = {'tasks': [{'goal': MARKED}]}
    assert ag._run_delegation(request, parent, {}) == {**request, 'parent_agent': parent, 'background': False}


def test_installed_host_registry_and_native_list(guard):
    # Read-only native control action: no middleware substitution, model request or child spawn.
    assert check_continue(guard, 'compat-no-such-child') is None
    reply = json.loads(watchdog._delegate_task(action='list', parent_agent=SimpleNamespace(session_id='compat-owner')))
    assert reply['action'] == 'list' and reply['subagents'] == []


@pytest.mark.parametrize('failure', ['both_missing', 'modern_dependency', 'missing_symbol', 'lookup_error'])
def test_unreadable_registry_never_authorizes_continuation(failure, guard, monkeypatch, tmp_path):
    new, old = MODULES['registry']
    stale_reads = []
    module(monkeypatch, old, get_subagent_attribution=stale_reads.append)
    if failure == 'both_missing':
        monkeypatch.setitem(sys.modules, old, None)
        monkeypatch.setitem(sys.modules, new, None)
    elif failure == 'modern_dependency':
        class BrokenImport:
            def find_spec(self, fullname, path, target=None):
                if fullname == new:
                    raise ModuleNotFoundError('broken native dependency', name='tools.registry')
        # Make finding the leaf independent of the installed host generation.
        module(monkeypatch, 'agent.subagents', __path__=[])
        monkeypatch.delitem(sys.modules, new, raising=False)
        monkeypatch.setattr(sys, 'meta_path', [BrokenImport(), *sys.meta_path])
    elif failure == 'missing_symbol':
        module(monkeypatch, new)
    else:
        def broken_lookup(sid):
            raise RuntimeError('unavailable')
        module(monkeypatch, new, get_subagent_attribution=broken_lookup)
    # The local binding is absent: silently treating the failure as 'not an advisor' is unsafe.
    assert check_continue(guard, 'unbound-advisor')['action'] == 'block'
    assert ExecutionRoster(None, tmp_path)._advisor_lookup([('unbound-advisor', 'row')]) == {}
    assert stale_reads == []
