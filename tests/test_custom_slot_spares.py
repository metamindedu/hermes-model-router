"""Saved native spare chains. Fake stores/homes only; no inference or gateway."""
import copy
import hashlib
import json
from pathlib import Path

import pytest
from agent.delegation_provider import DelegationRouteError

from model_router import native_delegation as nd, native_service, native_settings as ns
from model_router.slots import GENERATION_FIELD
from model_router.service import RevisionConflict
from test_native_service import fixture  # noqa: F401 (pytest fixture)
from test_slots import setup

QA = {'id': 'custom:qa', 'label': '품질 검사', 'description': 'Review the fixture output.'}
DOC = {'id': 'custom:docs', 'label': 'Docs', 'description': 'Write reference material.'}
ON = {'mode': 'custom', 'chain': [{'provider': 'fixture', 'model': 'spare-a'}, {'provider': 'other', 'model': 'spare-b'}]}
OFF = {'mode': 'off', 'chain': []}


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def custom_block(stored=None, patch=None, *, backend='model-router', origin='default', refs=None, cost=True):
    if refs is None:
        refs = ns.custom_definition_refs(17, 'a' * 64, [QA, DOC])
    return ns.patch_slot_policy_block(origin, stored, None, cost, backend=backend,
                                      custom_patch={QA['id']: ON} if patch is None else patch, definition_refs=refs)


@pytest.mark.parametrize('backend', ['model-router', 'model-router-auto'])
def test_exact_binding_and_byte_preservation(backend):
    refs = ns.custom_definition_refs(17, 'a' * 64, [QA, DOC])
    ref = 'snapshot:' + digest({'revision': 17, 'store_sha256': 'a' * 64, 'definition': QA})
    assert refs[QA['id']] == ref
    for rev, sha, definition in [(18, 'a' * 64, QA), (17, 'b' * 64, QA),
                                 (17, 'a' * 64, {**QA, 'label': 'New label'}),
                                 (17, 'a' * 64, {**QA, 'description': 'New scope'})]:
        assert ns.custom_definition_refs(rev, sha, [definition])[QA['id']] != ref
    plain = {**ns.default_slot_policy(), 'design': ON}
    v2 = ns.build_slot_policy_block('default', plain, True, backend=backend)
    # Preserve even a valid noncanonical iteration order, not just an equivalent v2 policy.
    v2['fallbacks'] = dict(reversed(list(v2['fallbacks'].items())))
    before = json.dumps(v2)
    assert json.dumps(nd.validate_native_policy(v2, 'default', backend=backend)) == before
    assert ns.read_policy('default', v2, backend=backend) == {'schema': 2, 'slot_policy': plain}
    v3 = custom_block(v2, backend=backend, refs=refs)
    assert json.dumps(v2) == before and json.dumps(v3['fallbacks']) == json.dumps(v2['fallbacks'])
    assert set(v3) == {'schema', 'fallbacks', 'custom_fallbacks'} and v3['schema'] == 3
    binding = {'schema': 3, 'backend': backend, 'origin_profile': 'default', 'slot': QA['id'], 'definition_ref': ref,
               'mode': 'custom', 'chain': ON['chain'], 'execution': 'continue_conversation', 'trigger': 'hermes_runtime', 'additional_cost': True}
    assert v3['custom_fallbacks'] == {QA['id']: {**ON, 'definition_ref': ref,
        'consent': {'schema': 3, 'digest': digest(binding), 'execution': 'continue_conversation', 'additional_cost': True}}}
    assert ns.read_policy('default', v3, backend=backend, definition_refs=refs) == {'schema': 3, 'slot_policy': plain, 'custom_slot_policy': {QA['id']: ON}}
    parsed = nd.validate_native_policy(v3, 'default', backend=backend)
    assert parsed == v3 and nd.slot_continuation_chain(parsed, QA['id']) == ON['chain']
    assert nd.slot_continuation_chain(parsed, 'design') == ON['chain'] and nd.slot_continuation_chain(parsed, DOC['id']) == []
    two = custom_block(v3, {DOC['id']: ON}, backend=backend)
    kept = custom_block(two, {QA['id']: OFF}, backend=backend, cost=False)
    assert kept['custom_fallbacks'] == {DOC['id']: two['custom_fallbacks'][DOC['id']]}
    assert json.dumps(custom_block(kept, {DOC['id']: OFF}, backend=backend, cost=False)) == before


@pytest.mark.parametrize('revision,sha,definitions', [(True, 'a' * 64, [QA]), (-1, 'a' * 64, [QA]),
    (1, 'A' * 64, [QA]), (1, 'a' * 63, [QA]), (1, 'a' * 64, [{**QA, 'label': ' padded'}]),
    (1, 'a' * 64, [{**QA, 'extra': 'field'}]), (1, 'a' * 64, [QA, QA])])
def test_definition_snapshot_is_strict(revision, sha, definitions):
    with pytest.raises(ValueError):
        ns.custom_definition_refs(revision, sha, definitions)


@pytest.mark.parametrize('bad', [dict(ON, mode='default'), dict(ON, chain=[]), dict(ON, chain=ON['chain'] * 2),
    {'mode': 'off', 'chain': ON['chain']}, dict(ON, chain=[dict(ON['chain'][0], reasoning='low')]),
    dict(ON, chain=[{'provider': 'vendor', 'model': 'spare'}, {'provider': 'VENDOR', 'model': 'SPARE'}]),
    dict(ON, chain=[{'provider': 'p', 'model': 'https://private'}]), dict(ON, consent=True),
    dict(ON, chain=[{'provider': 'p', 'model': 'm' + str(i)} for i in range(6)])])
def test_custom_patch_never_normalizes_bad_rows(bad):
    with pytest.raises(ValueError):
        custom_block(patch={QA['id']: bad})


