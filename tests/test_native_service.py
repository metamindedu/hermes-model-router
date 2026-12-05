"""Fake-home transactional settings tests; no provider requests or live writes."""
import copy
import json
from pathlib import Path

import pytest

from model_router import effective_config, native_service, native_settings as ns
from model_router.service import Service, RevisionConflict, ServiceError
from model_router.yaml_compat import yaml


def get_path(config, key):
    for part in key.split('.'):
        config = config.get(part) if isinstance(config, dict) else None
    return config


def put_path(config, key, value):
    parts = key.split('.')
    for part in parts[:-1]:
        config = config.setdefault(part, {})
    config[parts[-1]] = copy.deepcopy(value)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    root = tmp_path / 'home'
    calls = []
    for name in ('default', 'p1', 'p2'):
        home = root if name == 'default' else root / 'profiles' / name
        home.mkdir(parents=True)
        (home / 'config.yaml').write_text(yaml.safe_dump({
            'model': {'provider': 'fixture', 'default': 'main'},
            'agent': {'reasoning_effort': 'high'},
            'delegation': {'model': 'delegate', 'provider': 'fixture', 'backends': {'unrelated': {'keep': True}}},
            'plugins': {'enabled': ['model-router']},
            'skills': {'disabled': []}, 'unrelated': {'preserve': name},
        }), encoding='utf-8')
    def writer(profile, key, value):
        calls.append((profile, key, copy.deepcopy(value)))
        home = root if profile == 'default' else root / 'profiles' / profile
        path = home / 'config.yaml'
        config = yaml.safe_load(path.read_text(encoding='utf-8'))
        put_path(config, key, value)
        path.write_text(yaml.safe_dump(config), encoding='utf-8')
    service = Service(root=root, writer=writer)
    # General settings transactions use current installed capability fixtures;
    # detector tests separately install exact legacy/current package bytes.
    source = Path(__file__).resolve().parents[1] / 'model_router'
    for name in ('default', 'p1', 'p2'):
        directory = service._profile_home(name) / 'plugins/model-router/model_router'
        directory.mkdir(parents=True, exist_ok=True)
        for module in ('native_delegation', 'native_watchdog', 'native_settings', 'native_service', 'config_writer', 'role_metadata'):
            (directory / (module + '.py')).write_bytes((source / (module + '.py')).read_bytes())
    monkeypatch.setattr('hermes_constants.get_default_hermes_root', lambda: root)
    monkeypatch.setattr(service, '_native_delegation_code_signature', lambda profile: 'fixture-code')
    monkeypatch.setattr(service, 'routing_config', lambda profile: {'enabled': True})
    return service, calls, writer


def body(service, profile='default', backend='model-router', profiles=None):
    dto = native_service.status(service, profile)
    assert dto['editable'], dto
    return {'expected_revision': 0, 'updates': [{
        'profile': profile, 'expected_digest': dto['digest'], 'backend': backend,
        'slot_policy': ns.default_slot_policy(), 'profile_routes': profiles or {'profiles': [], 'default': None},
        'allow_additional_cost': False, 'allow_profile_access': False,
    }]}


def test_status_is_readonly_and_legacy_fallback_consent_is_not_imported(fixture):
    service, calls, _ = fixture
    path = service.root / 'config.yaml'
    before = path.read_bytes()
    dto = native_service.status(service, 'default')
    assert dto['backend'] == 'default'
    assert dto['slot_policy'] == ns.default_slot_policy() and 'policy' not in dto
    assert dto['profile_routes'] == {'profiles': [], 'default': None}
    assert before == path.read_bytes() and calls == []
    assert not service.store_path.exists()


def test_apply_writes_only_exact_owned_keys_and_backend_last(fixture):
    service, calls, _ = fixture
    before_other = (service.root / 'profiles/p1/config.yaml').read_bytes()
    plan = service.delegation_preview(body(service))
    assert calls == []
    receipt = service.apply(plan['plan_id'])
    assert receipt['status'] == 'applied'
    assert [row[1] for row in calls] == [ns.KEY_POLICY, ns.KEY_PROFILES, ns.KEY_BACKEND]
    config = yaml.safe_load((service.root / 'config.yaml').read_text())
    assert get_path(config, ns.KEY_BACKEND) == 'model-router'
    assert config['delegation']['model'] == 'delegate'
    assert config['delegation']['backends']['unrelated'] == {'keep': True}
    assert config['unrelated'] == {'preserve': 'default'}
    assert before_other == (service.root / 'profiles/p1/config.yaml').read_bytes()
    assert not service.store_path.exists()
    with pytest.raises(ServiceError): service.apply(plan['plan_id'])


