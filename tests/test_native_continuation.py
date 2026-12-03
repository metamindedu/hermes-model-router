"""Offline boundaries of manual continuation. Core claims/builds are tested separately."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from model_router import continuation_receipts as cr, native_delegation as nd, native_watchdog as nw
from test_native_delegation import Service
from test_native_watchdog import NativeHarness


class Runs(NativeHarness):
    goal = 'private original fixture goal'
    sid = 'sa-0-fixture'

    def __init__(self, home, mp, *, backend='model-router', execution='model', budget=10):
        super().__init__(home, total=budget)
        from agent.subagents import config, routes
        self.cfg = {'backend': backend}
        self.backend = backend
        self.request = {'purpose': 'mechanical'} if execution == 'model' else {'profile': 'target'}
        if backend == 'model-router-auto':
            self.request['execution'] = execution
        self.service = Service(home)
        self.service.config['slot_timeout_seconds']['code-simple'] = budget
        self.record = {}
        self.cached = None
        self.session = 'fixture-session'
        self.route = None
        self.count = 0
        self.creds_key = 'ROTATING-SECRET'
        self.resolve = lambda: routes.resolve_task_routes([{'goal': self.goal, **self.request}], self.cfg, self.parent)[0][0]
        (home/'config.yaml').write_text('{}')
        target = home/'profiles/target'
        target.mkdir(parents=True)
        (target/'config.yaml').write_text('{}')
        self.profile_settings = {'schema': 1, 'profiles': [{'name': 'target', 'description': ''}], 'default': 'target'}
        self.cfg['backends'] = {'model-router-profiles': self.profile_settings}
        self.profile_creds = {'provider': 'profile-p', 'model': 'profile-m', 'base_url': None, 'api_mode': 'text'}
        mp.setattr(routes, '_profile_route', lambda home: routes.TaskRoute(dict(self.profile_creds),
                  {'fallback_providers': []}, 'high', home))
        mp.setattr(routes, '_profile_home', lambda name: home/'profiles'/name)
        mp.setattr(nd, '_origin', lambda home, svc: 'default')
        mp.setattr(nd, '_inventory', lambda svc, name: (target/'config.yaml').exists() and name == 'target')
        mp.setattr('model_router.timeouts.read_timeouts', lambda _: {'delegate_total_seconds': self.total})
        mp.setattr(nw, '_dispatch_backend', lambda parent: self.backend)
        mp.setattr('model_router.service.Service', lambda: self.service)
        mp.setattr(nw, '_native_record', lambda home, sid: dict(self.record) if sid == self.sid else {})
        mp.setattr(nw, '_native_tip', lambda home, sid, previous: self.session if sid == self.sid else previous)
        mp.setattr(nw, '_session_child', lambda home, session: self.sid if session == self.session else None)
        mp.setattr(nw, '_cached_spec', lambda sid: self.cached if sid == self.sid else None)
        mp.setattr(config, '_load_config', lambda: self.cfg)
        provider = {'model-router': nd.ModelRouterProvider, 'model-router-auto': nd.ModelRouterAutoProvider,
                    'model-router-profiles': nd.ModelRouterProfilesProvider}[backend](home, lambda: self.service)
        mp.setattr(routes, '_active_provider', lambda cfg: provider)
        mp.setattr(routes, '_resolve_delegation_credentials', lambda route, parent: {
            'provider': route['provider'], 'model': route['model'], 'api_mode': 'chat', 'base_url': None,
            'api_key': self.creds_key})

    def build(self, new=False):
        if new:
            self.route = self.resolve()
            assert not self.route.error, self.route.error
        self.count += 1
        self.watchdog.on_subagent_start(parent_session_id=self.parent.session_id, child_subagent_id=self.sid,
                                        child_session_id=self.session, child_goal=self.goal)
        self.add_native(self.sid, 0)
        self.watchdog.poll_once()
        return '{"status":"dispatched"}'

    def spawn_routed(self):
        args = {'tasks': [{'goal': self.goal, 'context': 'PRIVATE-CONTEXT', **self.request}]}
        return self.watchdog.middleware(tool_name='delegate_task', args=args, session_id=self.parent.session_id,
                                        next_call=lambda: self.build(True))

    def stop(self, ms, status='completed'):
        self.children.pop(self.sid, None)
        self.cached = dict(route=self.route, session_id=self.session, goal=self.goal, model=self.route.creds['model'])
        self.record = dict(subagent_id=self.sid, session_id=self.session, goal=self.goal, model=self.route.creds['model'],
                           endpoint=['fixture', None], delegation_id='run-'+str(self.count), route_request=dict(self.request),
                           run_started_at=self.count, stopped_at=self.count+10**8, outcome=status, state='completed',
                           owners=[self.parent.session_id], run_origin='spawn' if self.count == 1 else 'continue')
        self.watchdog.on_subagent_stop(parent_session_id=self.parent.session_id, child_session_id=self.session,
                                       child_status=status, duration_ms=ms)

    def again(self, call=None, sid=None):
        args = {'action': 'continue', 'subagent_id': sid or self.sid, 'message': 'PRIVATE-FOLLOWUP'}
        return json.loads(self.watchdog.middleware(tool_name='delegate_task', args=args, session_id=self.parent.session_id,
                                                   next_call=call if call is not None else self.build))

    def denied(self):
        assert 'error' in self.again(lambda: pytest.fail('reached native dispatch'))


@pytest.mark.parametrize('setting', [0, 60])
def test_residual_of_three_runs_stops_exact_id_and_never_resets(tmp_path, monkeypatch, setting):
    h = Runs(tmp_path, monkeypatch)
    h.spawn_routed(); h.stop(1994)
    h.service.config['slot_timeout_seconds']['code-simple'] = setting
    h.creds_key = 'NEW-ROTATING-SECRET'
    assert h.again()['status'] == 'dispatched'
    assert h.watchdog.children[h.sid].total_seconds == pytest.approx(8)
    h.stop(2994)
    assert h.again()['status'] == 'dispatched'
    assert h.watchdog.children[h.sid].total_seconds == pytest.approx(5)
    h.now[0] += 5
    h.watchdog.poll_once()
    assert [(a,s) for a,_,s in h.calls if a == 'stop'] == [('stop',h.sid)]
    h.stop(5000)
    h.denied()
    assert h.watchdog.receipts.lookup(h.sid)['runs'] == 3
    raw = h.watchdog.receipts.path.read_text(encoding='utf-8')
    for secret in (h.creds_key, h.goal, 'PRIVATE-CONTEXT', 'PRIVATE-FOLLOWUP', 'ROTATING-SECRET'):
        assert secret not in raw


@pytest.mark.parametrize('status,ms', [('completed',0), ('timeout',1500), ('interrupted',20), ('unknown',0)])
def test_deferred_or_ambiguous_completion_never_refunds(tmp_path, monkeypatch, status, ms):
    h = Runs(tmp_path, monkeypatch); h.spawn_routed(); h.stop(ms, status)
    assert h.watchdog.receipts.lookup(h.sid)['state'] == 'void'
    h.denied()


@pytest.mark.parametrize('native_error', ['not owned', 'at capacity', 'still stopping'])
def test_unused_native_claim_is_returned_without_spending(tmp_path, monkeypatch, native_error):
    h = Runs(tmp_path, monkeypatch); h.spawn_routed(); h.stop(1200)
    before = h.watchdog.receipts.lookup(h.sid)
    assert h.again(lambda: json.dumps({'error': native_error})) == {'error': native_error}
    after = h.watchdog.receipts.lookup(h.sid)
    assert after['state'] == 'closed' and after['runs'] == before['runs'] and after['consumed_ms'] == before['consumed_ms']
    assert not h.watchdog._pending_dispatches and not h.watchdog.children
    assert h.again()['status'] == 'dispatched'


@pytest.mark.parametrize('case', ['legacy','corrupt','oversized','running','unbound','explicit','backend','native-generation'])
def test_unverifiable_continuation_never_reaches_dispatch(tmp_path, monkeypatch, case):
    h = Runs(tmp_path, monkeypatch); h.request['total_timeout_seconds'] = 10
    h.spawn_routed()
    if case != 'running':
        h.stop(500)
    path = h.watchdog.receipts.path
    if case == 'legacy': path.unlink()
    elif case == 'corrupt': path.write_text('{"schema": 1,"schema":1}')
    elif case == 'oversized': path.write_bytes(b' '*(cr.MAX_STORE_BYTES+1))
    elif case == 'explicit': h.record['route_request']['total_timeout_seconds'] = 600
    elif case == 'backend': h.backend = 'default'
    elif case == 'native-generation': h.record['run_started_at'] += 1
    elif case == 'unbound': h.watchdog.on_subagent_start(parent_session_id=h.parent.session_id,
                            child_subagent_id=h.sid, child_session_id=h.session, child_goal=h.goal)
    h.denied()


@pytest.mark.parametrize('backend,execution', [('model-router','model'), ('model-router-auto','model'),
                          ('model-router-profiles','profile'), ('model-router-auto','profile')])
def test_zero_still_revalidates_right_route_and_can_rotate_native_segment(tmp_path, monkeypatch, backend, execution):
    h = Runs(tmp_path, monkeypatch, backend=backend, execution=execution, budget=0)
    h.spawn_routed(); h.stop(1000)
    assert not h.watchdog.children and h.watchdog._scheduler is None
    h.session = 'native-segment-tip'
    assert h.again()['status'] == 'dispatched'
    h.stop(1200)
    assert h.watchdog.receipts.lookup(h.sid)['session'] == h.session
    if execution == 'profile': h.profile_settings['profiles'].clear()
    else: h.service.config['enabled'] = False
    h.denied()


@pytest.mark.parametrize('change', ['inventory', 'model', 'spare', 'cached'])
def test_profile_resolved_route_not_only_allowlist_name(tmp_path, monkeypatch, change):
    h = Runs(tmp_path, monkeypatch, backend='model-router-auto', execution='profile')
    h.spawn_routed(); h.stop(800)
    if change == 'inventory': (h.home/'profiles/target/config.yaml').unlink()
    elif change == 'model': h.profile_creds.update(model='other')
    elif change == 'cached': h.route.reasoning_effort = 'none'
    else: h.route.routing_cfg['fallback_providers'] = [{'provider':'p','model':'expensive'}]
    h.denied()


def test_custom_definition_change_without_fallback_is_not_a_fresh_grant(tmp_path, monkeypatch):
    h = Runs(tmp_path, monkeypatch)
    definition = dict(id='custom:ab', label='A', description='old purpose')
    h.request['purpose'] = definition['id']
    h.service._load_store = lambda: {'custom_slots':[definition]}
    h.service.config.update(custom_slots=[definition], purpose_slots={'custom:ab':'custom:ab'})
    h.service.config['revision'] = 1
    h.service._store_file_digest = lambda: cr.digest(definition)
    h.service.native_route_config = lambda name, **kw: {**h.service.config, 'custom_store_sha256': cr.digest(definition),
              'custom_definition_refs': {'custom:ab': 'snapshot:' + cr.digest(definition)}}
    h.service.config['slots']['custom:ab'] = dict(provider='p', model='m', reasoning='high')
    h.service.config['slot_timeout_seconds']['custom:ab'] = 10
    h.spawn_routed(); h.stop(500)
    assert h.watchdog.receipts.lookup(h.sid)['state'] == 'closed'
    definition['description'] = 'changed purpose'
    h.denied()


def test_store_cap_and_competing_processes(tmp_path, monkeypatch):
    h = Runs(tmp_path, monkeypatch); h.spawn_routed(); h.stop(1000)
    store = h.watchdog.receipts
    row = store.lookup(h.sid)
    monkeypatch.setattr(cr, 'MAX_RECEIPTS', 1)
    occupied = store.claim(row)
    with pytest.raises(cr.ReceiptError): store.spawn('foreign-id', row, row['owner'], row['session'])
    row = store.move(occupied, 'claimed', 'closed')
    repo = str(Path(__file__).resolve().parents[1])
    code = '''import sys,json
from pathlib import Path
sys.path[:0]=json.loads(sys.argv[2])
sys.path.insert(0,sys.argv[1])
from model_router.continuation_receipts import ReceiptStore,ReceiptError
try:
 ReceiptStore(Path(sys.argv[3])).claim(json.loads(sys.argv[4])); print('claimed')
except ReceiptError: print('refused')'''
    argv = [sys.executable,'-I','-c',code,repo,json.dumps(sys.path),str(tmp_path),json.dumps(row)]
    children = [subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    outputs = [p.communicate(timeout=45) for p in children]
    assert all(p.returncode == 0 for p in children), outputs
    assert sorted(out.strip() for out, _ in outputs) == ['claimed','refused']
    assert store.lookup(h.sid)['state'] == 'claimed'

def test_wrong_sid_cannot_use_identical_goal_or_single_use_dispatch(tmp_path, monkeypatch):
    h = Runs(tmp_path, monkeypatch); h.spawn_routed(); h.stop(750)
    assert 'error' in h.again(lambda: pytest.fail('foreign sid dispatched'), sid='sa-foreign')
    def wrong_start():
        assert not nw.verify_routed_binding(h.home, h.goal, 'code-simple', 10)
        h.watchdog.on_subagent_start(parent_session_id=h.parent.session_id, child_subagent_id='sa-foreign',
                                     child_session_id=h.session, child_goal=h.goal)
        return '{"status":"dispatched"}'
    h.again(wrong_start)
    assert not h.watchdog.children
    h.denied()


def test_receipt_failure_keeps_spawn_monitored_but_does_not_grant_continue(tmp_path, monkeypatch):
    h = Runs(tmp_path, monkeypatch)
    def fail(*args): raise OSError('unavailable')
    monkeypatch.setattr(h.watchdog.receipts, 'spawn', fail)
    assert json.loads(h.spawn_routed()) == {'status':'dispatched'}
    assert h.watchdog.children[h.sid].total_seconds == 10
    h.stop(1000); h.denied()


def test_delayed_completion_after_list_absence_uses_actual_duration(tmp_path, monkeypatch):
    h = Runs(tmp_path, monkeypatch); h.spawn_routed()
    h.add_native(h.sid, 2); h.watchdog.poll_once(); h.children.clear(); h.watchdog.poll_once()
    assert h.watchdog.receipts.lookup(h.sid)['state'] == 'running'
    h.denied()
    h.stop(1200)
    assert h.again()['status'] == 'dispatched'
    assert h.watchdog.children[h.sid].total_seconds == pytest.approx(8)


def test_receipt_integrity_cannot_turn_finite_budget_into_zero(tmp_path, monkeypatch):
    h = Runs(tmp_path, monkeypatch); h.spawn_routed(); h.stop(500)
    path = h.watchdog.receipts.path
    data = json.loads(path.read_bytes()); data['receipts'][h.sid]['budget'] = 0
    path.write_text(json.dumps(data), encoding='utf-8')
    h.denied()


@pytest.mark.parametrize('during_run',[False,True])
def test_native_segment_pair_or_unrelated_session(tmp_path, monkeypatch, during_run):
    h = Runs(tmp_path, monkeypatch); h.spawn_routed()
    if during_run:
        h.session = 'rotated-while-running'
        h.stop(1100)
        assert h.watchdog.receipts.lookup(h.sid)['session'] == h.session
        assert h.again()['status'] == 'dispatched'
    else:
        h.stop(1100)
        monkeypatch.setattr(nw, '_native_tip', lambda home, sid, previous: previous)
        h.session = 'unrelated-session'
        h.again()
        assert h.sid not in h.watchdog.children and h.watchdog.receipts.lookup(h.sid)['state'] != 'closed'


def test_unbound_start_during_preflight_does_not_reach_native_dispatch(tmp_path, monkeypatch):
    from agent.subagents import routes
    h = Runs(tmp_path, monkeypatch); h.spawn_routed(); h.stop(800)
    resolve = routes.resolve_task_routes
    def revoke(*args):
        result = resolve(*args)
        h.watchdog.receipts.invalidate(h.sid)
        return result
    monkeypatch.setattr(routes, 'resolve_task_routes', revoke)
    h.denied()


@pytest.mark.parametrize('limit', [0, 10])
def test_default_backend_never_adds_a_timer_to_a_frozen_zero(tmp_path, monkeypatch, limit):
    from agent.subagents.routes import TaskRoute
    h = Runs(tmp_path, monkeypatch, budget=limit)
    h.backend = 'default'
    h.request = {}
    h.route = TaskRoute({'model': 'ordinary-model'}, {}, backend='default', request={})
    assert h.watchdog.middleware(tool_name='delegate_task', args={'goal': h.goal},
                                 session_id=h.parent.session_id, next_call=h.build) == '{"status":"dispatched"}'
    h.stop(994)
    h.watchdog.total_seconds = 60
    assert h.again()['status'] == 'dispatched'
    if limit:
        assert h.watchdog.children[h.sid].total_seconds == 9
    else:
        assert not h.watchdog.children and h.watchdog._scheduler is None


def test_settled_receipt_eviction_denies_old_id_and_admits_new(tmp_path, monkeypatch):
    h = Runs(tmp_path, monkeypatch); h.spawn_routed(); h.stop(800)
    monkeypatch.setattr(cr, 'MAX_RECEIPTS', 1)
    old_sid, h.sid, h.session = h.sid, 'sa-new', 'new-session'
    h.spawn_routed()
    assert h.watchdog.receipts.lookup(h.sid)['state'] == 'running'
    assert h.watchdog.receipts.lookup(old_sid) is None
    assert 'error' in h.again(lambda: pytest.fail('evicted child dispatched'), sid=old_sid)