def test_both_readers_reject_malformed_entries_and_consent_replay():
    good = custom_block()
    row = good['custom_fallbacks'][QA['id']]
    cases = [dict(good, schema=True), dict(good, schema=2), {k: v for k, v in good.items() if k != 'custom_fallbacks'},
             dict(good, custom_fallbacks={}), dict(good, custom_fallbacks={DOC['id']: row}),
             dict(good, custom_fallbacks={'design': row}), dict(good, custom_fallbacks={QA['id']: dict(OFF, consent=None)})]
    for change in [dict(definition_ref='not-a-ref'), dict(definition_ref='snapshot:' + 'b' * 64),
                   dict(chain=ON['chain'][::-1]), dict(mode='off'), dict(extra='hidden'),
                   dict(consent=dict(row['consent'], additional_cost=1)), dict(consent=dict(row['consent'], schema=3.0)),
                   dict(consent=dict(row['consent'], execution='retry')), dict(consent=dict(row['consent'], digest='0' * 64))]:
        cases.append(dict(good, custom_fallbacks={QA['id']: dict(row, **change)}))
    for validate in (lambda b, p, name: ns.read_policy(p, b, backend=name),
                     lambda b, p, name: nd.validate_native_policy(b, p, backend=name)):
        for bad in cases:
            with pytest.raises(ValueError):
                validate(bad, 'default', 'model-router')
        for profile, backend in [('other', 'model-router'), ('default', 'model-router-auto')]:
            with pytest.raises(ValueError):
                validate(good, profile, backend)


@pytest.fixture
def spares(fixture):
    service, calls, writer = fixture
    package = service.root / 'plugins/model-router/model_router'
    (package / 'service.py').write_bytes(Path(native_service.__file__).with_name('service.py').read_bytes())
    plan = service.custom_slots_preview({'expected_revision': 0, 'custom_slots': [QA, DOC]})
    assert service.apply(plan['plan_id'])['status'] == 'applied'
    legacy = json.loads(service.store_path.read_bytes())
    del legacy[GENERATION_FIELD]  # Most service tests cover installed v3 profiles from before this update.
    service.store_path.write_text(json.dumps(legacy), encoding='utf-8')
    writer('default', ns.KEY_BACKEND, 'model-router')
    calls.clear()
    return service, calls, writer


def request(service, edits=None, cost=True, *, profile='default', **fields):
    dto = native_service.status(service, profile)
    return {'partial_save_schema': 1, 'custom_slot_policy_schema': 1, 'expected_revision': service._load_store()['revision'],
            'updates': [{'profile': profile, 'expected_digest': dto['digest'], 'allow_additional_cost': cost,
                         'custom_slot_policy_patch': {QA['id']: ON} if edits is None else edits, **fields}]}


def apply(service, req):
    preview = service.delegation_preview(req)
    assert 'definition_ref' not in json.dumps(preview) and '"consent"' not in json.dumps(preview)
    return service.apply(preview['plan_id'])


@pytest.mark.parametrize('backend,key,field,other', [('model-router', ns.KEY_POLICY, 'custom_slot_policy', 'auto_custom_slot_policy'),
    ('model-router-auto', ns.KEY_AUTO_POLICY, 'auto_custom_slot_policy', 'custom_slot_policy')])
def test_partial_wire_status_and_exact_readback(spares, backend, key, field, other):
    service, calls, writer = spares
    writer('default', ns.KEY_BACKEND, backend)
    v2 = ns.build_slot_policy_block('default', {**ns.default_slot_policy(), 'design': ON}, True, backend=backend)
    writer('default', key, v2)
    calls.clear()
    original = service.store_path.read_bytes()
    foreign = (service.root / 'profiles/p1/config.yaml').read_bytes()
    root = service.status()
    dto = next(row['native_delegation'] for row in root['profiles'] if row['name'] == 'default')
    assert dto['custom_slot_policy_supported'] is True and dto['custom_policy_schema'] == root['slot_capabilities']['custom_slot_policy_schema'] == 1
    assert dto[field] == dto[other] == {QA['id']: OFF, DOC['id']: OFF}
    assert apply(service, request(service))['revision'] == root['revision']
    after = service._read_native_delegation_snapshot('default').raw(key)
    assert after['schema'] == 3 and after['fallbacks'] == v2['fallbacks']
    sha = hashlib.sha256(original).hexdigest()
    assert after['custom_fallbacks'][QA['id']]['definition_ref'] == 'snapshot:' + digest({'revision': root['revision'], 'store_sha256': sha, 'definition': QA})
    assert nd.validate_native_policy(after, 'default', backend=backend) == after
    dto = native_service.status(service, 'default')
    assert dto[field] == {QA['id']: ON, DOC['id']: OFF} and dto[other] == {QA['id']: OFF, DOC['id']: OFF}
    assert 'definition_ref' not in json.dumps(dto) and '"consent"' not in json.dumps(dto)
    assert apply(service, request(service, {DOC['id']: ON}))['status'] == 'applied'
    both = service._read_native_delegation_snapshot('default').raw(key)
    assert both['custom_fallbacks'][QA['id']] == after['custom_fallbacks'][QA['id']]
    assert apply(service, request(service, {QA['id']: OFF}, False))['status'] == 'applied'
    assert service._read_native_delegation_snapshot('default').raw(key)['custom_fallbacks'] == {DOC['id']: both['custom_fallbacks'][DOC['id']]}
    assert apply(service, request(service, {DOC['id']: OFF}, False))['status'] == 'applied'
    assert service._read_native_delegation_snapshot('default').raw(key) == v2
    assert [row[:2] for row in calls] == [('default', key)] * 4
    assert service.store_path.read_bytes() == original and (service.root / 'profiles/p1/config.yaml').read_bytes() == foreign


def test_wire_is_explicit_and_never_drops_an_edit(spares):
    service, calls, _ = spares
    base = request(service)
    cases = [{k: v for k, v in base.items() if k != field} for field in ('partial_save_schema', 'custom_slot_policy_schema')]
    cases += [dict(base, custom_slot_policy_schema=v) for v in (True, 1.0, '1', None, 2)]
    for change in [{'backend': 'model-router-profiles'}, {'backend': 'default'},
                   {'allow_additional_cost': 1}, {'allow_additional_cost': False}, {'allow_profile_access': True},
                   {'custom_slot_policy_patch': {}}, {'custom_slot_policy_patch': {'design': ON}},
                   {'custom_slot_policy_patch': {'custom:undefined': ON}}, {'custom_slot_policy_patch': {QA['id']: OFF}},
                   {'custom_slot_policy_patch': None, 'slot_policy_patch': {'design': ON}}]:
        cases.append(dict(base, updates=[dict(base['updates'][0], **change)]))
    cases.append(dict(base, updates=[{k: v for k, v in base['updates'][0].items() if k != 'allow_additional_cost'}]))
    for bad in cases:
        with pytest.raises(ValueError):
            service.delegation_preview(bad)
    assert not calls
    assert apply(service, request(service, {QA['id']: OFF}, False))['status'] == 'no_change'
    assert service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY) is None
    assert not calls


