"""One-click save through RouterPage, real Python plans/receipts, and temporary profile YAML.

Run with Node and a Hermes checkout with Desktop's React/ReactDOM/jsdom dependencies
(HERMES_DESKTOP_SOURCE_ROOT or HERMES_AGENT_ROOT). No network, gateway, or real profiles.
"""
import errno
import json
import os
from pathlib import Path
import shutil
import subprocess
from threading import Event, Timer

import pytest

pytest.importorskip('agent.delegation_provider', reason='Hermes delegation SDK is required')
from model_router import native_delegation as nd, native_settings as ns
from model_router.service import Service
from model_router.slots import GENERATION_FIELD
from model_router.yaml_compat import yaml
from tests.test_native_service import fixture, get_path  # noqa: F401 (dependency of spares)
from tests.test_custom_slot_spares import DOC, OFF, ON, QA, custom_block, spares  # noqa: F401 (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / 'tests/fixtures/unified-save-react-driver.mjs'
BUILTIN = 'code-complex'
ORPHAN = 'custom:retired'
# What the page may say about a step whose receipt confirms no write. The receipt lists the
# writes the service confirmed, so an empty list is neither "some were saved" nor "none was written".
NONE_CONFIRMED = '이 단계에서 저장이 확인된 항목은 없습니다'
CLAIMS_SOME_SAVED = '일부만 저장했습니다'
CLAIMS_NOTHING_WRITTEN = ('저장하지 않았습니다', '저장되지 않았습니다')


