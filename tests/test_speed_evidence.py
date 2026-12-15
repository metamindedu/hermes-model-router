"""Exercise installed native middleware and SDK serialization without inference."""
import argparse
import importlib
import json
import shutil
from types import SimpleNamespace

import httpx
import pytest
from openai import OpenAI

from model_router import speed_evidence
from tests import test_fast_native_integration as native_fixture
from tests.test_fast_native_integration import native_plugin, _spawn_through_native_middleware


def test_native_execution_attempts_and_durable_readback(native_plugin, capsys):
    from agent.subagent_lifecycle import bind_subagent_parent
    from hermes_cli.middleware import apply_llm_request_middleware, run_llm_execution_middleware

    runtime = native_plugin
    parent = SimpleNamespace(session_id='owner-session', service_tier='ultrafast')
    _spawn_through_native_middleware(runtime, parent, child_session='child-session', subagent_id='sa-exact')
    child = SimpleNamespace(session_id='child-session', _parent_session_id='owner-session',
                            _subagent_id='sa-exact', platform='subagent', service_tier=None,
                            api_mode='codex_responses')
    wire = []

    def transport(request):
        data = json.loads(request.content)
        wire.append(data)
        result = {'id': 'resp_fixture', 'object': 'response', 'model': data['model'], 'output': []}
        if data['model'] == 'gpt-6.2-sol':
            result['service_tier'] = 'default'  # A counterexample to assuming the requested tier was served.
        return httpx.Response(200, json=result)

    def attempt(model, fallback, provider='openai-codex', *, fail=False):
        child.model, child.provider = model, provider
        child.base_url = 'https://chatgpt.com/backend-api/codex' if provider == 'openai-codex' else 'https://relay.example.test/v1'
        child._fallback_activated = fallback
        # Hermes can reuse the logical API request ID for retries, including fallback.
        ctx = dict(session_id=child.session_id, turn_id='turn', api_request_id='turn:api:1', model=model, provider=provider,
                   base_url=child.base_url, api_mode=child.api_mode)
        request = {'model': model, 'input': 'private-request-fixture', 'extra_body': {'service_tier': 'priority'}}
        with bind_subagent_parent(child):
            patched = apply_llm_request_middleware(request, **ctx)
            with OpenAI(base_url=child.base_url, api_key='fixture-only', max_retries=0,
                        http_client=httpx.Client(transport=httpx.MockTransport(transport))) as sdk:
                def send(payload):
                    if fail:
                        raise ValueError('private-error-fixture')
                    # Our seams stop at the genuine SDK HTTP serialization boundary.
                    return sdk.responses.create(**payload)
                return run_llm_execution_middleware(patched.payload, send, middleware_trace=patched.trace, **ctx)

    with pytest.raises(ValueError, match='private-error-fixture'):
        attempt('gpt-6.2-sol', False, fail=True)
    attempt('gpt-6.2-sol', False)
    attempt('gpt-6.3-astra', True)
    attempt('other-model', True, 'custom-relay')
    assert [event.get('service_tier') for event in wire] == ['ultrafast', None, None]

    rows = list(reversed(speed_evidence.recent(runtime.home, {'child_session_id': child.session_id})['rows']))
    assert len(rows) == 4
    assert [row['api_request_id'] for row in rows] == ['turn:api:1'] * 4
    assert [row['turn_id'] for row in rows] == ['turn'] * 4
    assert [row['attempt_sequence'] for row in rows] == [1, 2, 3, 4]
    assert [row['parent_speed_mode'] for row in rows] == ['ultrafast'] * 4
    assert [row['requested_service_tier'] for row in rows] == ['ultrafast', 'ultrafast', None, None]
    assert [row['request_tier_field'] for row in rows] == ['service_tier', 'service_tier', 'omitted', 'omitted']
    assert [row['provider_served_tier'] for row in rows] == [None, 'default', None, None]
    assert [row['served_tier_status'] for row in rows] == ['unavailable', 'reported_different', 'unavailable', 'unavailable']
    assert [row['request_reason'] for row in rows] == [None, None, 'native_tier_unsupported', 'route_not_eligible']
    assert [row['fallback_activated'] for row in rows] == [False, False, True, True]
    assert [row['outcome'] for row in rows] == ['error', 'returned', 'returned', 'returned']
    assert all(row['subagent_id'] == 'sa-exact' for row in rows)
    assert child.service_tier is None and not hasattr(child, 'request_overrides')
    db = runtime.home / 'plugin-data/model-router/subagent-speed-v1.sqlite3'
    assert b'private-' not in db.read_bytes()
    assert speed_evidence.recent(runtime.home, {'child_session_id': 'other-session'})['rows'] == []
    # Drive the actual native registration's parser and handler against the
    # same persisted records, rather than calling a stand-in CLI function.
    cli = runtime.manager._cli_commands['model-router']
    parser = argparse.ArgumentParser()
    cli['setup_fn'](parser)
    args = parser.parse_args(['speed-evidence', '--body', '{"limit":2,"child_session_id":"child-session"}'])
    assert cli['handler_fn'](args) == 0
    line = next(line for line in capsys.readouterr().out.splitlines() if line.startswith('MODEL_ROUTER_JSON:'))
    assert json.loads(line.removeprefix('MODEL_ROUTER_JSON:'))['rows'] == list(reversed(rows[-2:]))