def test_combined_builtin_and_custom_patch_consent_and_v3_gate(spares):
    service, calls, _ = spares
    for custom, builtin in ((ON, OFF), (OFF, ON)):
        bad = request(service, {QA['id']: custom}, False, slot_policy_patch={'design': builtin})
        with pytest.raises(ValueError, match='additional-cost'):
            service.delegation_preview(bad)
        assert apply(service, request(service, {QA['id']: custom}, True, slot_policy_patch={'design': builtin}))['status'] == 'applied'
    assert apply(service, request(service))['status'] == 'applied'
    raw = service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY)
    # An unmarked v2 client cannot overwrite a v3 block with a full or sparse built-in save.
    marked = request(service, cost=False, allow_profile_access=False)
    update = marked['updates'][0]
    del update['custom_slot_policy_patch']
    for field, value in [('slot_policy', ns.default_slot_policy()), ('slot_policy_patch', {'design': OFF})]:
        req = {k: v for k, v in marked.items() if k != 'custom_slot_policy_schema'}
        req['updates'] = [dict(update, **{field: value})]
        with pytest.raises(ValueError, match='custom_slot_policy_schema'):
            service.delegation_preview(req)
    update['slot_policy_patch'] = {'design': OFF}
    assert apply(service, marked)['status'] == 'applied'
    assert service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY)['custom_fallbacks'] == raw['custom_fallbacks']


def test_version_and_byte_cas_apply_to_preview_apply_and_noop(spares):
    service, calls, _ = spares
    req = request(service)
    plan = service.delegation_preview(req)
    service.store_path.write_bytes(service.store_path.read_bytes() + b' ')
    with pytest.raises(RevisionConflict):
        service.delegation_preview(req)
    with pytest.raises(RevisionConflict):
        service.apply(plan['plan_id'])
    # Even an OFF/NOOP plan loses authority if the installed reader is replaced.
    req = request(service, {QA['id']: OFF}, False)
    plan = service.delegation_preview(req)
    installed = service.root / 'plugins/model-router/model_router/native_delegation.py'
    installed.write_text('CUSTOM_SLOT_POLICY_SCHEMA = 1\n# legacy reader, no v3 implementation\n', encoding='utf-8')
    dto = native_service.status(service, 'default')
    assert dto['custom_slot_policy_supported'] is False
    req['updates'][0]['expected_digest'] = dto['digest']
    with pytest.raises(ValueError, match='unsupported'):
        service.delegation_preview(req)
    with pytest.raises(RevisionConflict):
        service.apply(plan['plan_id'])
    assert not calls


def test_saved_chain_remains_visible_and_is_not_rewritten_after_store_hash_changes(spares):
    service, calls, writer = spares
    assert apply(service, request(service))['status'] == 'applied'
    before = service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY)
    service.store_path.write_bytes(service.store_path.read_bytes() + b' ')
    dto = native_service.status(service, 'default')
    assert dto['custom_slot_policy'] == {QA['id']: ON, DOC['id']: OFF}
    assert 'custom_slot_policy_definition_expired' not in dto['warnings']
    assert apply(service, request(service, {DOC['id']: ON}))['status'] == 'applied'
    kept = service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY)
    assert kept['custom_fallbacks'][QA['id']] == before['custom_fallbacks'][QA['id']]
    assert apply(service, request(service))['status'] == 'no_change'
    assert service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY) == kept
    assert native_service.status(service, 'default')['custom_slot_policy'][QA['id']] == ON
    kept['custom_fallbacks'][QA['id']]['definition_ref'] = 'PRIVATE_CORRUPT_REF'
    writer('default', ns.KEY_POLICY, kept)
    dto = native_service.status(service, 'default')
    assert dto['editable'] is False and dto['custom_slot_policy'][QA['id']] == {'mode': 'custom'}
    assert 'PRIVATE_CORRUPT_REF' not in json.dumps(dto) and '"consent"' not in json.dumps(dto)


def test_ambiguous_custom_write_is_partial_not_retried(spares, monkeypatch):
    service, calls, writer = spares
    def corrupt(name, key, value):
        value = copy.deepcopy(value)
        value['custom_fallbacks'][QA['id']]['consent']['additional_cost'] = 1  # compares equal to True in Python
        writer(name, key, value)
    monkeypatch.setattr(service, 'writer', corrupt)
    receipt = apply(service, request(service))
    assert receipt['status'] == 'partial' and receipt['applied'] == []
    assert receipt['remaining'] == [{'profile': 'default', 'key': ns.KEY_POLICY}] and len(calls) == 1