@pytest.fixture(scope='module')
def desktop_runtime():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for the real React save driver')
    core = os.getenv('HERMES_DESKTOP_SOURCE_ROOT') or os.getenv('HERMES_AGENT_ROOT')
    if not core or not (package := Path(core) / 'apps/desktop/package.json').is_file():
        pytest.skip('Set HERMES_DESKTOP_SOURCE_ROOT or HERMES_AGENT_ROOT to a Desktop source checkout')
    return node, package.resolve()


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    # The service fixture already uses an explicit temp root. Confine any SDK home lookups too.
    for name in ('HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'HERMES_HOME', 'XDG_CONFIG_HOME'):
        monkeypatch.setenv(name, str(tmp_path / 'home'))
    monkeypatch.delenv('NODE_OPTIONS', raising=False)
    monkeypatch.delenv('NODE_PATH', raising=False)


def chain(*models):
    return {'mode': 'custom', 'chain': [{'provider': 'fixture', 'model': m} for m in models]}


class SaveSession:
    def __init__(self, spares, scenario):
        self.service, calls, self.writer = spares
        self.scenario = scenario
        self.changed_origin = False
        self.plans = {}
        self.submissions = []
        self.attempts = []  # Count dispatches even if a service call raises or returns partial.
        self.receipts = []
        self.faults = []  # Config writes the injected writer refused, in order.
        self.result = None
        self.service.initialize(['default', 'p1', 'p2'])
        if scenario in ('inactive-cleanup-custom', 'receiver-inactive-custom'):
            path = self.service.store_path
            recreated = json.loads(path.read_bytes())
            recreated[GENERATION_FIELD] = {QA['id']: 'f' * 32}
            path.write_text(json.dumps(recreated), encoding='utf-8')
        self.refs = self.service._custom_slot_snapshot()[2]
        self.before = {}
        for profile, first in [('default', 'a'), ('p1', 'x'), ('p2', 'y')]:
            path = self.service._profile_home(profile) / 'plugins/model-router/model_router/service.py'
            path.write_bytes((ROOT / 'model_router/service.py').read_bytes())
            self.writer(profile, ns.KEY_BACKEND, 'model-router')
            initial = chain(first, 'b', 'c')
            builtin = ns.build_slot_policy_block(profile, {**ns.default_slot_policy(), BUILTIN: initial},
                                                 True, backend='model-router')
            rows, refs = {QA['id']: initial}, self.refs
            if scenario == 'receiver-inactive-custom':
                if profile == 'p1':
                    rows = {QA['id']: chain('b')}
                else:
                    refs = {**refs, **ns.slot_generation_refs({QA['id']: 'f' * 32})}
            if scenario == 'orphan-cleanup-custom' and profile == 'default':
                rows[ORPHAN] = chain('old-only')
                refs = {**refs, ORPHAN: 'snapshot:' + 'a' * 64}
            block = custom_block(builtin, origin=profile, patch=rows, refs=refs)
            self.writer(profile, ns.KEY_POLICY, block)
            self.before[profile] = self.config_bytes(profile)
        calls.clear()
        if self.scenario == 'plain-durable-custom':
            # The page must show the existing saved chain even with a different file hash.
            path = self.service.store_path
            path.write_bytes(path.read_bytes() + b' ')

    def config_bytes(self, profile):
        return (self.service._profile_home(profile) / 'config.yaml').read_bytes()

    def config(self, profile):
        return yaml.safe_load(self.config_bytes(profile))

    def policy(self, profile):
        return get_path(self.config(profile), ns.KEY_POLICY)

    def persisted_chain(self, profile, slot=None):
        policy = self.policy(profile)
        builtin = self.scenario.endswith('-builtin') if slot is None else slot == 'builtin'
        row = policy['fallbacks'][BUILTIN] if builtin else policy['custom_fallbacks'][QA['id']]
        return row['chain']

    def stored_policy(self, profile):
        return get_path(yaml.safe_load(self.before[profile]), ns.KEY_POLICY)

    def refuse_first_write(self, *, after_writing):
        """The first config write of the step fails with the OS error of a locked file. The real
        service turns that into its own receipt; no receipt is made up here."""
        def writer(profile, key, value):
            if self.faults:
                return self.writer(profile, key, value)
            self.faults.append((profile, key))
            if after_writing:
                self.writer(profile, key, value)  # On disk, but never reported back as written.
            raise PermissionError(errno.EACCES, 'fixture: config.yaml is locked')
        self.service.writer = writer

    def change_origin(self):
        assert not self.changed_origin
        policy = self.policy('default')
        if self.scenario.endswith('-builtin'):
            updated = ns.patch_slot_policy_block('default', policy, {BUILTIN: ON}, True, backend='model-router')
        else:
            updated = custom_block(policy, origin='default', patch={QA['id']: ON}, refs=self.refs)
        self.writer('default', ns.KEY_POLICY, updated)
        self.changed_origin = True

    def dispatch(self, op, body, phase):
        if op in ('init', 'status'):
            if (op == 'status' and phase == 'pending' and not self.changed_origin and
                    (self.scenario.startswith('race-') or self.scenario == 'after-model-custom')):
                # After preview, while the last status response is outstanding. Source is NOT a target.
                self.change_origin()
            return self.service.status()
        previews = {'preview': self.service.preview, 'delegation-preview': self.service.delegation_preview,
                    'fallback-preview': self.service.fallback_preview}
        if op in previews:
            self.submissions.append((op, body))
            plan = previews[op](body)
            self.plans[plan['plan_id']] = op
            return plan
        if op == 'apply':
            plan_id = body['plan_id']
            kind = self.plans[plan_id]
            self.attempts.append(kind)
            if self.scenario == 'partial-custom' and kind == 'delegation-preview':
                def change_after_p1(profile, key, value):
                    self.writer(profile, key, value)
                    if profile == 'p1' and key == ns.KEY_POLICY and not self.changed_origin:
                        self.change_origin()
                self.service.writer = change_after_p1
            if self.scenario in ('locked-custom', 'ambiguous-custom') and kind == 'delegation-preview':
                self.refuse_first_write(after_writing=self.scenario == 'ambiguous-custom')
            receipt = self.service.apply(plan_id)
            self.receipts.append(receipt)
            return receipt
        assert op == 'end' and self.result is None, op
        self.result = body
        return {}


def drive(session, runtime, tmp_path):
    node, package = runtime
    args = [node, '--max-old-space-size=1024', str(DRIVER), session.scenario,
            str(ROOT / 'desktop/plugin.js'), str(package)]
    # Do not block on a full stderr pipe or leave a stuck child on a failed assertion / timeout.
    with (tmp_path / 'driver.stderr').open('w+b') as errors, subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, encoding='utf-8', cwd=tmp_path,
    ) as proc:
        expired = Event()

        def expire():
            expired.set()
            proc.kill()  # This child only; the driver does not spawn descendants.

        timer = Timer(120, expire)
        timer.start()
        try:
            for line in proc.stdout:
                req = json.loads(line)
                response = session.dispatch(req['op'], req['body'], req['phase'])
                proc.stdin.write(json.dumps(response, separators=(',', ':')) + '\n')
                proc.stdin.flush()
            proc.wait()
        finally:
            timer.cancel()
            timer.join()
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        errors.seek(0)
        diagnostic = errors.read().decode('utf-8', errors='replace')
        assert not expired.is_set(), f'React save driver exceeded 120 seconds: {diagnostic}'
        if proc.returncode == 77 and session.result is None:
            pytest.skip(diagnostic.strip())
        assert proc.returncode == 0, diagnostic
        assert session.result is not None, 'Driver exited without reporting React state'