def test_observer_does_not_change_request_result_or_ownership(native_plugin, monkeypatch):
    from agent.subagent_lifecycle import bind_subagent_parent
    from hermes_cli.middleware import apply_llm_request_middleware, run_llm_execution_middleware

    runtime = native_plugin
    parent = SimpleNamespace(session_id='parent', service_tier='ultrafast')
    _spawn_through_native_middleware(runtime, parent, child_session='child', subagent_id='sa-child')
    agent = SimpleNamespace(session_id='child', _parent_session_id='parent', _subagent_id='sa-child',
                            platform='subagent', model='gpt-6.2-sol', provider='openai-codex',
                            base_url='https://chatgpt.com/backend-api/codex', api_mode='codex_responses')
    ctx = dict(session_id='child', api_request_id='turn:api:2', model=agent.model,
               provider=agent.provider, base_url=agent.base_url, api_mode=agent.api_mode)
    result = SimpleNamespace(service_tier='ultrafast')
    actual_calls = []

    def send(req):
        actual_calls.append(req)
        return result

    with bind_subagent_parent(agent):
        patched = apply_llm_request_middleware({'model': agent.model}, **ctx)
        request = {**patched.payload, 'extra_body': {'service_tier': 'default'}}
        assert run_llm_execution_middleware(request, send, middleware_trace=patched.trace, **ctx) is result
        assert actual_calls == [request]
        row, = speed_evidence.recent(runtime.home, {})['rows']
        assert row['plugin_tier'] == 'ultrafast'
        assert row['requested_service_tier'] == 'default'
        assert row['request_reason'] == 'request_tier_changed'
        assert row['provider_served_tier'] == 'ultrafast'
        run_llm_execution_middleware(request, send, middleware_trace=patched.trace, **{**ctx, 'session_id': 'sibling'})
        run_llm_execution_middleware(request, send, aux_task='title', middleware_trace=patched.trace, **ctx)
        assert speed_evidence.recent(runtime.home, {})['rows'] == [row]
        target = importlib.import_module(f'{runtime.fast.__package__}.speed_evidence')
        monkeypatch.setattr(target, 'record', lambda *a: (_ for _ in ()).throw(OSError('fixture')))
        assert run_llm_execution_middleware(request, send, middleware_trace=patched.trace, **ctx) is result
        assert len(actual_calls) == 4


@pytest.mark.parametrize('reported', ['ultrafast', None])
def test_current_native_streaming_boundary_captures_only_terminal_tier(native_plugin, reported):
    from agent.codex_runtime import _consume_codex_event_stream
    from agent.subagent_lifecycle import bind_subagent_parent
    from agent.transports.codex import ResponsesApiTransport
    from agent.turn_api_call import perform_api_call
    from hermes_cli.middleware import apply_llm_request_middleware

    runtime = native_plugin
    parent = SimpleNamespace(session_id='parent', service_tier='ultrafast')
    _spawn_through_native_middleware(runtime, parent, child_session='stream-child', subagent_id='sa-stream')
    child = SimpleNamespace(session_id='stream-child', platform='subagent', _parent_session_id='parent',
                            _subagent_id='sa-stream', model='gpt-6.2-sol', provider='openai-codex',
                            base_url='https://chatgpt.com/backend-api/codex', api_mode='codex_responses',
                            _has_stream_consumers=lambda: True, _has_pending_redirect=lambda: False,
                            _is_codex_backend=lambda: True, _get_transport=ResponsesApiTransport)
    calls = []

    def stream(request, *, on_first_delta):
        calls.append(request['service_tier'])
        payload = {'id': 'stream-response', 'status': 'completed'}
        if reported is not None:
            payload['service_tier'] = reported
        return _consume_codex_event_stream(iter([
            {'type': 'response.completed', 'response': payload},
        ]), model=request['model'])

    child._interruptible_streaming_api_call = stream
    with bind_subagent_parent(child):
        request = {'model': child.model, 'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': 'fixture'}]}],
                   'instructions': 'fixture instructions'}
        patched = apply_llm_request_middleware(request, session_id=child.session_id,
            model=child.model, provider=child.provider, base_url=child.base_url, api_mode=child.api_mode)
        result = perform_api_call(child, api_kwargs=patched.payload, _original_api_kwargs=patched.original_payload,
            _llm_middleware_trace=patched.trace, _moa_prepared_request=None, _retry=None, thinking_spinner=None,
            retry_count=0, api_call_count=1, api_request_id='turn:api:1', effective_task_id='stream-task',
            turn_id='turn', interrupted=False)
    row, = speed_evidence.recent(runtime.home, {})['rows']
    assert calls == ['ultrafast'] and result.response.service_tier == reported
    assert row['requested_service_tier'] == 'ultrafast' and row['provider_served_tier'] == reported
    assert row['served_tier_status'] == ('matched' if reported else 'unavailable')