@pytest.mark.parametrize('backend,provider', [('model-router', nd.ModelRouterProvider), ('model-router-auto', nd.ModelRouterAutoProvider)])
def test_dispatch_keeps_primary_and_exact_saved_chain_after_unrelated_store_changes(tmp_path, monkeypatch, backend, provider):
    service, _, _ = setup(tmp_path, monkeypatch)
    current = service._load_store()
    assert current is not None
    plan = service.custom_slots_preview({'expected_revision': current['revision'], 'custom_slots': [QA, DOC]})
    service.apply(plan['plan_id'])
    monkeypatch.setattr('hermes_constants.get_hermes_home', lambda: service.root)
    monkeypatch.setattr('model_router.native_watchdog.verify_routed_binding', lambda *a: True)
    stored, _, refs = service._custom_slot_snapshot()
    assert stored is not None
    refs.update(ns.slot_generation_refs(stored[GENERATION_FIELD]))
    block = custom_block(backend=backend, refs=refs)
    key = ns.KEY_AUTO_POLICY if backend == 'model-router-auto' else ns.KEY_POLICY
    from test_native_service import put_path
    from model_router.yaml_compat import yaml
    path = service.root / 'config.yaml'
    cfg = yaml.safe_load(path.read_bytes())
    put_path(cfg, ns.KEY_BACKEND, backend)
    put_path(cfg, key, block)
    path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
    router = provider(service.root, lambda: service)
    def run(purpose):
        return router.route_task({'purpose': purpose, 'execution': 'model', 'goal': 'fixture task'}, {'backends': {backend: block}})
    initial = run(QA['id'])
    assert initial['fallback_providers'] == ON['chain']
    assert run(DOC['id'])['fallback_providers'] == [] and run('plan')['fallback_providers'] == []
    original = service.store_path.read_bytes()
    service.store_path.write_bytes(original + b' ')
    assert run(QA['id']) == initial
    plan = service.custom_slots_preview({'expected_revision': json.loads(original)['revision'],
        'custom_slots': [QA, {**DOC, 'label': 'Unrelated edit'}]})
    assert service.apply(plan['plan_id'])['status'] == 'applied'
    assert run(QA['id']) == initial
    assert run(DOC['id'])['fallback_providers'] == []
    # The session's originating backend was dormant when the earlier primary was read.
    # The live policy becomes eligible only alongside the different primary.
    put_path(cfg, ns.KEY_BACKEND, 'default')
    path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
    native = service.native_route_config
    def interleaved_primary(profile, *, custom_spares=False):
        observed = native(profile, custom_spares=custom_spares)
        if not custom_spares:
            observed['slots'][QA['id']]['model'] = 'earlier-primary'
            put_path(cfg, ns.KEY_BACKEND, backend)
            path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
        return observed
    with monkeypatch.context() as m:
        m.setattr(service, 'native_route_config', interleaved_primary)
        assert run(QA['id']) == {**initial, 'model': 'earlier-primary', 'fallback_providers': []}
    assert run(QA['id']) == initial
    put_path(cfg, key, {k: v for k, v in block.items() if k != 'fallbacks'})
    path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
    assert run(QA['id']) == {**initial, 'fallback_providers': []}
    # An existing session still holds the old ON block; a live OFF must never resurrect it.
    put_path(cfg, key, ns.build_slot_policy_block('default', ns.default_slot_policy(), False, backend=backend))
    path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
    assert run(QA['id']) == {**initial, 'fallback_providers': []}
    stored_after_edit = service._load_store()
    assert stored_after_edit is not None
    revision = stored_after_edit['revision']
    removed = service.custom_slots_preview({'expected_revision': revision, 'custom_slots': [DOC]})
    assert service.apply(removed['plan_id'])['status'] == 'applied'
    with pytest.raises(DelegationRouteError):
        run(QA['id'])
    recreated = service.custom_slots_preview({'expected_revision': revision + 1, 'custom_slots': [QA, DOC]})
    assert service.apply(recreated['plan_id'])['status'] == 'applied'
    assert run(QA['id']) == {**initial, 'fallback_providers': []}
    # Restoring a profile after recreation must not revive the exact old ON row.
    put_path(cfg, key, block)
    path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
    assert run(QA['id']) == {**initial, 'fallback_providers': []}


@pytest.mark.parametrize('origin,key,when', [('default', ns.KEY_POLICY, 'preview'), ('p2', ns.KEY_AUTO_POLICY, 'preview'),
    ('p1', ns.KEY_POLICY, 'apply'), ('p1', ns.KEY_AUTO_POLICY, 'replace')])
def test_slot_deletion_refuses_dormant_or_concurrently_saved_spares(spares, monkeypatch, origin, key, when):
    service, calls, writer = spares
    original = service.store_path.read_bytes()
    remove = {'expected_revision': json.loads(original)['revision'], 'custom_slots': [DOC]}
    _, _, refs = service._custom_slot_snapshot()
    block = custom_block(backend='model-router-auto' if key == ns.KEY_AUTO_POLICY else 'model-router', origin=origin, refs=refs)
    if when == 'preview':
        writer(origin, key, block)
        with pytest.raises(RevisionConflict, match='revoke the custom spare'):
            service.custom_slots_preview(remove)
    else:
        plan = service.custom_slots_preview(remove)
        if when == 'apply':
            writer(origin, key, block)
        else:
            from model_router import service as mod
            atomic = mod._atomic_write
            def interleave(path, data, before_replace=None):
                if path == service.store_path:
                    writer(origin, key, block)
                return atomic(path, data, before_replace=before_replace)
            monkeypatch.setattr(mod, '_atomic_write', interleave)
        with pytest.raises(RevisionConflict, match='revoke the custom spare'):
            service.apply(plan['plan_id'])
    assert service.store_path.read_bytes() == original
    assert len(calls) == 1 and service._read_native_delegation_snapshot(origin).raw(key) == block


def test_recreated_slot_shows_but_does_not_adopt_an_old_spare_and_can_clear_it(spares):
    service, calls, writer = spares
    old = json.loads(service.store_path.read_bytes())
    deleted = service.custom_slots_preview({'expected_revision': old['revision'], 'custom_slots': [DOC]})
    assert service.apply(deleted['plan_id'])['status'] == 'applied'
    add = {'expected_revision': old['revision'] + 1, 'custom_slots': [QA, DOC]}
    plan = service.custom_slots_preview(add)
    assert service.apply(plan['plan_id'])['status'] == 'applied'
    orphan = custom_block()
    writer('default', ns.KEY_POLICY, orphan)
    dto = native_service.status(service, 'default')
    assert dto['inactive_custom_spares'] == {'model-router': [QA['id']], 'model-router-auto': []}
    assert dto['custom_slot_policy'][QA['id']] == ON
    for chain in (ON['chain'][1:], ON['chain']):
        with pytest.raises(ValueError, match='clear the inactive'):
            service.delegation_preview(request(service, {QA['id']: {**ON, 'chain': chain}}))
    with pytest.raises(ValueError, match='explicitly name exactly'):
        service.delegation_preview(request(service, {QA['id']: OFF}, False))
    cleanup = request(service, {QA['id']: OFF}, False, clear_inactive_custom_spares=[QA['id']])
    batch = {**cleanup, 'updates': [*cleanup['updates'], *request(service, {QA['id']: OFF}, False, profile='p1')['updates']]}
    with pytest.raises(ValueError, match='one explicit target'):
        service.delegation_preview(batch)
    assert service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY) == orphan
    plan = service.delegation_preview(cleanup)
    plan_file = service.store_path.parent / 'plans' / (plan['plan_id'] + '.json')
    payload = json.loads(plan_file.read_bytes())
    del payload['records'][0]['inactive_cleanup']
    plan_file.write_text(json.dumps(payload), encoding='utf-8')
    with pytest.raises(RevisionConflict, match='does not match the planned removal'):
        service.apply(plan['plan_id'])
    assert service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY) == orphan
    assert apply(service, cleanup)['status'] == 'applied'
    status = native_service.status(service, 'default')
    assert status['custom_slot_policy'][QA['id']] == OFF
    assert not status['inactive_custom_spares']['model-router']
    assert apply(service, request(service))['status'] == 'applied'
    stored = service._load_store()
    assert stored is not None
    active = service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY)['custom_fallbacks'][QA['id']]
    assert active['definition_ref'] == ns.slot_generation_refs(stored[GENERATION_FIELD])[QA['id']]