@pytest.fixture
def run_save(desktop_runtime, spares, tmp_path):
    def run(scenario):
        session = SaveSession(spares, scenario)
        drive(session, desktop_runtime, tmp_path)
        return session
    return run


@pytest.mark.parametrize('slot', ['builtin', 'custom'])
@pytest.mark.parametrize('gesture', ['mixed', 'mixed-cancel'])
def test_mixed_delete_and_edit_names_receiver_and_writes_nothing(run_save, gesture, slot):
    # 'mixed-cancel' then adds a blank row and removes it: the original row stays deleted.
    save = run_save(f'{gesture}-{slot}')
    assert save.attempts == []
    assert save.config_bytes('p1') == save.before['p1']
    assert any('p1' in alert for alert in save.result['alerts']), save.result


@pytest.mark.parametrize('slot', ['builtin', 'custom'])
@pytest.mark.parametrize('gesture', ['plain', 'cancel', 'typed-cancel'])
def test_cancelled_new_row_saves_the_same_as_the_edit_alone(run_save, gesture, slot):
    """Source [a,b,c], receiver [x,b,c], first row edited to z. 'plain' saves that edit; the other
    two also add a fourth row ('typed-cancel' types in it) and remove it before saving. No stored
    row was deleted, so all three reach the same receipt and the same receiver file."""
    save = run_save(f'{gesture}-{slot}')
    assert save.result['disabled'] is False, save.result['alerts']
    assert save.attempts == ['delegation-preview']
    [receipt] = save.receipts
    assert (receipt['status'], receipt['applied'], receipt['remaining']) == (
        'applied', [{'profile': 'p1', 'key': ns.KEY_POLICY}], [])
    assert save.persisted_chain('p1') == chain('z', 'b', 'c')['chain']
    # The slot kind that was not edited keeps the receiver's own chain.
    assert save.persisted_chain('p1', 'custom' if slot == 'builtin' else 'builtin') == chain('x', 'b', 'c')['chain']
    for untouched in ('default', 'p2'):
        assert save.config_bytes(untouched) == save.before[untouched]