def test_profile_grant_requires_permission_and_revocation_is_exact(fixture):
    service, calls, _ = fixture
    routes = {'profiles': [{'name': 'p1', 'description': 'evidence'}], 'default': 'p1'}
    request = body(service, backend='model-router-profiles', profiles=routes)
    with pytest.raises(ValueError, match='explicit permission'): service.delegation_preview(request)
    assert calls == []
    request['updates'][0]['allow_profile_access'] = True
    assert service.apply(service.delegation_preview(request)['plan_id'])['status'] == 'applied'
    request = body(service, backend='model-router-profiles')
    assert service.apply(service.delegation_preview(request)['plan_id'])['status'] == 'applied'
    assert native_service.status(service, 'default')['profile_routes'] == {'profiles': [], 'default': None}


def test_profile_grant_rejects_same_name_resolved_by_core_in_foreign_root(fixture, monkeypatch):
    service, calls, _ = fixture
    foreign = service.root/'foreign-core-root'
    target = foreign/'profiles/p1'
    target.mkdir(parents=True)
    (target/'config.yaml').write_text('{}', encoding='utf-8')
    monkeypatch.setattr('hermes_constants.get_default_hermes_root', lambda: foreign)
    request = body(service, backend='model-router-profiles', profiles={'profiles': [{'name': 'p1', 'description': ''}], 'default': 'p1'})
    request['updates'][0]['allow_profile_access'] = True
    with pytest.raises(ValueError, match='native profile resolution'): service.delegation_preview(request)
    assert calls == []


def test_custom_continuation_needs_fresh_bound_cost_consent(fixture):
    service, calls, _ = fixture
    request = body(service)
    request['updates'][0]['slot_policy']['design'] = {'mode': 'custom', 'chain': [{'provider': 'fixture', 'model': 'backup'}]}
    with pytest.raises(ValueError, match='additional-cost'): service.delegation_preview(request)
    request['updates'][0]['allow_additional_cost'] = True
    assert service.apply(service.delegation_preview(request)['plan_id'])['status'] == 'applied'
    config = yaml.safe_load((service.root / 'config.yaml').read_text())
    block = get_path(config, ns.KEY_POLICY)
    assert ns.validate_slot_policy_block('default', block)['design']['mode'] == 'custom'
    with pytest.raises(ValueError): ns.validate_slot_policy_block('p1', block)
    assert get_path(config, 'delegation.fallback_providers') is None


def test_config_race_consumes_plan_before_any_write(fixture):
    service, calls, writer = fixture
    plan = service.delegation_preview(body(service))
    writer('default', ns.KEY_BACKEND, 'unrelated')
    calls.clear()
    with pytest.raises(RevisionConflict): service.apply(plan['plan_id'])
    assert calls == []
    with pytest.raises(ServiceError): service.apply(plan['plan_id'])


def test_missing_target_or_changed_capability_refuses_even_noop(fixture, monkeypatch):
    service, calls, _ = fixture
    assert service.apply(service.delegation_preview(body(service))['plan_id'])['status'] == 'applied'
    calls.clear()
    plan = service.delegation_preview(body(service))
    monkeypatch.setattr(service, '_native_delegation_code_signature', lambda profile: 'changed-code')
    with pytest.raises(RevisionConflict): service.apply(plan['plan_id'])
    assert calls == []


def test_target_revocation_between_preview_and_apply_refuses(fixture):
    service, calls, _ = fixture
    request = body(service, backend='model-router-profiles', profiles={'profiles': [{'name': 'p1', 'description': ''}], 'default': None})
    request['updates'][0]['allow_profile_access'] = True
    plan = service.delegation_preview(request)
    (service.root / 'profiles/p1/config.yaml').unlink()
    with pytest.raises(ValueError): service.apply(plan['plan_id'])
    assert calls == []