def test_full_restored_policy_can_clear_exact_orphan_and_save_active_chain_together(spares):
    service, calls, writer = spares
    orphan_ids = [f'custom:old-{i}' for i in range(4)]
    definitions = [{'id': slot, 'label': slot, 'description': 'fixture'} for slot in orphan_ids]
    archived = custom_block(patch=dict.fromkeys(orphan_ids, ON), refs=ns.custom_definition_refs(17, 'a' * 64, definitions))
    writer('default', ns.KEY_POLICY, archived)
    dto = native_service.status(service, 'default')
    assert all(dto['custom_slot_policy'][slot] == ON for slot in orphan_ids)
    assert set(orphan_ids) <= dto['custom_row_digests']['model-router'].keys()
    with pytest.raises(ValueError, match='remove unused'):
        service.delegation_preview(request(service))
    for edit in ({orphan_ids[0]: ON}, {'custom:absent': OFF}):
        with pytest.raises(ValueError, match='permit OFF only'):
            service.delegation_preview(request(service, edit, cost=ON in edit.values()))
    assert len(calls) == 1
    with pytest.raises(ValueError, match='explicitly name exactly'):
        service.delegation_preview(request(service, {orphan_ids[0]: OFF, QA['id']: ON}))
    assert apply(service, request(service, {orphan_ids[0]: OFF, QA['id']: ON},
                                  clear_inactive_custom_spares=[orphan_ids[0]]))['status'] == 'applied'
    stored = service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY)['custom_fallbacks']
    assert set(stored) == {QA['id'], *orphan_ids[1:]}
    assert all(stored[slot] == archived['custom_fallbacks'][slot] for slot in orphan_ids[1:])


def test_plan_with_a_rebound_but_noncurrent_reference_is_refused(spares):
    service, calls, _ = spares
    plan = service.delegation_preview(request(service))
    path = service.store_path.parent / 'plans' / (plan['plan_id'] + '.json')
    records = json.loads(path.read_bytes())
    records['records'][0]['after'][ns.KEY_POLICY] = custom_block(refs={QA['id']: 'snapshot:' + '0' * 64})
    path.write_text(json.dumps(records), encoding='utf-8')
    with pytest.raises(RevisionConflict, match='current definition'):
        service.apply(plan['plan_id'])
    assert not calls


def test_inflight_root_definition_change_never_exposes_an_editable_new_grant(spares, monkeypatch):
    service, calls, _ = spares
    status = native_service.status
    def interleaved(svc, profile, **options):
        if profile == 'default' and 'display_store' in options:
            value = json.loads(svc.store_path.read_bytes())
            value['custom_slots'][0]['label'] = 'Changed at same revision'
            svc.store_path.write_text(json.dumps(value), encoding='utf-8')
        return status(svc, profile, **options)
    monkeypatch.setattr(native_service, 'status', interleaved)
    result = service.status(paged=True, profiles=['default'])
    assert result['slot_capabilities']['custom_slots'][0] == QA
    assert result['store_sha256'] is None  # Readable, never a new grant or a save checkpoint.
    dto = result['profiles'][0]['native_delegation']
    assert not dto['editable'] and not dto['custom_slot_policy_supported'] and not calls


def test_dormant_custom_auto_spare_blocks_first_use_selection(spares):
    from test_initial_setup import config, write_config
    service, calls, _ = spares
    value = config(service)
    del value['delegation']['backend']
    _, _, refs = service._custom_slot_snapshot()
    value['delegation']['backends']['model-router-auto'] = custom_block(backend='model-router-auto', refs=refs)
    write_config(service, value)
    # Check the exact reason, rather than passing on some unrelated missing-fixture prerequisite.
    with pytest.raises(ValueError, match='does not activate existing continuation'):
        native_service._initial_observation(service, 'default', readiness={'identity': 'b' * 64,
            'managed_selection': False, 'explicit_opt_out': False, 'state': 'ready'})
    assert not calls and config(service) == value


def test_a_custom_patch_cannot_change_the_delegation_method(spares):
    service, calls, writer = spares
    with pytest.raises(ValueError, match='cannot change the delegation method'):
        service.delegation_preview(request(service, backend='model-router-auto'))


@pytest.mark.parametrize('backend', ['model-router', 'model-router-auto'])
def test_a_custom_patch_cannot_be_combined_with_a_full_slot_policy(spares, backend):
    service, calls, writer = spares
    writer('default', ns.KEY_BACKEND, backend)
    with pytest.raises(ValueError, match='cannot be combined with a full slot policy'):
        service.delegation_preview(request(service, slot_policy=ns.default_slot_policy()))


def test_custom_spares_can_be_saved_to_multiple_profiles(spares):
    service, calls, writer = spares
    package = service._profile_home('p1') / 'plugins/model-router/model_router'
    package.mkdir(parents=True, exist_ok=True)
    (package / 'service.py').write_bytes(Path(native_service.__file__).with_name('service.py').read_bytes())
    writer('p1', ns.KEY_BACKEND, 'model-router')
    updates = []
    for profile in ('default', 'p1'):
        dto = native_service.status(service, profile)
        updates.append({'profile': profile, 'expected_digest': dto['digest'], 'allow_additional_cost': True,
                        'custom_slot_policy_patch': {QA['id']: ON}})
    req = {'partial_save_schema': 1, 'custom_slot_policy_schema': 1,
           'expected_revision': service._load_store()['revision'], 'updates': updates}
    plan = service.delegation_preview(req)
    assert sorted(change['profile'] for change in plan['changes']) == ['default', 'p1']
    assert service.apply(plan['plan_id'])['status'] == 'applied'
    for profile in ('default', 'p1'):
        raw = service._read_native_delegation_snapshot(profile).raw(ns.KEY_POLICY)
        assert raw['schema'] == 3 and QA['id'] in raw['custom_fallbacks']