def test_one_save_then_unrelated_revision_keeps_real_native_route_and_off_slots(run_save, monkeypatch):
    save = run_save('plain-durable-custom')
    service = save.service
    assert save.result['disabled'] is False
    assert save.attempts == ['delegation-preview']
    assert [r['status'] for r in save.receipts] == ['applied']
    expected = chain('z', 'b', 'c')
    assert save.persisted_chain('p1') == expected['chain']
    before = {name: save.config_bytes(name) for name in ('default', 'p1', 'p2')}
    assert before['default'] == save.before['default'] and before['p2'] == save.before['p2']
    status = service.status()
    plan = service.custom_slots_preview({'expected_revision': status['revision'],
                                          'custom_slots': [QA, {**DOC, 'label': 'Unrelated name'}]})
    updated = service.apply(plan['plan_id'])
    assert updated['status'] == 'applied' and updated['revision'] > status['revision']
    roster = next(row for row in service.status()['profiles'] if row['name'] == 'p1')
    assert roster['native_delegation']['custom_slot_policy'] == {QA['id']: expected, DOC['id']: OFF}
    assert roster['native_delegation']['auto_custom_slot_policy'] == {QA['id']: OFF, DOC['id']: OFF}
    # Use the real plugin route provider on the exact on-disk policy. Only watchdog context is stubbed.
    home = service._profile_home('p1')
    monkeypatch.setattr(service, 'active_profile', lambda: 'p1')
    monkeypatch.setattr(service, 'routing_config', Service.routing_config.__get__(service))
    monkeypatch.setattr('hermes_constants.get_hermes_home', lambda: home)
    monkeypatch.setattr('model_router.native_watchdog.verify_routed_binding', lambda *a: True)
    router = nd.ModelRouterProvider(home, lambda: service)
    for definition, fallback in ((QA, expected['chain']), (DOC, [])):
        routed = router.route_task({'purpose': definition['id'], 'goal': 'fixture only'}, save.config('p1')['delegation'])
        assert routed['model'] == 'main' and routed['fallback_providers'] == fallback
    assert {name: save.config_bytes(name) for name in before} == before


def test_real_settings_can_remove_only_the_named_undefined_slot_selection(run_save):
    save = run_save('orphan-cleanup-custom')
    assert save.result['disabled'] is False, save.result['alerts']
    assert save.attempts == ['delegation-preview']
    assert [r['status'] for r in save.receipts] == ['applied']
    former = save.stored_policy('default')
    assert ORPHAN in former['custom_fallbacks']
    del former['custom_fallbacks'][ORPHAN]
    assert save.policy('default') == former
    assert all(save.config_bytes(name) == save.before[name] for name in ('p1', 'p2'))


def test_recreated_slot_cleanup_never_submits_surviving_spare_models(run_save):
    save = run_save('inactive-cleanup-custom')
    assert save.attempts == ['delegation-preview']
    [(operation, body)] = save.submissions
    [update] = body['updates']
    assert operation == 'delegation-preview' and update['profile'] == 'default'
    assert update['custom_slot_policy_patch'] == {QA['id']: OFF} and update['allow_additional_cost'] is False
    assert update['clear_inactive_custom_spares'] == [QA['id']]
    assert save.policy('default')['schema'] == 2
    assert all(save.config_bytes(name) == save.before[name] for name in ('p1', 'p2'))


def test_deleting_one_active_row_does_not_erase_receiving_profiles_old_list(run_save):
    save = run_save('receiver-inactive-custom')
    assert save.result['disabled'] is True
    assert any('p1:' in text and '사용되지 않는 이전 목록' in text for text in save.result['alerts'])
    assert save.submissions == [] and save.attempts == []
    assert all(save.config_bytes(name) == save.before[name] for name in ('default', 'p1', 'p2'))


@pytest.mark.parametrize('slot', ['builtin', 'custom'])
def test_final_status_rechecks_excluded_origin(run_save, slot):
    save = run_save('race-' + slot)
    assert save.changed_origin, 'Did not reach the pending native status read'
    assert save.attempts == []
    assert save.config_bytes('p1') == save.before['p1']


@pytest.mark.parametrize('scenario', ['after-model-custom', 'foreign-custom'])
def test_unstarted_custom_step_releases_only_its_own_pending_fence(run_save, scenario):
    save = run_save(scenario)
    assert save.attempts == ['preview']
    assert [r['status'] for r in save.receipts] == ['applied']
    assert save.config('p1')['model']['default'] == 'next-main'
    assert save.policy('p1') == save.stored_policy('p1')
    if scenario == 'after-model-custom':
        assert save.changed_origin
        assert not any(f['state'] == 'pending' for f in save.result['fences'].values())
    else:
        foreign = save.result['foreign']
        assert foreign and foreign['state'] == 'unknown' and foreign['id'] == 'other-save'
        assert save.result['fences'][foreign['scopeKey']] == foreign