def test_ambiguous_writer_readback_is_partial_not_retried(fixture, monkeypatch):
    service, calls, writer = fixture
    attempts = []
    def bad(profile, key, value):
        attempts.append((profile, key))
        if len(attempts) == 2: raise OSError('transport lost')
        writer(profile, key, value)
    monkeypatch.setattr(service, 'writer', bad)
    receipt = service.apply(service.delegation_preview(body(service))['plan_id'])
    assert receipt['status'] == 'partial' and len(attempts) == 2
    assert receipt['applied'] == [{'profile': 'default', 'key': ns.KEY_POLICY}]
    assert get_path(yaml.safe_load((service.root / 'config.yaml').read_text()), ns.KEY_BACKEND) is None


def test_wrong_owner_cannot_consume_plan(fixture, monkeypatch):
    service, calls, _ = fixture
    plan = service.delegation_preview(body(service))
    monkeypatch.setattr(service, 'active_profile', lambda: 'p2')
    with pytest.raises(ServiceError, match='another profile'): service.apply(plan['plan_id'])
    assert calls == []
    monkeypatch.setattr(service, 'active_profile', lambda: 'default')
    assert service.apply(plan['plan_id'])['status'] == 'applied'


def test_noop_and_expiry_keep_the_same_one_shot_boundary(fixture, monkeypatch):
    service, calls, _ = fixture
    assert service.apply(service.delegation_preview(body(service))['plan_id'])['status'] == 'applied'
    calls.clear()
    plan = service.delegation_preview(body(service))
    assert plan['changes'] == []
    assert service.apply(plan['plan_id'])['status'] == 'no_change'
    assert calls == []
    plan = service.delegation_preview(body(service))
    monkeypatch.setattr('model_router.service.time.time', lambda: plan['expires_at'] + 1)
    with pytest.raises(ServiceError, match='expired'): service.apply(plan['plan_id'])
    assert calls == []
    with pytest.raises(ServiceError, match='consumed'): service.apply(plan['plan_id'])


def test_noop_final_capability_loss_never_reports_no_change(fixture, monkeypatch):
    service, calls, _ = fixture
    service.apply(service.delegation_preview(body(service))['plan_id'])
    calls.clear()
    plan = service.delegation_preview(body(service))
    count = [0]
    def signature(profile):
        count[0] += 1
        return 'fixture-code' if count[0] <= 2 else 'changed-code'
    monkeypatch.setattr(service, '_native_delegation_code_signature', signature)
    receipt = service.apply(plan['plan_id'])
    assert receipt['status'] == 'partial' and calls == []


def test_deleted_profile_metadata_can_be_explicitly_revoked(fixture):
    service, calls, _ = fixture
    request = body(service, backend='model-router-profiles', profiles={'profiles': [{'name': 'p1', 'description': 'evidence'}], 'default': 'p1'})
    request['updates'][0]['allow_profile_access'] = True
    service.apply(service.delegation_preview(request)['plan_id'])
    (service.root / 'profiles/p1/config.yaml').unlink()
    dto = native_service.status(service, 'default')
    assert dto['editable'] and dto['profile_routes']['default'] == 'p1'
    request = body(service, backend='model-router-profiles')
    assert service.apply(service.delegation_preview(request)['plan_id'])['status'] == 'applied'
    assert native_service.status(service, 'default')['profile_routes'] == {'profiles': [], 'default': None}


def test_advanced_owned_declarations_never_leak_to_the_dto(fixture):
    service, calls, writer = fixture
    writer('default', ns.KEY_POLICY, {'api_key': 'PRIVATE_FIXTURE_MARKER', 'unexpected': True})
    dto = native_service.status(service, 'default')
    assert dto['editable'] is False
    assert 'PRIVATE_FIXTURE_MARKER' not in json.dumps(dto)


def test_native_semantic_accessor_follows_the_config_and_keeps_its_revision_fence(fixture, monkeypatch):
    # Supersedes the global model-drift denial: routes follow the config's models (see
    # tests/test_native_model_authority.py); the revision fence against a concurrent save remains.
    service, _, _ = fixture
    monkeypatch.setattr(service, 'routing_config', lambda profile: {'revision': 7})
    monkeypatch.setattr(service, '_load_store', lambda: {'revision': 7, 'profiles': {'default': {'models': {'main': 'stored'}}}})
    monkeypatch.setattr(service, '_actual_models', lambda profile: {'main': 'external-change'})
    assert service.native_route_config('default') == {'revision': 7}
    monkeypatch.setattr(service, '_load_store', lambda: {'revision': 8, 'profiles': {}})
    with pytest.raises(RevisionConflict, match='changed during native dispatch'): service.native_route_config('default')