def test_a_custom_patch_cannot_hide_a_builtin_v3_change_from_the_active_boundary(spares):
    service, calls, writer = spares
    package = service._profile_home('p1') / 'plugins/model-router/model_router'
    package.mkdir(parents=True, exist_ok=True)
    (package / 'service.py').write_bytes(Path(native_service.__file__).with_name('service.py').read_bytes())
    writer('p1', ns.KEY_BACKEND, 'model-router')
    updates = []
    for profile in ('default', 'p1'):
        dto = native_service.status(service, profile)
        update = {'profile': profile, 'expected_digest': dto['digest'], 'allow_additional_cost': True,
                  'custom_slot_policy_patch': {QA['id']: ON}}
        if profile == 'p1':
            update['slot_policy_patch'] = {'design': {'mode': 'custom', 'chain': [{'provider': 'fixture', 'model': 'builtin'}]}}
        updates.append(update)
    req = {'partial_save_schema': 1, 'custom_slot_policy_schema': 1,
           'expected_revision': service._load_store()['revision'], 'updates': updates}
    with pytest.raises((ValueError, RevisionConflict), match='built-in v3'):
        service.delegation_preview(req)


@pytest.mark.parametrize('backend', ['model-router', 'model-router-auto'])
@pytest.mark.parametrize('entry', [OFF, {'mode': 'custom', 'chain': ON['chain'][:1]}], ids=['remove-all', 'remove-one'])
def test_builtin_v3_batch_preserves_each_targets_custom_approval(spares, backend, entry):
    service, calls, writer = spares
    package = service._profile_home('p1') / 'plugins/model-router/model_router'
    package.mkdir(parents=True, exist_ok=True)
    (package / 'service.py').write_bytes(Path(native_service.__file__).with_name('service.py').read_bytes())
    policy_key = ns.KEY_AUTO_POLICY if backend == 'model-router-auto' else ns.KEY_POLICY
    originals = {}
    for profile in ('default', 'p1'):
        writer(profile, ns.KEY_BACKEND, backend)
        old = ns.build_slot_policy_block(profile, {**ns.default_slot_policy(), 'design': ON, 'code-complex': ON}, True, backend=backend)
        # Intentionally stale but internally valid custom consent must not be renewed by a builtin edit.
        old = custom_block(old, backend=backend, origin=profile)
        writer(profile, policy_key, old)
        originals[profile] = copy.deepcopy(old)
    calls.clear()
    updates = [{'profile': profile, 'expected_digest': native_service.status(service, profile)['digest'],
                'allow_additional_cost': entry['mode'] == 'custom', 'slot_policy_patch': {'design': entry}}
               for profile in ('default', 'p1')]
    req = {'partial_save_schema': 1, 'custom_slot_policy_schema': 1, 'builtin_v3_batch_schema': 1,
           'expected_revision': service._load_store()['revision'], 'updates': updates}
    plan = service.delegation_preview(req)
    assert service.apply(plan['plan_id'])['status'] == 'applied'
    for profile in ('default', 'p1'):
        after = service._read_native_delegation_snapshot(profile).raw(policy_key)
        assert after['custom_fallbacks'] == originals[profile]['custom_fallbacks']
        assert after['fallbacks']['code-complex'] == originals[profile]['fallbacks']['code-complex']
        assert after['fallbacks']['design']['chain'] == entry['chain']
        assert after['fallbacks']['design']['mode'] == entry['mode']
    assert sorted(set(profile for profile, *_ in calls)) == ['default', 'p1']


@pytest.mark.parametrize('marker', [True, 1.0, '1', None, 2])
def test_builtin_v3_batch_marker_is_literal(spares, marker):
    service, calls, _ = spares
    req = request(service)
    req['builtin_v3_batch_schema'] = marker
    with pytest.raises(ValueError, match='built-in v3 batch'):
        service.delegation_preview(req)
    assert not calls


def test_builtin_v3_batch_never_accepts_a_custom_patch(spares):
    service, calls, _ = spares
    req = request(service)
    req['builtin_v3_batch_schema'] = 1
    with pytest.raises(ValueError, match='preserve custom policies'):
        service.delegation_preview(req)
    assert not calls



def test_builtin_batch_apply_refuses_custom_map_changed_inside_plan(spares):
    service, calls, writer = spares
    old = custom_block(ns.build_slot_policy_block('default', {**ns.default_slot_policy(), 'design': ON}, True))
    writer('default', ns.KEY_POLICY, old)
    dto = native_service.status(service, 'default')
    req = {'partial_save_schema': 1, 'custom_slot_policy_schema': 1, 'builtin_v3_batch_schema': 1,
           'expected_revision': service._load_store()['revision'], 'updates': [
               {'profile': 'default', 'expected_digest': dto['digest'],
                'allow_additional_cost': False, 'slot_policy_patch': {'design': OFF}}]}
    planned = service.delegation_preview(req)
    path = service.store_path.parent / 'plans' / (planned['plan_id'] + '.json')
    plan = json.loads(path.read_text(encoding='utf-8'))
    # A structurally valid but unsubmitted custom revocation is not authorized by the built-in marker.
    plan['records'][0]['after'][ns.KEY_POLICY].pop('custom_fallbacks')
    plan['records'][0]['after'][ns.KEY_POLICY]['schema'] = 2
    path.write_text(json.dumps(plan), encoding='utf-8')
    calls.clear()
    with pytest.raises(RevisionConflict, match='unsubmitted custom policy'):
        service.apply(planned['plan_id'])
    assert not calls
    assert service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY) == old