def test_partial_custom_receipt_survives_in_react_details_without_retry(run_save):
    save = run_save('partial-custom')
    assert save.changed_origin
    assert save.attempts == ['preview', 'delegation-preview']
    assert [r['status'] for r in save.receipts] == ['applied', 'partial']
    assert save.persisted_chain('p1') == chain('x', 'c')['chain']
    assert save.policy('p2') == save.stored_policy('p2')
    models, partial = save.receipts
    assert partial['applied'] == [{'profile': 'p1', 'key': ns.KEY_POLICY}]
    assert partial['remaining'] == [{'profile': 'p2', 'key': ns.KEY_POLICY}]
    # Compare with the *actual* two service receipts, not independently synthesized DTOs.
    details = save.result['details']
    assert details and models in details.values() and partial in details.values(), details
    # This step has a confirmed write, so the page must not report it as having none.
    assert NONE_CONFIRMED not in save.result['live']['message'], save.result['live']


@pytest.mark.parametrize('scenario', ['locked-custom', 'ambiguous-custom'])
def test_custom_step_with_no_confirmed_write_is_reported_as_unconfirmed(run_save, scenario):
    """Models save, then the first config write of the custom spare step fails. The service's
    receipt confirms no write and leaves both targets remaining, whether the failed write left the
    file alone ('locked') or reached it ('ambiguous'). The page gets the same receipt either way,
    so it may only say that nothing is confirmed: not that some was saved, not that none was."""
    save = run_save(scenario)
    assert save.faults == [('p1', ns.KEY_POLICY)], 'The injected write failure did not fire exactly once'
    assert save.attempts == ['preview', 'delegation-preview']  # No second apply of either step.
    models, partial = save.receipts
    assert (models['status'], partial['status']) == ('applied', 'partial')
    assert partial['applied'] == []
    assert partial['remaining'] == [{'profile': name, 'key': ns.KEY_POLICY} for name in ('p1', 'p2')]
    for name in ('p1', 'p2'):
        assert save.config(name)['model']['default'] == 'next-main'
    if scenario == 'locked-custom':
        assert save.policy('p1') == save.stored_policy('p1')
    else:
        # Empty `applied` is not proof of an untouched file.
        assert save.persisted_chain('p1') == chain('x', 'c')['chain']
    assert save.policy('p2') == save.stored_policy('p2')
    details = save.result['details']
    assert details and models in details.values() and partial in details.values(), details
    live = save.result['live']
    assert live and NONE_CONFIRMED in live['message'], live
    assert CLAIMS_SOME_SAVED not in live['message'], live
    assert not [phrase for phrase in CLAIMS_NOTHING_WRITTEN if phrase in live['message']], live
    assert '적용 요청이 완료되었습니다' not in live['heading'], live


@pytest.mark.parametrize('slot', ['builtin', 'custom'])
def test_cancel_blank_add_preserves_receiver_survivors(run_save, slot):
    save = run_save('blank-' + slot)
    assert save.attempts == ['delegation-preview'] and save.receipts[0]['status'] == 'applied'
    assert save.persisted_chain('p1') == chain('x', 'c')['chain']
    assert save.config_bytes('default') == save.before['default']


def test_model_and_custom_spare_save_preserves_unsaved_definition_editor(run_save):
    save = run_save('definition')
    assert save.attempts == ['preview', 'delegation-preview']
    assert [r['status'] for r in save.receipts] == ['applied', 'applied']
    assert save.config('default')['model']['default'] == 'next-main'
    assert save.persisted_chain('default') == chain('a', 'c')['chain']
    assert save.result['notes'] == ['notes', 'NOTES', 'Draft description']
    assert 'custom:notes' not in {row['id'] for row in save.service._load_store()['custom_slots']}