def test_real_supported_config_writer_in_an_isolated_installed_home(tmp_path, monkeypatch):
    import shutil
    root = Path(__file__).resolve().parents[1]
    home = tmp_path / 'installed-home'
    shutil.copytree(root, home / 'plugins/model-router',
        ignore=shutil.ignore_patterns('.git', 'tests', '__pycache__', '.hermes-catalog.json'))
    (home / 'config.yaml').write_text(json.dumps({
        'model': {'provider': 'openrouter', 'default': 'offline-fixture'},
        'plugins': {'enabled': ['model-router']},
        'unrelated': {'keep': 'exact-fixture'},
    }), encoding='utf-8')
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.delenv('HERMES_PROFILE', raising=False)
    service = Service(root=home)
    dto = native_service.status(service, 'default')
    assert dto['supported'] and dto['editable'], dto
    request = body(service)
    receipt = service.apply(service.delegation_preview(request)['plan_id'])
    assert receipt['status'] == 'applied', receipt
    after = yaml.safe_load((home / 'config.yaml').read_text())
    assert after['delegation']['backend'] == 'model-router'
    assert after['unrelated'] == {'keep': 'exact-fixture'}
    assert not service.store_path.exists()

    # Exercise v3 through the genuine installed-package detector and Hermes config-set writer.
    disabled = home / 'profiles/p2'
    shutil.copytree(home / 'plugins/model-router', disabled / 'plugins/model-router',
                    ignore=shutil.ignore_patterns('__pycache__'))
    disabled_config = disabled / 'config.yaml'
    disabled_config.write_text(json.dumps({'plugins': {'enabled': [], 'disabled': ['model-router']}}), encoding='utf-8')
    untouched = disabled_config.read_bytes()
    assert 'p2' in service._discover_profiles_now()
    assert service._native_delegation_code_signature('p2') is None
    assert native_service.slot_generation_reader_signature(service, 'p2') == native_service.slot_generation_reader_signature(service, 'default')
    plan = service.custom_slots_preview({'expected_revision': 0, 'custom_slots': [
        {'id': 'custom:qa', 'label': 'QA', 'description': 'Check fixture output.'}]})
    revision = service.apply(plan['plan_id'])['revision']
    store_bytes = service.store_path.read_bytes()
    v2 = get_path(after, ns.KEY_POLICY)
    on = {'mode': 'custom', 'chain': [{'provider': 'fixture', 'model': 'spare'}]}
    for item in (on, {'mode': 'off', 'chain': []}):
        dto = native_service.status(service, 'default')
        assert dto['custom_slot_policy_supported'] is True
        request = {'partial_save_schema': 1, 'custom_slot_policy_schema': 1, 'expected_revision': revision,
                   'updates': [{'profile': 'default', 'expected_digest': dto['digest'],
                                'custom_slot_policy_patch': {'custom:qa': item}, 'allow_additional_cost': item == on}]}
        assert service.apply(service.delegation_preview(request)['plan_id'])['status'] == 'applied'
        observed = yaml.safe_load((home / 'config.yaml').read_text())
        block = get_path(observed, ns.KEY_POLICY)
        assert isinstance(block, dict) and isinstance(v2, dict)
        assert block['schema'] == (3 if item == on else 2) and block['fallbacks'] == v2['fallbacks']
        assert native_service.status(service, 'default')['custom_slot_policy']['custom:qa'] == item
        assert observed['unrelated'] == after['unrelated'] and service.store_path.read_bytes() == store_bytes
    assert block == v2
    assert disabled_config.read_bytes() == untouched and service._native_delegation_code_signature('p2') is None


def test_managed_overlay_is_sanitized_readonly(fixture, monkeypatch):
    service, calls, _ = fixture
    snapshot = effective_config.make_key_snapshot(keys=ns.KEYS,
        raw={key: None for key in ns.KEYS}, effective={key: None for key in ns.KEYS},
        managed_keys=(ns.KEY_BACKEND,), managed_signature='fixture')
    monkeypatch.setattr(service, '_read_native_delegation_snapshot', lambda profile: snapshot)
    dto = native_service.status(service, 'default')
    assert dto['editable'] is False and dto['backend'] == 'unavailable'
    assert calls == []