def test_row_fingerprint_binds_exact_saved_row_not_display_order_or_store(spares):
    service, _, writer = spares
    def dto():
        return native_service.status(service, 'default')
    def tokens():
        return dto()['custom_row_digests']['model-router']
    absent = tokens()
    assert absent[QA['id']] != absent[DOC['id']]
    assert dto()['custom_row_digests']['model-router-auto'][QA['id']] != absent[QA['id']]
    first = {}
    for ref in ('a', 'b'):
        refs = ns.custom_definition_refs(900, ref * 64, [QA, DOC])
        raw = custom_block(refs=refs, patch={QA['id']: ON})
        writer('default', ns.KEY_POLICY, raw)
        assert dto()['custom_slot_policy'][QA['id']] == ON  # equal projection, distinct raw receipt
        assert tokens()[QA['id']] == digest(['default', 'model-router', QA['id'], raw['custom_fallbacks'][QA['id']]])
        assert tokens()[DOC['id']] == absent[DOC['id']]
        if ref == 'a':
            first = tokens()
            service.store_path.write_bytes(service.store_path.read_bytes() + b' ')
            assert tokens() == first
        else:
            assert tokens()[QA['id']] != first[QA['id']]


def test_unified_checkpoints_and_effective_readback_across_narrow_transactions(spares):
    service, _, writer = spares
    # One untouched selection and its old save receipt must survive all five writes.
    writer('default', ns.KEY_POLICY, custom_block(patch={DOC['id']: ON}))
    original = service._read_native_delegation_snapshot('default').raw(ns.KEY_POLICY)['custom_fallbacks'][DOC['id']]
    status = service.status()
    assert status['slot_capabilities']['unified_save_schema'] == 1
    checkpoint = {key: status[key] for key in ('revision', 'store_sha256')}
    assert checkpoint['store_sha256'] == hashlib.sha256(service.store_path.read_bytes()).hexdigest()
    row = next(item for item in status['profiles'] if item['name'] == 'default')
    method = 'model-router'
    raw = row['native_delegation']['custom_row_digests'][method].copy()
    def step(preview, body):
        body.update(expected_revision=checkpoint['revision'], expected_store_sha256=checkpoint['store_sha256'],
                    expected_base_identity=status['readiness_context']['base_identity'])
        with pytest.raises(RevisionConflict, match='installation'):
            preview(dict(body, expected_base_identity='f' * 64))
        with pytest.raises(RevisionConflict):
            preview(dict(body, expected_store_sha256='0' * 64))
        receipt = service.apply(preview(body)['plan_id'])
        assert receipt['status'] in ('applied', 'no_change'), receipt
        checkpoint.update({key: receipt[key] for key in checkpoint})
        assert checkpoint == {'revision': service._load_store()['revision'],
                              'store_sha256': hashlib.sha256(service.store_path.read_bytes()).hexdigest()}
        return receipt
    builtin = {'partial_save_schema': 1, 'custom_slot_policy_schema': 1, 'builtin_v3_batch_schema': 1,
               'updates': [{'profile': 'default', 'expected_digest': row['native_delegation']['digest'],
                            'slot_policy_patch': {'design': ON}, 'allow_additional_cost': True}]}
    step(service.delegation_preview, builtin)
    common = {'partial_save_schema': 1, 'model_settings_schema': 1, 'profile': 'default',
              'routing_profiles': [item['name'] for item in status['profiles'] if item['routing']['enabled']],
              'routing': {'enabled': row['routing']['enabled']}}
    route = {**row['models']['main'], 'model': 'new-main'}
    step(service.preview, {**common, 'save_scope': 'models', 'models': {'main': route}, 'model_targets': ['default'],
                           'routing_targets': [], 'expected': [{'profile': 'default', 'models': {'main': row['models']['main']},
                                                               'actual_models': {'main': row['actual_models']['main']}}]})
    step(service.preview, {**common, 'save_scope': 'routing', 'models': {}, 'model_targets': [], 'routing_targets': ['default'],
                           'routing': {**common['routing'], 'slots': {'design': {'follow': 'custom', 'custom': {**route, 'model': 'slot-model'}}}}})
    step(service.fallback_preview, {'updates': [{'profile': 'default', 'native_fallback': {'enabled': True, 'chain': ON['chain']},
                                                'auxiliary_fallback': {'title': ON['chain']}}],
                                    'confirmations': [{'profile': 'default', 'scope': scope, 'allow_additional_cost': True,
                                                       'allow_task_rerun': False} for scope in ('native', 'auxiliary')]})
    before = native_service.status(service, 'default')
    assert before['custom_row_digests'][method] == raw
    step(service.delegation_preview, request(service, backend=method, allow_profile_access=False))
    after = service._read_native_delegation_snapshot('default')
    for block in (after.raw(ns.KEY_POLICY), after.effective(ns.KEY_POLICY)):
        assert block['custom_fallbacks'][DOC['id']] == original
        expected_ref = ns.custom_definition_refs(checkpoint['revision'], checkpoint['store_sha256'], [QA, DOC])[QA['id']]
        assert block['custom_fallbacks'][QA['id']]['definition_ref'] == expected_ref
    assert native_service.status(service, 'default')['custom_slot_policy'] == {QA['id']: ON, DOC['id']: ON}
    assert step(service.delegation_preview, request(service))['status'] == 'no_change'



def test_external_same_revision_bytes_during_store_apply_are_not_issued_as_a_checkpoint(spares, monkeypatch):
    service, _, _ = spares
    status = service.status()
    old_write = service._write_key
    def interleaved(*args, **kwargs):
        old_write(*args, **kwargs)
        service.store_path.write_bytes(service.store_path.read_bytes() + b' ')
    monkeypatch.setattr(service, '_write_key', interleaved)
    body = {'expected_revision': status['revision'], 'expected_store_sha256': status['store_sha256'],
            'updates': [{'profile': 'default', 'native_fallback': {'enabled': True, 'chain': ON['chain']}}],
            'confirmations': [{'profile': 'default', 'scope': 'native', 'allow_additional_cost': True, 'allow_task_rerun': False}]}
    receipt = service.apply(service.fallback_preview(body)['plan_id'])
    assert receipt['status'] == 'partial' and 'store_sha256' not in receipt


@pytest.fixture
def excluded_origin(spares):
    service, calls, writer = spares
    for name in ('p1', 'p2'):
        package = service._profile_home(name) / 'plugins/model-router/model_router'
        (package / 'service.py').write_bytes(Path(native_service.__file__).with_name('service.py').read_bytes())
        writer(name, ns.KEY_BACKEND, 'model-router')
    writer('p1', ns.KEY_POLICY, custom_block(origin='p1'))  # original receipt from a different revision
    body = request(service, backend='model-router', allow_profile_access=False)
    body['updates'] += request(service, profile='p2')['updates']
    body['expected_origin'] = {'profile': 'p1', 'digest': native_service.status(service, 'p1')['digest']}
    calls.clear()
    return service, calls, writer, body