@pytest.mark.parametrize('damage', ['missing', 'syntax-error'])
def test_optional_observer_failure_does_not_block_native_registration(tmp_path, request, monkeypatch, damage):
    from agent.delegation_registry import get_provider
    from agent.subagent_lifecycle import bind_subagent_parent
    from hermes_cli.middleware import apply_llm_request_middleware, run_llm_execution_middleware

    root = tmp_path / 'fixture-plugin'
    shutil.copytree(native_fixture.REPO, root, ignore=shutil.ignore_patterns('.git', '__pycache__', '.pytest_cache'))
    helper = root / 'model_router/speed_evidence.py'
    if damage == 'missing':
        helper.unlink()
    else:
        helper.write_text('def invalid syntax', encoding='utf-8')
    monkeypatch.setattr(native_fixture, 'REPO', root)
    runtime = request.getfixturevalue('native_plugin')
    assert not runtime.manager._middleware.get('llm_execution')
    for name in ('model-router', 'model-router-profiles', 'model-router-auto'):
        provider = get_provider(name)
        assert provider is not None and provider.__class__.__module__.startswith(runtime.fast.__package__)

    parent = SimpleNamespace(session_id='parent', service_tier='ultrafast')
    _spawn_through_native_middleware(runtime, parent, child_session='child', subagent_id='sa-child')
    child = SimpleNamespace(session_id='child', _parent_session_id='parent', _subagent_id='sa-child',
                            platform='subagent', model='gpt-6.2-sol', provider='openai-codex',
                            base_url='https://chatgpt.com/backend-api/codex', api_mode='codex_responses')
    context = {name: getattr(child, name) for name in ('session_id', 'model', 'provider', 'base_url', 'api_mode')}
    sent = []
    answer = object()
    with bind_subagent_parent(child):
        patched = apply_llm_request_middleware({'model': child.model}, **context)
        assert run_llm_execution_middleware(patched.payload, lambda kwargs: sent.append(kwargs) or answer,
            api_request_id='turn:api:1', middleware_trace=patched.trace, **context) is answer
    assert sent == [{'model': 'gpt-6.2-sol', 'service_tier': 'ultrafast'}]
    assert speed_evidence.recent(runtime.home, {})['rows'] == []


def test_profile_local_reader_has_no_write_on_absent_db(tmp_path, monkeypatch):
    home = tmp_path.resolve()
    assert speed_evidence.recent(home, {})['rows'] == []
    assert not list(home.iterdir())
    monkeypatch.setattr(speed_evidence, 'MAX_ATTEMPTS', 2)
    for i in range(3):
        speed_evidence.record(home, {'child_session_id': 'child', 'api_request_id': f'attempt-{i}', 'outcome': 'returned'})
    assert [row['api_request_id'] for row in speed_evidence.recent(home, {})['rows']] == ['attempt-2', 'attempt-1']
    for body in ({'profile': 'other'}, {'limit': True}, {'limit': 101}, {'child_session_id': '../other'}):
        with pytest.raises(ValueError):
            speed_evidence.recent(home, body)


@pytest.mark.parametrize('mode,now,expiry,reason', [
    ('normal', 200, None, 'parent_normal'),
    ('cold', 200, 200, 'parent_window_expired'),
    ('auto', float('nan'), 200, 'clock_unavailable'),
])
def test_decision_reports_why_even_when_no_tier_was_added(mode, now, expiry, reason):
    from model_router.fast_inheritance import _fast_decision

    snapshot = {'schema': 1, 'profile': 'example', 'origin_session_id': 'parent',
                'parent_session_id': 'parent', 'mode': mode, 'expires_at': expiry}
    request = {'model': 'gpt-6.2-sol', 'service_tier': 'priority',
               'extra_body': {'speed': 'fast', 'keep': True}}

    def never_resolve(**kwargs):
        pytest.fail('normal, expired, or unverifiable parent must not invoke the resolver')

    actual, why = _fast_decision(request, snapshot, model='gpt-6.2-sol', provider='openai-codex',
                                 base_url='https://chatgpt.com/backend-api/codex', api_mode='codex_responses',
                                 wall_clock=lambda: now, resolver=never_resolve)
    assert why == reason
    assert actual == {'model': 'gpt-6.2-sol', 'extra_body': {'keep': True}}
    assert request['extra_body']['speed'] == 'fast'