def _seed(service, **delegation):
    path = service.root / 'config.yaml'
    config = yaml.safe_load(path.read_text(encoding='utf-8'))
    config['delegation'].update(copy.deepcopy(delegation))
    path.write_text(yaml.safe_dump(config), encoding='utf-8')
    return path


def _part_update(service, backend, **fields):
    dto = native_service.status(service, 'default')
    assert dto['editable'], dto
    return {'expected_revision': 0, 'updates': [{'profile': 'default', 'expected_digest': dto['digest'],
                                                  'backend': backend, 'allow_profile_access': False, **fields}]}


def test_a_profile_only_update_leaves_an_absent_spare_policy_absent_on_disk(fixture):
    service, calls, _ = fixture
    routes = {'schema': 1, 'profiles': [{'name': 'p1', 'description': 'old'}], 'default': None}
    path = _seed(service, backend='model-router-profiles', backends={'unrelated': {'keep': True}, 'model-router-profiles': routes})
    request = _part_update(service, 'model-router-profiles', profile_routes={'profiles': [{'name': 'p1', 'description': 'new'}], 'default': None})
    assert service.apply(service.delegation_preview(request)['plan_id'])['status'] == 'applied'
    assert [row[1] for row in calls] == [ns.KEY_PROFILES]
    stored = yaml.safe_load(path.read_text(encoding='utf-8'))['delegation']
    assert set(stored['backends']) == {'unrelated', 'model-router-profiles'}, 'no spare-policy block is materialized'
    assert stored['backends']['model-router-profiles']['profiles'] == [{'name': 'p1', 'description': 'new'}]


def test_a_method_update_leaves_absent_or_stale_profile_routes_exactly_as_stored(fixture):
    service, calls, _ = fixture
    path = _seed(service, backend='model-router')
    request = _part_update(service, 'model-router', slot_policy=ns.default_slot_policy(), allow_additional_cost=False)
    assert service.apply(service.delegation_preview(request)['plan_id'])['status'] == 'applied'
    assert [row[1] for row in calls] == [ns.KEY_POLICY]
    assert 'model-router-profiles' not in yaml.safe_load(path.read_text(encoding='utf-8'))['delegation']['backends']
    # A stored allow-list that still names a deleted profile is no dead end: the method can change
    # while the list is kept byte-for-byte for a later, explicit removal.
    calls.clear()
    ghost = {'schema': 1, 'profiles': [{'name': 'ghost', 'description': 'deleted'}], 'default': 'ghost'}
    _seed(service, backend='model-router', backends={'unrelated': {'keep': True}, 'model-router-profiles': ghost})
    before = get_path(yaml.safe_load(path.read_text(encoding='utf-8')), ns.KEY_PROFILES)
    # An explicit backend-only change: neither stored block is fabricated or rewritten.
    request = _part_update(service, 'model-router-profiles')
    assert service.apply(service.delegation_preview(request)['plan_id'])['status'] == 'applied'
    after = yaml.safe_load(path.read_text(encoding='utf-8'))
    assert get_path(after, ns.KEY_BACKEND) == 'model-router-profiles'
    assert get_path(after, ns.KEY_PROFILES) == before == ghost
    assert [row[1] for row in calls] == [ns.KEY_BACKEND]
    assert set(after['delegation']['backends']) == {'unrelated', 'model-router-profiles'}


def test_partial_update_fields_are_exact(fixture):
    service, calls, _ = fixture
    _seed(service, backend='model-router')
    for fields, message in (({'allow_additional_cost': False, 'profile_routes': {'profiles': [], 'default': None}}, 'update fields'),
                            ({'slot_policy': ns.default_slot_policy()}, 'update fields'),
                            ({'policy': ns.default_slot_policy(), 'allow_additional_cost': False}, 'update fields'),
                            ({'slot_policy_patch': {}, 'slot_policy': ns.default_slot_policy(), 'allow_additional_cost': False}, 'update fields'),
                            ({'allow_additional_cost': False}, 'update fields'),
                            ({'unknown': True}, 'update fields')):
        with pytest.raises(ValueError, match=message): service.delegation_preview(_part_update(service, 'model-router', **fields))
    request = _part_update(service, 'model-router', slot_policy=ns.default_slot_policy(), allow_additional_cost=False)
    request['updates'][0]['allow_profile_access'] = True
    with pytest.raises(ValueError, match='needs submitted profile routes'): service.delegation_preview(request)
    assert calls == []