def test_guarded_custom_save_leaves_excluded_origin_untouched(excluded_origin):
    service, calls, _, body = excluded_origin
    path = service._profile_home('p1') / 'config.yaml'
    before = path.read_bytes()
    assert apply(service, body)['status'] == 'applied'
    assert [(name, key) for name, key, _ in calls] == [('default', ns.KEY_POLICY), ('p2', ns.KEY_POLICY)]
    assert path.read_bytes() == before
    for profile in ('default', 'p2'):
        assert native_service.status(service, profile)['custom_slot_policy'][QA['id']] == ON


@pytest.mark.parametrize('change', ['raw-row', 'deleted', 'code', 'provenance'])
def test_excluded_origin_changed_after_preview_blocks_all_writes(excluded_origin, monkeypatch, change):
    from dataclasses import replace
    service, calls, writer, body = excluded_origin
    plan = service.delegation_preview(body)
    home = service._profile_home('p1')
    if change == 'raw-row':
        writer('p1', ns.KEY_POLICY, custom_block(origin='p1', patch={QA['id']: {**ON, 'chain': ON['chain'][::-1]}}))
        dto = native_service.status(service, 'p1')
        assert dto['custom_slot_policy'][QA['id']]['chain'] == ON['chain'][::-1]
        assert dto['digest'] != body['expected_origin']['digest']
        body['expected_origin']['digest'] = dto['digest']  # cannot rebase the issued plan
    elif change == 'deleted':
        (home / 'config.yaml').unlink()
    elif change == 'code':
        installed = home / 'plugins/model-router/model_router/service.py'
        installed.write_bytes(installed.read_bytes() + b' ')
    else:
        read = service._read_native_delegation_snapshot
        def changed_provenance(name):
            snapshot = read(name)
            return replace(snapshot, managed_signature='new-provenance') if name == 'p1' else snapshot
        monkeypatch.setattr(service, '_read_native_delegation_snapshot', changed_provenance)
    calls.clear()
    with pytest.raises(RevisionConflict, match='p1: custom spare origin'):
        service.apply(plan['plan_id'])
    assert not calls


def test_origin_must_still_match_at_plan_publication(excluded_origin, monkeypatch):
    from model_router import service as mod
    service, calls, writer, body = excluded_origin
    plans = service.store_path.parent / 'plans'
    before = set(plans.iterdir())
    atomic = mod._atomic_write
    def interleaved(path, data, before_replace=None):
        if path.parent == plans:
            writer('p1', ns.KEY_POLICY, custom_block(origin='p1', patch={DOC['id']: ON}))
        return atomic(path, data, before_replace=before_replace)
    monkeypatch.setattr(mod, '_atomic_write', interleaved)
    with pytest.raises(RevisionConflict, match='p1: custom spare origin'):
        service.delegation_preview(body)
    assert set(plans.iterdir()) == before
    assert [name for name, _, _ in calls] == ['p1']  # only the simulated external edit


@pytest.mark.parametrize('completed', [0, 1, 2], ids=['before-first', 'between-targets', 'after-last'])
def test_excluded_origin_change_at_write_boundaries(excluded_origin, monkeypatch, completed):
    service, calls, writer, body = excluded_origin
    plan = service.delegation_preview(body)
    def edit_origin():
        writer('p1', ns.KEY_POLICY, custom_block(origin='p1', patch={DOC['id']: ON}))
    if completed == 0:
        # Interleave after complete preflight, during the first target's own just-in-time fence.
        check = native_service._check_custom_record
        def interleaved(*args, **kwargs):
            check(*args, **kwargs)
            if not kwargs.get('validate_rows'):
                edit_origin()
        monkeypatch.setattr(native_service, '_check_custom_record', interleaved)
        with pytest.raises(RevisionConflict, match='p1: custom spare origin'):
            service.apply(plan['plan_id'])
    else:
        def write_then_edit(profile, key, value):
            writer(profile, key, value)
            if len(calls) == completed:
                edit_origin()
        monkeypatch.setattr(service, 'writer', write_then_edit)
        receipt = service.apply(plan['plan_id'])
        rows = [{'profile': name, 'key': ns.KEY_POLICY} for name in ('default', 'p2')]
        assert receipt['status'] == 'partial' and 'store_sha256' not in receipt
        assert receipt['applied'] == rows[:completed] and receipt['remaining'] == rows[completed:]
    assert [(p, k) for p, k, _ in calls] == [(p, ns.KEY_POLICY) for p in [*('default', 'p2')[:completed], 'p1']]
    for i, name in enumerate(('default', 'p2')):
        assert native_service.status(service, name)['custom_slot_policy'][QA['id']] == (ON if i < completed else OFF)


def test_origin_guard_wire_is_strict_and_custom_only(excluded_origin):
    service, calls, _, body = excluded_origin
    good = body['expected_origin']
    for bad in (None, False, [], 'p1', {}, {'digest': good['digest']}, {'profile': 'p1'}, dict(good, extra=True),
                *(dict(good, profile=p) for p in ([], 1, 'P1', ' p1', '../p1', 'default', 'p2')),
                *(dict(good, digest=d) for d in (None, True, 123, 'a' * 63, 'A' * 64, 'a' * 64 + '\n'))):
        with pytest.raises(ValueError, match='expected_origin'):
            service.delegation_preview(dict(body, expected_origin=bad))
    with pytest.raises(RevisionConflict, match='missing: custom spare origin'):
        service.delegation_preview(dict(body, expected_origin=dict(good, profile='missing')))
    base = body['updates'][0]
    without_custom = {k: v for k, v in base.items() if k not in ('custom_slot_policy_patch', 'allow_additional_cost')}
    for bad in ({k: v for k, v in body.items() if k != 'custom_slot_policy_schema'}, dict(body, builtin_v3_batch_schema=1),
                *(dict(body, updates=[body['updates'][1], update]) for update in (
                    without_custom, dict(without_custom, slot_policy_patch={'design': ON}, allow_additional_cost=True),
                    dict(base, slot_policy_patch={'design': ON}), dict(base, profile_routes={'profiles': [], 'default': None})))):
        with pytest.raises(ValueError, match='expected_origin'):
            service.delegation_preview(bad)
    assert not calls