def test_submitted_routes_are_authorized_again_at_apply_even_when_unchanged(fixture, monkeypatch):
    service, calls, _ = fixture
    routes = {'schema': 1, 'profiles': [{'name': 'p1', 'description': 'kept'}], 'default': None}
    _seed(service, backend='model-router-profiles', backends={'unrelated': {'keep': True}, 'model-router-profiles': routes})
    same = _part_update(service, 'model-router-profiles', profile_routes={'profiles': [{'name': 'p1', 'description': 'kept'}], 'default': None})
    submitted = service.delegation_preview(same)['plan_id']
    omitted = service.delegation_preview(_part_update(service, 'model-router-profiles'))['plan_id']
    seen = []
    def refuse(_service, profiles):
        seen.append([row['name'] for row in profiles['profiles']])
        raise ValueError('native profile resolution does not match the selected origin inventory')
    monkeypatch.setattr(native_service, 'validate_native_targets', refuse)
    with pytest.raises(ValueError, match='selected origin inventory'):
        service.apply(submitted)
    assert seen == [['p1']], 'an unchanged but submitted allow-list is checked again'
    assert service.apply(omitted)['status'] == 'no_change', 'routes left out keep the stored list without re-authorizing it'
    assert calls == []



CONSENT_STORED = {'profiles': [{'name': 'p1', 'description': 'one'}, {'name': 'p2', 'description': 'two'}], 'default': 'p1'}


@pytest.mark.parametrize('label, routes, needs_consent', [
    ('add a profile', {'profiles': [*CONSENT_STORED['profiles'], {'name': 'default', 'description': 'self'}], 'default': 'p1'}, True),
    ('default to a new non-null profile', {**CONSENT_STORED, 'default': 'p2'}, True),
    ('description only', {'profiles': [{'name': 'p1', 'description': 'new one'}, {'name': 'p2', 'description': ''}], 'default': 'p1'}, False),
    ('removal only', {'profiles': [{'name': 'p1', 'description': 'one'}], 'default': 'p1'}, False),
    ('removal of the default', {'profiles': [{'name': 'p2', 'description': 'two'}], 'default': None}, False),
    ('unchanged default re-written with the block', copy.deepcopy(CONSENT_STORED), False),
])
def test_consent_protects_new_profile_authority_only(fixture, label, routes, needs_consent):
    service, calls, _ = fixture
    _seed(service, backend='model-router-profiles', backends={'unrelated': {'keep': True}, 'model-router-profiles': {'schema': 1, **CONSENT_STORED}})
    request = _part_update(service, 'model-router-profiles', profile_routes=copy.deepcopy(routes))
    if needs_consent:
        with pytest.raises(ValueError, match='requires explicit permission'):
            service.delegation_preview(request)
        assert calls == []
        request['updates'][0]['allow_profile_access'] = True
    receipt = service.apply(service.delegation_preview(request)['plan_id'])
    assert receipt['status'] in ('applied', 'no_change'), label
    assert native_service.status(service, 'default')['profile_routes'] == routes


def test_consent_must_be_the_literal_true(fixture):
    service, calls, _ = fixture
    _seed(service, backend='model-router-profiles', backends={'model-router-profiles': {'schema': 1, **CONSENT_STORED}})
    request = _part_update(service, 'model-router-profiles', profile_routes={**CONSENT_STORED, 'default': 'p2'})
    for value in (1, 'true', None):
        request['updates'][0]['allow_profile_access'] = value
        with pytest.raises(ValueError, match='must be boolean'):
            service.delegation_preview(request)
    assert native_service.new_profile_authority(CONSENT_STORED, {**CONSENT_STORED, 'default': None}) == {'added': [], 'default': None}
    assert native_service.new_profile_authority(CONSENT_STORED, {'profiles': [{'name': 'p2', 'description': ''}, {'name': 'default', 'description': ''}], 'default': 'p2'}) == {'added': ['default'], 'default': 'p2'}
    assert calls == []
