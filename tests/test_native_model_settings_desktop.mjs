import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

// Hermes-native model settings (status `model_settings_schema: 1`) through the real RouterPage
// handlers with in-memory hooks and a fake transport only. No DOM, profile, settings or Hermes write.
const source = readFileSync(new URL('../desktop/plugin.js', import.meta.url), 'utf8')
const route = (provider, model, reasoning) => ({ provider, model, reasoning })
const slotIds = ['design', 'code-complex', 'code-simple', 'verify-simple', 'verify-complex', 'computer-use', 'advise']
const offSlots = () => Object.fromEntries(slotIds.map(id => [id, { mode: 'off', chain: [] }]))
const declarations = () => Object.fromEntries(slotIds.map(id => [id, { follow: 'main', custom: null }]))
const role = (state = 'verified', source = 'explicit', editable = true, reason = '') => ({ state, source, editable, reason })
const nativeFallback = () => ({ managed: true, editable: true, enabled: false, chain: [], actual_chain: [], drift: false, warnings: [], consent: null })
const rowModels = name => ({
  main: route('openai-codex', `${name}-main`, 'medium'),
  delegation: route('openai-codex', `${name}-delegate`, 'max'),
  compression: route('openai-codex', `${name}-compression`, 'medium'),
  title: route('openai-codex', `${name}-main`, 'medium')
})
// One native projection for `models` and `actual_models`; the title role is inherited from main.
const nativeRow = name => ({ name, models: rowModels(name), actual_models: rowModels(name),
  model_roles: { main: role(), delegation: role(), compression: role(), title: role('verified', 'inherited') },
  routing: { enabled: name === 'claire', slots: {} },
  drift: [], slots: { schema: 1, capable: true, stored: [], declarations: declarations() },
  fallbacks: { native: nativeFallback() },
  native_delegation: { schema: 1, supported: true, editable: true, backend: 'default', digest: 'a'.repeat(64),
    slot_policy: offSlots(), auto_slot_policy: offSlots(), policy_schema: 0, auto_policy_schema: 0, slot_policy_supported: true,
    profile_routes: { profiles: [], default: null }, role_intro_inheritance: { schema: 1, supported: true, code_identity: 'e'.repeat(64), activation: 'new_session_or_supported_rebuild' }, warnings: [] },
  role_intro: { schema: 1, state: 'available', default_description: `Role of ${name}`, default_source: 'profile_metadata', description_auto: false, digest: 'f'.repeat(64) } })
const nativeStatus = () => ({ model_settings_schema: 1, revision: 7, current_profile: 'claire', recent_apply: null,
  readiness_context: { schema: 1, base_identity: 'd'.repeat(64), source_profile: 'claire', release: null },
  fallback_capabilities: { native_trigger: 'hermes_runtime', native_execution: 'continue_conversation', native_reasoning: 'profile_overrides' },
  slot_capabilities: { schema: 1, slots: slotIds, purposes: {}, follows: ['main', 'custom'], blocking_profiles: [] },
  profiles: ['default', 'claire', 'other'].map(nativeRow) })
// The same rows from a service before Hermes-native model settings: no root key, no role metadata.
const olderStatus = () => {
  const data = nativeStatus()
  delete data.model_settings_schema
  for (const row of data.profiles) delete row.model_roles
  return data
}

function* walk(node) {
  if (Array.isArray(node)) { for (const item of node) yield* walk(item); return }
  if (!node || typeof node !== 'object') return
  yield node
  yield* walk(node.props?.children)
}
function text(node) {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(text).join(' ')
  return node?.props ? text(node.props.children) : ''
}
function setupStorage() {
  const values = new Map()
  return { get(key, fallback = null) { return values.has(key) ? structuredClone(values.get(key)) : fallback }, set(key, value) { values.set(key, structuredClone(value)) } }
}
function harness(initial = nativeStatus()) {
  const pluginContext = { storage: setupStorage() }
  let data = structuredClone(initial), cursor = 0, dirty = false, tree
  const hooks = [], effects = [], calls = [], cleanups = new Map()
  const state = Object.fromEntries(Object.entries({ profile: 'claire', connectionId: 'local', gateway: 'open' })
    .map(([key, value]) => [key, { value, get() { return this.value } }]))
  const plans = new Map(), applied = []
  let sequence = 0, onWire = null
  let responder = (operation, body) => {
    if (initial.slot_capabilities?.unified_save_schema !== 1) return operation === 'apply' ? { status: 'applied', revision: 8 } : { plan_id: `${operation}-plan`, changes: [], warnings: [] }
    if (operation !== 'apply') {
      if (body.expected_base_identity) assert.equal(body.expected_base_identity, data.readiness_context.base_identity)
      assert.equal(body.expected_revision, data.revision)
      assert.equal(body.expected_store_sha256, data.store_sha256)
      for (const update of operation === 'delegation-preview' ? body.updates : []) {
        assert.equal(update.expected_digest, data.profiles.find(row => row.name === update.profile).native_delegation.digest)
      }
      const id = `plan-${++sequence}`
      plans.set(id, { operation, body })
      return { plan_id: id, changes: [] }
    }
    const plan = plans.get(body.plan_id)
    assert.ok(plan, 'apply consumes an issued plan exactly once'); plans.delete(body.plan_id)
    assert.equal(plan.body.expected_store_sha256, data.store_sha256)
    assert.equal(plan.body.expected_revision, data.revision)
    if (plan.operation === 'delegation-preview') {
      for (const u of plan.body.updates) {
        const dto = data.profiles.find(row => row.name === u.profile).native_delegation
        assert.equal(u.expected_digest, dto.digest)
        if (u.backend) dto.backend = u.backend
        const auto = dto.backend === 'model-router-auto'
        Object.assign(dto[auto ? 'auto_slot_policy' : 'slot_policy'], u.slot_policy_patch || u.slot_policy)
        for (const [id, value] of Object.entries(u.custom_slot_policy_patch || {})) {
          dto[auto ? 'auto_custom_slot_policy' : 'custom_slot_policy'][id] = structuredClone(value)
          dto.custom_row_digests[dto.backend][id] = sequence.toString(16).padStart(64, '0')
        }
        dto.digest = sequence.toString(16).padStart(64, '0')
      }
    } else {
      data.revision++; data.store_sha256 = data.revision.toString(16).padStart(64, '0')
      for (const row of data.profiles) row.native_delegation.digest = data.store_sha256
      if (plan.body.save_scope === 'models') for (const name of plan.body.model_targets) {
        const row = data.profiles.find(item => item.name === name)
        for (const [role, value] of Object.entries(plan.body.models)) setRole(row, role, value)
      }
    }
    applied.push(plan)
    return { status: 'applied', revision: data.revision, store_sha256: data.store_sha256, plan_id: body.plan_id }
  }
  const host = { state, request: async (method, args) => {
    const index = args.argv.indexOf('model-router'), operation = args.argv[index + 1]
    const body = JSON.parse(args.argv.at(-1))
    calls.push({ method, operation, body })
    const run = () => operation === 'status' ? structuredClone(data) : responder(operation, body)
    const result = await (onWire ? onWire(operation, body, run) : run())
    return { code: 0, output: `MODEL_ROUTER_JSON:${JSON.stringify(result)}\n` }
  } }
  const gatewayInstance = { request: (method, args) => host.request(method, args) }
  host.getGateway = () => gatewayInstance
  host.profileRoutes = async () => ['default', 'claire', 'other'].map(profile => ({ mode: 'local', connectionId: 'local', profile, targetProfile: profile, primary: profile === 'claire' }))
  host.requestProfile = async (descriptor, method, args) => host.request(method, args)
  const useState = value => {
    const index = cursor++
    if (!(index in hooks)) hooks[index] = typeof value === 'function' ? value() : value
    return [hooks[index], next => {
      const resolved = typeof next === 'function' ? next(hooks[index]) : next
      if (!Object.is(hooks[index], resolved)) { hooks[index] = resolved; dirty = true }
    }]
  }
  const useRef = value => { const index = cursor++; return hooks[index] ??= { current: value } }
  const useEffect = (fn, deps) => {
    const index = cursor++, before = hooks[index]
    if (!before || !deps || deps.some((value, at) => !Object.is(value, before[at]))) {
      hooks[index] = deps; effects.push(() => {
        cleanups.get(index)?.()
        const cleanup = fn()
        if (typeof cleanup === 'function') cleanups.set(index, cleanup)
        else cleanups.delete(index)
      })
    }
  }
  const query = { get data() { return data }, isPending: false, isError: false, isFetching: false, refetch: async () => ({ data }) }
  const jsx = (type, props = {}) => typeof type === 'function' ? type(props) : { type, props }
  const imports = {}
  for (const match of source.matchAll(/import\s*\{([\s\S]*?)\}\s*from\s*['"][^'"]+['"]/g)) {
    for (const name of match[1].split(',').map(item => item.trim()).filter(Boolean)) imports[name] = name
  }
  Object.assign(imports, { DesktopSDK: {}, useState, useRef, useEffect, jsx, jsxs: jsx, host, useValue: atom => atom.get(), useQuery: () => query })
  const executable = source.replace(/import\s*\{[\s\S]*?\}\s*from\s*['"][^'"]+['"]\s*;?/g, '')
    .replace(/^import \* as DesktopSDK from '@hermes\/plugin-sdk'\s*$/m, '')
    .replace(/export default /g, 'const pluginDefinition = ').replace(/^export\s+/gm, '')
  const moduleApi = new Function(...Object.keys(imports), `${executable}\nreturn { RouterPage, pluginDefinition, refreshCleanModelState, pageExpectationsFor, buildPreviewBody }`)(...Object.values(imports))
  moduleApi.pluginDefinition.register({ ...pluginContext, registerSettingsPage() {}, registerMany() {} })
  const render = () => {
    for (let attempt = 0; attempt < 20; attempt++) {
      dirty = false; cursor = 0; tree = moduleApi.RouterPage({ ctx: pluginContext })
      for (const effect of effects.splice(0)) effect()
      if (!dirty) return tree
    }
    throw new Error('Hook render did not settle')
  }
  const find = predicate => { const node = [...walk(tree)].find(predicate); assert.ok(node, 'Control not found'); return node }
  const byId = id => find(node => node.props?.id === id)
  const flush = async () => { for (let at = 0; at < 300; at++) await Promise.resolve(); render() }
  render()
  return { calls, applied, storage: pluginContext.storage, intercept(fn) { onWire = fn }, api: moduleApi, render, byId, flush, get tree() { return tree }, data: () => data,
    setData(next) { data = next }, setResponder(fn) { responder = fn },
    click(id) { const node = byId(id); assert.ok(!node.props.disabled, `${id} should be enabled`); node.props.onClick(); render() },
    input(id, value) { byId(id).props.onChange({ target: { value } }); render() },
    check(id, checked) { const node = byId(id); assert.ok(!node.props.disabled, `${id} should be enabled`); node.props.onCheckedChange(checked); render() },
    selectValue(id) { return find(node => node.type === 'Select' && [...walk(node)].some(child => child.props?.id === id)).props.value },
    select(id, value) { find(node => node.type === 'Select' && [...walk(node)].some(child => child.props?.id === id)).props.onValueChange(value); render() } }
}
// An external change made somewhere else at the same store revision (Hermes config is not the store).
function changeElsewhere(h, edit) {
  const next = structuredClone(h.data())
  edit(next, name => next.profiles.find(row => row.name === name))
  h.setData(next); h.render()
}
const setRole = (row, roleId, value) => { row.models[roleId] = structuredClone(value); row.actual_models[roleId] = structuredClone(value) }
const ops = h => h.calls.map(call => call.operation)
const previews = h => h.calls.filter(call => call.operation === 'preview').map(call => call.body)

test('an older gateway without the capability keeps the whole-mapping wire and whole frozen expectations', async () => {
  const h = harness(olderStatus())
  const frozen = structuredClone(h.data().profiles.find(row => row.name === 'claire'))
  h.input('model-compression-model', 'compression-edit')
  h.click('model-section-save'); await h.flush()
  assert.deepEqual(ops(h).slice(0, 2), ['preview', 'apply'])
  const [body] = previews(h)
  assert.equal('model_settings_schema' in body, false)
  assert.deepEqual(Object.keys(body.models).sort(), ['compression', 'main', 'title'])
  assert.equal(body.models.compression.model, 'compression-edit')
  const expected = body.expected.find(item => item.profile === 'claire')
  assert.deepEqual(expected.models, frozen.models, 'every role, as loaded')
  assert.deepEqual(expected.actual_models, frozen.actual_models)
  // ...and an external change on an unedited role still blocks, as before.
  const g = harness(olderStatus())
  g.input('model-compression-model', 'compression-edit')
  changeElsewhere(g, (_, row) => setRole(row('claire'), 'main', route('elsewhere', 'other-main', 'high')))
  assert.equal(g.byId('model-section-save').props.disabled, true)
  assert.match(text(g.byId('live-drift-alert')), /claire 프로필의 대화·작업 모델/)
})

test('a clean draft follows a newer native status by itself, with nothing to save and no request', () => {
  const h = harness()
  assert.equal(h.byId('model-section-save').props.disabled, true, 'nothing edited')
  changeElsewhere(h, (_, row) => {
    setRole(row('claire'), 'main', route('elsewhere', 'new-main', 'high'))
    setRole(row('other'), 'compression', route('elsewhere', 'other-compression', 'low'))
  })
  assert.equal(h.byId('model-main-model').props.value, 'new-main')
  assert.equal(h.byId('model-main-provider').props.value, 'elsewhere')
  assert.throws(() => h.byId('live-drift-alert'), 'an ordinary external edit is not a conflict')
  assert.equal(h.byId('model-section-save').props.disabled, true, 'following the status is not an edit')
  assert.doesNotMatch(text(h.tree), /저장 설정과 실제 설정이 다릅니다/)
  assert.deepEqual(h.calls, [])
})

test('an external change of the edited role blocks before any request, also through a retained callback', async () => {
  const h = harness()
  h.input('model-compression-model', 'compression-edit')
  const retained = h.byId('model-section-save').props.onClick
  const retainedAll = h.byId('global-save').props.onClick
  changeElsewhere(h, (_, row) => setRole(row('claire'), 'compression', route('elsewhere', 'external-compression', 'low')))
  assert.equal(h.byId('model-compression-model').props.value, 'compression-edit', 'the edit is never rebased')
  assert.match(text(h.byId('live-drift-alert')), /claire 프로필의 압축 모델/)
  assert.equal(h.byId('model-section-save').props.disabled, true)
  assert.equal(h.byId('global-save').props.disabled, true)
  retained(); retainedAll(); await h.flush()
  assert.deepEqual(h.calls, [], 'nothing sent')
})

test('an unrelated role changed elsewhere neither blocks the edited role nor is sent', async () => {
  const h = harness()
  const frozenCompression = structuredClone(h.data().profiles.find(row => row.name === 'claire').models.compression)
  h.input('model-compression-model', 'compression-edit')
  const retained = h.byId('model-section-save').props.onClick
  changeElsewhere(h, (_, row) => setRole(row('claire'), 'main', route('elsewhere', 'new-main', 'high')))
  assert.equal(h.byId('model-main-model').props.value, 'new-main', 'the clean role follows the status')
  assert.throws(() => h.byId('live-drift-alert'))
  assert.equal(h.byId('model-section-save').props.disabled, false)
  // The callback kept from before the change still sends only the edited role.
  retained(); await h.flush()
  assert.deepEqual(ops(h).slice(0, 2), ['preview', 'apply'])
  const [body] = previews(h)
  assert.equal(body.model_settings_schema, 1)
  assert.deepEqual(body.models, { compression: { ...frozenCompression, model: 'compression-edit' } })
  assert.deepEqual(body.model_targets, ['claire'])
  assert.deepEqual(body.expected, [{ profile: 'claire', models: { compression: frozenCompression }, actual_models: { compression: frozenCompression } }])
  assert.deepEqual(h.calls[1].body, { plan_id: 'preview-plan' }, 'the apply token is sent unchanged')
  assert.equal('fallback_updates' in body, false)
  // The whole-page save sends the same partial mapping and per-role expectation.
  const w = harness()
  w.input('model-compression-model', 'compression-edit')
  changeElsewhere(w, (_, row) => setRole(row('claire'), 'title', route('elsewhere', 'new-title', 'none')))
  w.click('global-save'); await w.flush()
  const [whole] = previews(w)
  assert.equal(whole.model_settings_schema, 1)
  assert.deepEqual(Object.keys(whole.models), ['compression'])
  assert.deepEqual(whole.expected.find(item => item.profile === 'claire').models, { compression: frozenCompression })
  // A slot save is not blocked by an unrelated role either.
  const slotData = nativeStatus()
  for (const row of slotData.profiles) row.native_delegation.backend = 'model-router'
  const g = harness(slotData)
  g.select('slot-design-follow', 'custom')
  changeElsewhere(g, (_, row) => setRole(row('claire'), 'title', route('elsewhere', 'new-title', 'none')))
  assert.throws(() => g.byId('live-drift-alert'))
  assert.equal(g.byId('model-section-save').props.disabled, false)
})

test('explicit copy sends every copyable role with per-target frozen subsets; no edit and no copy sends nothing', async () => {
  const data = nativeStatus()
  // An unverified role is not copied without an edit; title is inherited.
  data.profiles.find(row => row.name === 'claire').model_roles.compression = role('unverified')
  const h = harness(data)
  assert.equal(h.byId('model-section-save').props.disabled, true, 'no-op: nothing to save')
  h.click('model-target-all'); h.check('model-copy-all', true)
  h.click('model-section-save'); await h.flush()
  const [body] = previews(h)
  assert.equal(body.model_settings_schema, 1)
  assert.deepEqual(Object.keys(body.models), ['main'])
  assert.deepEqual(body.model_targets, ['default', 'claire', 'other'])
  const expected = Object.fromEntries(body.expected.map(item => [item.profile, item]))
  for (const name of ['default', 'claire', 'other']) {
    const loaded = data.profiles.find(row => row.name === name)
    assert.deepEqual(expected[name].models, { main: loaded.models.main }, `${name}: its own frozen value, main only`)
    assert.deepEqual(expected[name].actual_models, { main: loaded.actual_models.main })
  }
  // During copy intent every copied role stays frozen in every target: a change elsewhere blocks.
  const g = harness(data)
  g.click('model-target-all'); g.check('model-copy-all', true)
  changeElsewhere(g, (_, row) => setRole(row('other'), 'main', route('elsewhere', 'other-new-main', 'high')))
  assert.match(text(g.byId('live-drift-alert')), /other 프로필의 대화 모델/)
  assert.equal(g.byId('model-section-save').props.disabled, true)
})

test('an edited inherited role is sent explicitly; unresolved and managed roles are shown truthfully and read-only', async () => {
  const data = nativeStatus()
  const claire = data.profiles.find(row => row.name === 'claire')
  claire.model_roles.compression = role('verified', 'explicit', false, 'managed_overlay')
  delete claire.models.main; delete claire.actual_models.main; delete claire.model_roles.main
  claire.drift = ['models.title']
  const h = harness(data)
  assert.equal(h.byId('model-main-model').props.value || '', '', 'no placeholder for an unresolved role')
  assert.equal(h.byId('model-main-model').props.disabled, true)
  assert.match(text(h.byId('model-main-native-state')), /확인할 수 없습니다/)
  assert.equal(h.byId('model-compression-model').props.disabled, true)
  assert.match(text(h.byId('model-compression-native-state')), /바꿀 수 없는 설정입니다\(managed_overlay\)/)
  assert.match(text(h.byId('model-title-native-state')), /물려받은 값/)
  assert.doesNotMatch(text(h.tree), /저장 설정과 실제 설정이 다릅니다/, 'no false re-save notice')
  h.input('model-title-model', 'explicit-title')
  h.click('model-section-save'); await h.flush()
  const [body] = previews(h)
  assert.deepEqual(Object.keys(body.models), ['title'])
  assert.equal(body.models.title.model, 'explicit-title')
})

test('a clean conversation spare-model chain follows the status without a write, consent or blocking', async () => {
  const h = harness()
  assert.equal(h.selectValue('native-fallback-mode'), 'off')
  changeElsewhere(h, (_, row) => {
    const native = row('claire').fallbacks.native
    native.enabled = true; native.chain = [route('elsewhere', 'spare-elsewhere')]; native.actual_chain = structuredClone(native.chain)
    delete native.chain[0].reasoning; delete native.actual_chain[0].reasoning
  })
  assert.equal(h.selectValue('native-fallback-mode'), 'custom')
  assert.equal(h.byId('native-chain-0-model').props.value, 'spare-elsewhere')
  assert.throws(() => h.byId('live-drift-alert'))
  assert.equal(h.byId('model-section-save').props.disabled, true, 'following the chain is not an edit')
  h.input('model-compression-model', 'compression-edit')
  h.click('model-section-save'); await h.flush()
  assert.deepEqual(ops(h).slice(0, 2), ['preview', 'apply'], 'no spare-model step')
  const [body] = previews(h)
  assert.equal('fallback_updates' in body, false)
  assert.equal('fallback_confirmations' in body, false)
  assert.deepEqual(body.expected.map(item => Object.keys(item).sort()), [['actual_models', 'models', 'profile']])
})

test('an edited spare-model chain stays frozen; a change elsewhere blocks only that save', () => {
  const h = harness()
  h.select('native-fallback-mode', 'custom')
  h.input('native-chain-0-provider', 'mine'); h.input('native-chain-0-model', 'my-spare')
  changeElsewhere(h, (_, row) => {
    const native = row('claire').fallbacks.native
    native.enabled = true; native.chain = [{ provider: 'elsewhere', model: 'external-spare' }]; native.actual_chain = structuredClone(native.chain)
  })
  assert.equal(h.byId('native-chain-0-model').props.value, 'my-spare', 'never rebased')
  assert.match(text(h.byId('live-drift-alert')), /대화 예비 모델/)
  assert.equal(h.byId('model-section-save').props.disabled, true)
  assert.deepEqual(h.calls, [])
})

test('a refresh during a pending save changes neither the captured roles nor the frozen expectations', async () => {
  const h = harness()
  const frozen = structuredClone(h.data().profiles.find(row => row.name === 'claire').models.compression)
  let finish
  h.setResponder(operation => operation === 'preview' ? new Promise(resolve => { finish = resolve }) : { status: 'applied', revision: 8 })
  h.input('model-compression-model', 'compression-edit')
  h.click('model-section-save'); await h.flush()
  changeElsewhere(h, (_, row) => setRole(row('claire'), 'main', route('elsewhere', 'new-main', 'high')))
  finish({ plan_id: 'captured-plan', changes: [], warnings: [] }); await h.flush()
  assert.deepEqual(ops(h).slice(0, 2), ['preview', 'apply'])
  assert.deepEqual(previews(h)[0].models, { compression: { ...frozen, model: 'compression-edit' } })
  assert.deepEqual(h.calls[1].body, { plan_id: 'captured-plan' })
})

test('helpers: the refresh holds edited roles in every profile and the expectation covers exactly the sent roles', () => {
  const h = harness()
  const rows = nativeStatus().profiles
  const baselines = Object.fromEntries(rows.map(row => [row.name, { models: structuredClone(row.models), routing: structuredClone(row.routing) }]))
  const expectations = Object.fromEntries(rows.map(row => [row.name, { models: structuredClone(row.models), actual_models: structuredClone(row.actual_models), routing: {} }]))
  const live = structuredClone(rows)
  for (const row of live) { setRole(row, 'main', route('x', `${row.name}-live-main`, 'low')); setRole(row, 'compression', route('x', `${row.name}-live-compression`, 'low')) }
  const draft = { models: { ...structuredClone(rows[1].models), compression: route('mine', 'edit', 'low') }, routing: {} }
  const next = h.api.refreshCleanModelState({ rows: live, selected: 'claire', draft, profileBaselines: baselines, expectationBaselines: expectations, heldRoles: ['compression'] })
  assert.equal(next.draft.models.main.model, 'claire-live-main')
  assert.equal(next.draft.models.compression.model, 'edit')
  for (const row of rows) {
    assert.equal(next.profileBaselines[row.name].models.compression.model, `${row.name}-compression`, 'held role frozen')
    assert.equal(next.expectationBaselines[row.name].actual_models.main.model, `${row.name}-live-main`, 'clean role refreshed')
  }
  const same = h.api.refreshCleanModelState({ rows: live, selected: 'claire', draft: next.draft, profileBaselines: next.profileBaselines, expectationBaselines: next.expectationBaselines, heldRoles: ['compression'] })
  assert.equal(same.changed, false, 'settles without another change')
  const body = h.api.buildPreviewBody(7, 'claire', next.draft, ['claire', 'other'], ['claire'], undefined, ['compression'])
  assert.equal(body.model_settings_schema, 1)
  assert.deepEqual(Object.keys(body.models), ['compression'])
  const expected = h.api.pageExpectationsFor('/preview', { ...body, save_scope: 'models' }, next.expectationBaselines, [])
  assert.deepEqual(expected.map(item => [item.profile, Object.keys(item.models), Object.keys(item.actual_models)]),
    [['claire', ['compression'], ['compression']], ['other', ['compression'], ['compression']]])
  const withoutModels = h.api.buildPreviewBody(7, 'claire', next.draft, [], ['claire'], undefined, ['compression'])
  assert.equal(withoutModels.model_settings_schema, 1)
  assert.deepEqual(withoutModels.models, {}, 'a native non-model save carries no incidental roles')
})

// Hidden endpoint protection lives in the service (no compare token on the wire): the page never
// sends token fields, even when a status row carries stray ones, and the role-scoped CAS still holds.
test('a native save sends no token fields; a stale edited role blocks and an unrelated role does not', async () => {
  const data = nativeStatus()
  data.model_role_token_schema = 1
  for (const row of data.profiles) row.model_role_tokens = { main: `mrt1.${'1'.repeat(64)}` }
  const h = harness(data)
  h.input('model-compression-model', 'compression-edit')
  const retained = h.byId('model-section-save').props.onClick
  changeElsewhere(h, (_, row) => { row('claire').models.compression = { ...row('claire').models.compression, model: 'outside' }; row('claire').actual_models.compression = { ...row('claire').models.compression } })
  assert.match(text(h.byId('live-drift-alert')), /claire 프로필의 압축 모델/)
  assert.equal(h.byId('model-section-save').props.disabled, true)
  retained(); await h.flush()
  assert.deepEqual(h.calls, [], 'nothing sent over a changed edited role')

  const g = harness(nativeStatus())
  g.input('model-compression-model', 'compression-edit')
  changeElsewhere(g, (_, row) => { row('claire').models.main = { ...row('claire').models.main, model: 'outside-main' }; row('claire').actual_models.main = { ...row('claire').models.main } })
  assert.throws(() => g.byId('live-drift-alert'))
  g.click('model-section-save'); await g.flush()
  const [body] = previews(g)
  assert.equal('model_role_token_schema' in body, false)
  assert.deepEqual(Object.keys(body.models), ['compression'])
  const expected = body.expected.find(item => item.profile === 'claire')
  assert.equal('model_role_tokens' in expected, false)
  assert.deepEqual(Object.keys(expected.models), ['compression'])
})

test('the first slot spare can be promoted to the slot main and the old main becomes spare #1', async () => {
  const data = nativeStatus()
  const row = data.profiles.find(item => item.name === 'claire')
  row.native_delegation.backend = 'model-router-auto'
  row.native_delegation.auto_supported = true
  row.native_delegation.auto_slot_policy['code-complex'] = {
    mode: 'custom',
    chain: [{ provider: 'spare-a', model: 'spare-main' }, { provider: 'spare-b', model: 'spare-2' }]
  }
  const h = harness(data)
  const up = h.byId('slot-code-complex-spare-up-0')
  assert.equal(text(up), '메인으로')
  assert.equal(up.props.disabled, false)
  assert.match(text(h.byId('slot-code-complex-promote-note')), /1번 예비 모델/)
  h.click('slot-code-complex-spare-up-0')
  assert.equal(h.selectValue('slot-code-complex-follow'), 'custom')
  assert.equal(h.byId('slot-code-complex-provider').props.value, 'spare-a')
  assert.equal(h.byId('slot-code-complex-model').props.value, 'spare-main')
  assert.equal(h.byId('slot-code-complex-spare-provider-0').props.value, 'openai-codex')
  assert.equal(h.byId('slot-code-complex-spare-model-0').props.value, 'claire-main')
  assert.equal(h.byId('slot-code-complex-spare-model-1').props.value, 'spare-2')
  assert.equal(h.byId('model-section-save').props.disabled, false)
  h.click('model-section-save'); await h.flush()
  assert.equal(ops(h)[0], 'delegation-preview')
  const native = h.calls.find(call => call.operation === 'delegation-preview').body
  const slotPolicy = native.updates[0].slot_policy || native.updates[0].slot_policy_patch
  assert.deepEqual(slotPolicy['code-complex'].chain, [
    { provider: 'openai-codex', model: 'claire-main' },
    { provider: 'spare-b', model: 'spare-2' }
  ])
  const store = previews(h).find(body => body.save_scope === 'routing')
  assert.deepEqual(store.routing.slots['code-complex'], {
    follow: 'custom', custom: { provider: 'spare-a', model: 'spare-main', reasoning: 'medium' }
  })
})

test('a slot with no spare chain exposes no promote control; the conversation fallback keeps its own list', () => {
  const data = nativeStatus()
  const row = data.profiles.find(item => item.name === 'claire')
  row.native_delegation.backend = 'model-router-auto'
  row.native_delegation.auto_supported = true
  row.native_delegation.auto_slot_policy['code-complex'] = { mode: 'off', chain: [] }
  row.fallbacks.native = {
    ...nativeFallback(), enabled: true,
    chain: [{ provider: 'conversation-spare', model: 'spare-main' }, { provider: 'conversation-spare', model: 'spare-2' }],
    actual_chain: [{ provider: 'conversation-spare', model: 'spare-main' }, { provider: 'conversation-spare', model: 'spare-2' }]
  }
  const h = harness(data)
  assert.throws(() => h.byId('slot-code-complex-spare-up-0'), 'no spare row, no promote control')
  // The conversation fallback keeps its ordinary list controls: its first row is not a slot main.
  const conversation = h.byId('native-chain-0-up')
  assert.equal(conversation.props.disabled, true)
  assert.equal(text(conversation), '위로')
})

const customSpareStatus = () => {
  const data = nativeStatus()
  data.partial_save_schema = 1
  data.slot_capabilities.custom_slots = [{ id: 'custom:qa', label: 'QA', description: 'QA 작업' }]
  data.slot_capabilities.custom_slot_policy_schema = 1
  data.slot_capabilities.unified_save_schema = 1
  data.store_sha256 = '7'.repeat(64)
  for (const row of data.profiles) {
    row.slots.declarations['custom:qa'] = { follow: 'main', custom: null }
    row.native_delegation.custom_slot_policy_supported = true
    row.native_delegation.custom_policy_schema = 1
    row.native_delegation.custom_row_digests = Object.fromEntries(['model-router', 'model-router-auto'].map((backend, i) => [backend,
      { 'custom:qa': String(i + 3).repeat(64), 'custom:docs': String(i + 5).repeat(64) }]))
    row.native_delegation.custom_slot_policy = {}
    row.native_delegation.auto_custom_slot_policy = {}
  }
  const claire = data.profiles.find(row => row.name === 'claire')
  claire.native_delegation.backend = 'model-router-auto'
  claire.native_delegation.auto_supported = true
  return data
}

test('a supported custom slot can save a spare chain for the loaded profile only', async () => {
  const h = harness(customSpareStatus())
  const card = h.byId('slot-custom:qa')
  assert.ok(card, 'the custom slot card renders')
  assert.throws(() => h.byId('slot-custom:qa-spare-up-0'), 'off has no rows')
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'vendor')
  h.input('slot-custom:qa-spare-model-0', 'spare-a')
  assert.ok(h.byId('slot-spare-cost-note'), 'a custom-only spare still discloses extra cost')
  assert.equal(h.byId('slot-custom:qa-spare-up-0').props.disabled, true, 'custom slots do not get the promote control')
  assert.equal(text(h.byId('slot-custom:qa-spare-up-0')), '위로')
  assert.throws(() => h.byId('custom-spare-save'), 'there is no second save control')
  assert.match(text(h.byId('model-section-save')), /선택한 1개 프로필에 모델·예비 설정 저장/)
  h.click('model-section-save'); await h.flush()
  const native = h.calls.find(call => call.operation === 'delegation-preview').body
  assert.deepEqual(native.updates[0].custom_slot_policy_patch, {
    'custom:qa': { mode: 'custom', chain: [{ provider: 'vendor', model: 'spare-a' }] }
  })
  assert.equal(native.updates[0].allow_additional_cost, true)
  assert.equal(native.custom_slot_policy_schema, 1)
})

test('expanding the model targets saves custom spares to every selected supported profile', async () => {
  const data = customSpareStatus()
  for (const row of data.profiles) { row.native_delegation.backend = 'model-router-auto'; row.native_delegation.auto_supported = true; row.routing.enabled = true }
  const h = harness(data)
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'vendor')
  h.input('slot-custom:qa-spare-model-0', 'spare-a')
  h.input('model-main-model', 'changed-main')
  h.click('model-target-all')
  assert.ok(h.byId('slot-custom:qa-fallback-mode'), 'the loaded profile custom editor stays visible')
  assert.match(text(h.byId('model-section-save')), /선택한 3개 프로필/)
  assert.equal(h.byId('model-section-save').props.disabled, false, 'the model save is not blocked by custom edits')
  h.click('model-section-save'); await h.flush()
  const native = h.calls.find(call => call.operation === 'delegation-preview').body
  assert.deepEqual(native.updates.map(update => update.profile).sort(), ['claire', 'default', 'other'].sort())
  assert.equal(native.custom_slot_policy_schema, 1)
})

test('the same click applies custom after a confirmed model save', async () => {
  const h = harness(customSpareStatus())
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'vendor')
  h.input('slot-custom:qa-spare-model-0', 'spare-a')
  h.input('model-main-model', 'changed-main')
  h.click('model-section-save'); await h.flush()
  assert.equal(h.applied.length, 2, 'one click applied both plans')
  assert.equal(h.applied.at(-1).body.updates[0].custom_slot_policy_patch['custom:qa'].mode, 'custom')
  assert.deepEqual(ops(h).filter(op => op === 'delegation-preview').length, 1)
  const bodies = h.calls.filter(call => call.operation === 'delegation-preview').map(call => call.body)
  assert.ok(bodies[0].updates[0].custom_slot_policy_patch)
})

test('after a clean model save the target list can still be corrected', async () => {
  const h = harness(customSpareStatus())
  h.input('model-main-model', 'changed-main')
  h.click('model-section-save'); await h.flush()
  assert.equal(h.byId('model-target-default').props.disabled, false)
  h.check('model-target-default', true)
  h.check('model-target-default', false)
})

test('the built-in and custom applies share one click and one owned fence', async () => {
  const h = harness(customSpareStatus())
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'vendor')
  h.input('slot-custom:qa-spare-model-0', 'spare-a')
  h.select('slot-code-complex-fallback-mode', 'custom')
  h.input('slot-code-complex-spare-provider-0', 'vendor')
  h.input('slot-code-complex-spare-model-0', 'builtin-spare')
  h.click('model-section-save'); await h.flush()
  assert.equal(h.applied.length, 2, 'one click applied both plans')
  assert.equal(h.applied.at(-1).body.updates[0].custom_slot_policy_patch['custom:qa'].mode, 'custom')
  assert.ok(h.calls.filter(call => call.operation === 'apply').length >= 2)
  const custom = h.calls.filter(call => call.operation === 'delegation-preview').at(-1).body
  assert.ok(custom.updates[0].custom_slot_policy_patch)
})

test('a custom save sends only the slots the user edited, not other approvals', async () => {
  const data = customSpareStatus()
  data.slot_capabilities.custom_slots.push({ id: 'custom:docs', label: 'Docs', description: 'Docs 작업' })
  for (const row of data.profiles) {
    row.slots.declarations['custom:docs'] = { follow: 'main', custom: null }
    row.native_delegation.custom_slot_policy = { 'custom:docs': { mode: 'custom', chain: [{ provider: 'vendor', model: 'docs-spare' }] } }
    row.native_delegation.auto_custom_slot_policy = structuredClone(row.native_delegation.custom_slot_policy)
  }
  const h = harness(data)
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'vendor')
  h.input('slot-custom:qa-spare-model-0', 'spare-a')
  const fresh = structuredClone(h.data())
  for (const row of fresh.profiles) { row.native_delegation.custom_slot_policy = {}; row.native_delegation.auto_custom_slot_policy = {} }
  h.setData(fresh)
  h.click('model-section-save'); await h.flush()
  const native = h.calls.find(call => call.operation === 'delegation-preview').body
  assert.deepEqual(Object.keys(native.updates[0].custom_slot_policy_patch), ['custom:qa'])
  assert.equal('custom:docs' in native.updates[0].custom_slot_policy_patch, false)
})

test('removing an edited custom slot before save blocks the whole batch', async () => {
  const h = harness(customSpareStatus())
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'vendor')
  h.input('slot-custom:qa-spare-model-0', 'spare-a')
  await h.flush()
  const fresh = structuredClone(h.data())
  fresh.slot_capabilities.custom_slots = []
  for (const row of fresh.profiles) delete row.slots.declarations['custom:qa']
  h.setData(fresh)
  h.click('model-section-save'); await h.flush()
  assert.equal(h.calls.some(call => call.operation === 'delegation-preview'), false)
  assert.match(text(h.tree), /정의가 바뀌었습니다|custom:qa/)
})

test('an explicit OFF and ON pair is sent even when the fresh source already matches the OFF', async () => {
  const data = customSpareStatus()
  data.slot_capabilities.custom_slots.push({ id: 'custom:docs', label: 'Docs', description: 'Docs 작업' })
  for (const row of data.profiles) {
    row.slots.declarations['custom:docs'] = { follow: 'main', custom: null }
    row.native_delegation.custom_slot_policy = { 'custom:qa': { mode: 'custom', chain: [{ provider: 'vendor', model: 'old-qa' }] } }
    row.native_delegation.auto_custom_slot_policy = structuredClone(row.native_delegation.custom_slot_policy)
  }
  const h = harness(data)
  h.select('slot-custom:qa-fallback-mode', 'off')
  h.select('slot-custom:docs-fallback-mode', 'custom')
  h.input('slot-custom:docs-spare-provider-0', 'vendor')
  h.input('slot-custom:docs-spare-model-0', 'docs-spare')
  await h.flush()
  const fresh = structuredClone(h.data())
  for (const row of fresh.profiles) { row.native_delegation.custom_slot_policy = {}; row.native_delegation.auto_custom_slot_policy = {} }
  h.setData(fresh)
  h.click('model-section-save'); await h.flush()
  const native = h.calls.find(call => call.operation === 'delegation-preview').body
  for (const update of native.updates) {
    assert.equal(update.custom_slot_policy_patch['custom:qa'].mode, 'off')
    assert.equal(update.custom_slot_policy_patch['custom:docs'].mode, 'custom')
  }
})

test('a definition change after the edit blocks the custom save before any preview', async () => {
  const h = harness(customSpareStatus())
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'vendor')
  h.input('slot-custom:qa-spare-model-0', 'spare-a')
  await h.flush()
  const changed = structuredClone(h.data())
  changed.slot_capabilities.custom_slots[0].description = 'QA 작업 (바뀜)'
  h.setData(changed)
  h.click('model-section-save'); await h.flush()
  assert.equal(h.calls.some(call => call.operation === 'delegation-preview'), false)
  assert.match(text(h.tree), /정의가 바뀌었습니다/)
})

test('a target whose stored backend differs from the selected MODEL mode is named and blocked', () => {
  const data = customSpareStatus()
  data.profiles.find(row => row.name === 'default').native_delegation.backend = 'model-router'
  const h = harness(data)
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'vendor')
  h.input('slot-custom:qa-spare-model-0', 'spare-a')
  h.click('model-target-all')
  assert.equal(h.byId('model-section-save').props.disabled, true)
  assert.match(text(h.tree), /default/)
})

test('a stored v3 block keeps the custom wire marker on a built-in spare save', async () => {
  const data = customSpareStatus()
  const claire = data.profiles.find(row => row.name === 'claire')
  claire.native_delegation.auto_policy_schema = 3
  const h = harness(data)
  h.select('slot-code-complex-fallback-mode', 'custom')
  h.input('slot-code-complex-spare-provider-0', 'vendor')
  h.input('slot-code-complex-spare-model-0', 'builtin-spare')
  h.click('model-section-save'); await h.flush()
  const native = h.calls.find(call => call.operation === 'delegation-preview').body
  assert.equal(native.custom_slot_policy_schema, 1)
  assert.deepEqual(native.updates[0].slot_policy_patch['code-complex'].chain, [{ provider: 'vendor', model: 'builtin-spare' }])
  assert.equal('custom_slot_policy_patch' in native.updates[0], false)
})

test('a custom-slot spare edit does not block the same save that changes a model', async () => {
  const h = harness(customSpareStatus())
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'vendor')
  h.input('slot-custom:qa-spare-model-0', 'spare-a')
  h.input('model-main-model', 'changed-main')
  assert.equal(h.byId('model-section-save').props.disabled, false)
  assert.match(text(h.byId('model-section-summary')), /사용자지정 예비 모델/)
  h.click('model-section-save'); await h.flush()
  assert.deepEqual(h.applied.map(plan => plan.operation), ['preview', 'delegation-preview'])
  assert.equal(h.data().profiles[1].native_delegation.auto_custom_slot_policy['custom:qa'].chain[0].model, 'spare-a')
})

test('incompatible copy-all targets and a hidden MODEL edit block the entire save', () => {
  const copy = harness(customSpareStatus())
  copy.select('slot-custom:qa-fallback-mode', 'custom')
  copy.input('slot-custom:qa-spare-provider-0', 'vendor')
  copy.input('slot-custom:qa-spare-model-0', 'spare-a')
  copy.click('model-target-all'); copy.check('model-copy-all', true)
  assert.equal(copy.byId('model-section-save').props.disabled, true, 'copy-all may not omit incompatible targets')
  assert.match(text(copy.tree), /default/)

  const mode = harness(customSpareStatus())
  mode.select('slot-custom:qa-fallback-mode', 'custom')
  mode.input('slot-custom:qa-spare-provider-0', 'vendor')
  mode.input('slot-custom:qa-spare-model-0', 'spare-a')
  mode.select('native-delegation-backend', 'model-router-profiles')
  assert.throws(() => mode.byId('custom-spare-save'), 'custom spares are hidden with a profile method')
  assert.equal(mode.byId('model-section-save').props.disabled, true, 'a hidden custom change cannot silently drop out of the save')
})

test('an unavailable saved chain is not confused with OFF or shown as expired', () => {
  const data = customSpareStatus()
  const claire = data.profiles.find(row => row.name === 'claire')
  claire.native_delegation.auto_custom_slot_policy = { 'custom:qa': { mode: 'custom' } }
  const h = harness(data)
  assert.equal(h.selectValue('slot-custom:qa-fallback-mode'), 'custom')
  assert.match(text(h.byId('slot-custom:qa-custom-spare-unavailable')), /사용 안 함 상태와는 다릅니다/)
  h.click('slot-custom:qa-fallback-add')
  assert.ok(h.byId('slot-custom:qa-spare-provider-0'), 'the new row is editable')
})

test('an inactive chain is read-only and can only be cleared before a new selection', () => {
  const data = customSpareStatus()
  const row = data.profiles.find(item => item.name === 'claire').native_delegation
  row.auto_custom_slot_policy = { 'custom:qa': { mode: 'custom', chain: [{ provider: 'vendor', model: 'old-spare' }] } }
  row.inactive_custom_spares = { 'model-router-auto': ['custom:qa'] }
  const h = harness(data)
  assert.match(text(h.byId('slot-custom:qa-inactive-saved-spare')), /현재 슬롯에 사용되지 않습니다/)
  assert.match(text(h.byId('slot-custom:qa-fallback')), /old-spare/)
  assert.throws(() => h.byId('slot-custom:qa-spare-remove-0'))
  assert.throws(() => h.byId('slot-custom:qa-fallback-add'))
  h.click('slot-custom:qa-clear-inactive-spare')
  assert.equal(h.byId('model-section-save').props.disabled, false)
  assert.throws(() => h.byId('slot-custom:qa-fallback-add'))
  h.click('slot-custom:qa-clear-inactive-spare')
  assert.equal(h.byId('model-section-save').props.disabled, true)
})

test('conversation spares are saved before custom consent on the same click', async () => {
  const h = harness(customSpareStatus())
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'vendor')
  h.input('slot-custom:qa-spare-model-0', 'spare-a')
  h.select('native-fallback-mode', 'custom')
  h.input('native-chain-0-provider', 'conv')
  h.input('native-chain-0-model', 'conv-spare')
  assert.equal(h.byId('model-section-save').props.disabled, false)
  assert.match(text(h.byId('model-section-summary')), /사용자지정 예비 모델/)
  h.click('model-section-save'); await h.flush()
  assert.deepEqual(h.applied.map(p => p.operation), ['fallback-preview', 'delegation-preview'])
})

test('turning a stored custom OFF on and back off is not a pending edit', () => {
  const data = customSpareStatus()
  const claire = data.profiles.find(row => row.name === 'claire')
  claire.native_delegation.auto_custom_slot_policy = { 'custom:qa': { mode: 'off', chain: [] } }
  const h = harness(data)
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.select('slot-custom:qa-fallback-mode', 'off')
  assert.equal(h.byId('model-section-save').props.disabled, true)
})

test('the first custom-spare restart note uses the selected stored policy schema', () => {
  const off = harness(customSpareStatus())
  assert.ok(off.byId('custom-spare-first-save-note'))
  const v3 = customSpareStatus()
  v3.profiles.find(row => row.name === 'claire').native_delegation.auto_policy_schema = 3
  assert.throws(() => harness(v3).byId('custom-spare-first-save-note'))
})

test('a hidden revocation in the other method blocks a visible custom approval', () => {
  const data = customSpareStatus()
  const claire = data.profiles.find(row => row.name === 'claire')
  claire.native_delegation.custom_slot_policy = { 'custom:qa': { mode: 'custom', chain: [{ provider: 'old', model: 'old-spare' }] } }
  const h = harness(data)
  h.select('native-delegation-backend', 'model-router')
  h.select('slot-custom:qa-fallback-mode', 'off')
  h.select('native-delegation-backend', 'model-router-auto')
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'new')
  h.input('slot-custom:qa-spare-model-0', 'new-spare')
  assert.equal(h.byId('model-section-save').props.disabled, true)
  assert.match(text(h.tree), /다른 방식에 남아 있는/)
})

for (const removed of [1, 2]) test(`deleting ${removed} built-in spare rows across eleven v3 profiles`, async () => {
  const data = customSpareStatus()
  for (let i = 0; i < 8; i++) data.profiles.push({ ...structuredClone(data.profiles[0]), name: `fixture-${i}` })
  data.slot_capabilities.builtin_v3_batch_schema = 1
  for (const row of data.profiles) {
    row.native_delegation.backend = 'model-router-auto'
    row.native_delegation.auto_supported = true
    row.native_delegation.auto_policy_schema = 3
    row.routing.enabled = true
    row.native_delegation.auto_slot_policy['code-complex'] = { mode: 'custom', chain: [
      { provider: 'vendor', model: 'spare-a' }, { provider: 'vendor', model: 'spare-b' },
      { provider: 'vendor', model: 'spare-c' }
    ] }
  }
  const h = harness(data)
  h.click('model-target-all')
  h.click('slot-code-complex-spare-remove-1')
  if (removed === 2) h.click('slot-code-complex-spare-remove-1')
  assert.equal(h.byId('model-section-save').props.disabled, false)
  h.click('model-section-save'); await h.flush()
  const body = h.calls.find(call => call.operation === 'delegation-preview').body
  assert.equal(body.updates.length, 11)
  assert.equal(body.custom_slot_policy_schema, 1)
  for (const update of body.updates) {
    assert.deepEqual(Object.keys(update.slot_policy_patch), ['code-complex'])
    const expected = removed === 1 ? ['spare-a', 'spare-c'] : ['spare-a']
    assert.deepEqual(update.slot_policy_patch['code-complex'].chain.map(route => route.model), expected)
    assert.deepEqual(h.data().profiles.find(r => r.name === update.profile).native_delegation.auto_slot_policy['code-complex'].chain.map(r => r.model), expected)
    assert.equal('custom_slot_policy_patch' in update, false)
  }
  assert.equal(h.calls.filter(call => call.operation === 'apply').length, 1)
})

test('a v3 target that is not the active Hermes profile is blocked', () => {
  const data = customSpareStatus()
  const other = data.profiles.find(row => row.name === 'other')
  other.native_delegation.backend = 'model-router'
  other.native_delegation.policy_schema = 3
  other.routing.enabled = true
  const h = harness(data)
  h.select('profile-select', 'other')
  h.select('slot-code-complex-fallback-mode', 'custom')
  h.input('slot-code-complex-spare-provider-0', 'vendor')
  h.input('slot-code-complex-spare-model-0', 'other-spare')
  assert.equal(h.byId('model-section-save').props.disabled, true)
  assert.match(text(h.tree), /실제로 사용 중인 Hermes 프로필/)
})

function editCustom(h) {
  h.select('slot-custom:qa-fallback-mode', 'custom')
  h.input('slot-custom:qa-spare-provider-0', 'vendor')
  h.input('slot-custom:qa-spare-model-0', 'confirmed-spare')
}

function mixedDraft() {
  const data = customSpareStatus()
  data.slot_capabilities.builtin_v3_batch_schema = 1
  for (const row of data.profiles) {
    row.routing.enabled = true
    row.native_delegation.backend = 'model-router-auto'; row.native_delegation.auto_supported = true
    row.native_delegation.auto_policy_schema = 3
    row.timeouts = { schema: 3, revision: 1, editable: true, delegate_total_seconds: 0, default_slot_seconds: 7200, slot_seconds: {}, warnings: [] }
    row.auxiliary_fallbacks = Object.fromEntries(['compression', 'title'].map(id => [id,
      { schema: 1, editable: true, chain: [], actual_chain: [], warnings: [], drift: false }]))
  }
  const h = harness(data)
  editCustom(h)
  h.select('slot-code-complex-fallback-mode', 'custom')
  h.input('slot-code-complex-spare-provider-0', 'vendor'); h.input('slot-code-complex-spare-model-0', 'builtin')
  h.input('model-main-model', 'next-main'); h.select('slot-design-follow', 'custom')
  h.input('slot-design-model', 'slot-primary')
  for (const prefix of ['native', 'aux-title', 'aux-compression']) {
    h.select(`${prefix}-fallback-mode`, 'custom')
    h.input(`${prefix}-chain-0-provider`, 'vendor'); h.input(`${prefix}-chain-0-model`, `${prefix}-spare`)
  }
  h.click('model-target-all')
  return h
}

const stages = ['builtins', 'models', 'routing', 'fallback-preview', 'custom']
const stage = plan => plan.operation === 'delegation-preview'
  ? plan.body.updates[0].custom_slot_policy_patch ? 'custom' : 'builtins'
  : plan.body.save_scope || plan.operation

test('one click holds the lock through all five applies, final readback, and preserves a pending timeout', async () => {
  const h = mixedDraft()
  h.input('delegate-total-minutes', '21')
  let release, blocked = false
  h.intercept(async (op, body, run) => {
    if (op === 'apply' && h.applied.length === 4) { blocked = true; await new Promise(resolve => { release = resolve }) }
    return run()
  })
  const stale = h.byId('model-section-save').props.onClick
  h.click('model-section-save'); await h.flush()
  assert.deepEqual(h.applied.map(stage), stages.slice(0, 4))
  assert.equal(blocked, true); assert.equal(h.byId('model-section-save').props.disabled, true)
  stale(); await h.flush(); assert.equal(ops(h).filter(op => op === 'apply').length, 5)
  release(); await h.flush()
  assert.deepEqual(h.applied.map(stage), stages)
  assert.ok(h.applied.every(p => p.body.expected_base_identity === 'd'.repeat(64)))
  assert.deepEqual(h.applied.map(p => p.body.expected_revision), [7, 7, 8, 9, 10])
  for (const update of h.applied[3].body.updates) {
    assert.deepEqual(Object.keys(update.auxiliary_fallback).sort(), ['compression', 'title'])
    assert.equal(update.native_fallback.chain[0].model, 'native-spare')
  }
  for (const row of h.data().profiles) assert.equal(row.native_delegation.auto_custom_slot_policy['custom:qa'].chain[0].model, 'confirmed-spare')
  assert.equal(ops(h).at(-1), 'status'); assert.equal(h.byId('delegate-total-minutes').props.value, '21')
  assert.match(text(h.tree), /자동으로 다시 불러오지 않았습니다/)
})

for (const stageIndex of [0, 1, 2, 3]) test(`partial at ${stages[stageIndex]} stops every subsequent apply`, async () => {
  const h = mixedDraft()
  h.intercept((op, body, run) => op === 'apply' && h.applied.length === stageIndex ? { status: 'partial', remaining: ['fixture'] } : run())
  h.click('model-section-save'); await h.flush()
  assert.deepEqual(h.applied.map(stage), stages.slice(0, stageIndex))
  assert.equal(ops(h).at(-1), 'apply'); assert.equal(ops(h).filter(op => op === 'apply').length, stageIndex + 1)
  assert.match(text(h.tree), /사용자지정 예비 모델.*시작하지 않았습니다/)
})

for (const tamper of ['store-bytes', 'raw-edited-row', 'identity', 'disappeared-target']) test(`${tamper} after a confirmed store step refuses custom APPLY`, async () => {
  const h = harness(customSpareStatus()); editCustom(h); h.input('model-main-model', 'next')
  h.intercept((op, body, run) => {
    const result = run()
    if (op === 'apply' && h.applied.length === 1) {
      const d = h.data()
      if (tamper === 'store-bytes') d.store_sha256 = 'f'.repeat(64)
      if (tamper === 'raw-edited-row') d.profiles[1].native_delegation.custom_row_digests['model-router-auto']['custom:qa'] = 'f'.repeat(64)
      if (tamper === 'identity') d.readiness_context.base_identity = 'f'.repeat(64)
      if (tamper === 'disappeared-target') d.profiles.splice(1, 1)
    }
    return result
  })
  h.click('model-section-save'); await h.flush()
  assert.deepEqual(h.applied.map(stage), ['models']); assert.equal(ops(h).filter(x => x === 'apply').length, 1)
  assert.equal(ops(h).includes('delegation-preview'), false, 'fresh-status conflict must stop before issuing custom consent, not rely on the server rejecting its preview')
  assert.match(text(h.tree), /모델 변경.*저장했습니다.*사용자지정 예비 모델.*저장하지 않았습니다/)
})

for (const foreign of ['pending', 'unknown', 'other-id', 'other-targets', 'foreign-scope']) test(`terminal native write rejects a ${foreign} fence`, async () => {
  const h = mixedDraft(), key = 'native-settings-save-fences-v1'
  h.intercept((op, body, run) => {
    const result = run()
    if (op === 'delegation-preview' && body.updates[0].custom_slot_policy_patch) {
      const fences = h.storage.get(key), [scope] = Object.keys(fences), record = fences[scope]
      if (foreign === 'other-id') record.id = 'foreign'
      else if (foreign === 'other-targets') record.targets = ['other']
      else if (foreign === 'foreign-scope') { delete fences[scope]; record.scopeKey = 'foreign'; fences.foreign = record }
      else record.state = foreign
      h.storage.set(key, fences)
    }
    return result
  })
  h.click('model-section-save'); await h.flush()
  assert.deepEqual(h.applied.map(stage), stages.slice(0, 4)); assert.equal(ops(h).filter(x => x === 'apply').length, 4)
})

test('an observed disappearance followed by the identical definition does not resurrect edit authority', async () => {
  const h = harness(customSpareStatus()); editCustom(h); h.input('model-main-model', 'pending')
  const old = structuredClone(h.data())
  changeElsewhere(h, data => { data.slot_capabilities.custom_slots = [] })
  h.setData(old); h.render()
  assert.equal(h.byId('model-section-save').props.disabled, true); assert.match(text(h.tree), /정의가 바뀌었습니다: custom:qa/)
  assert.equal(h.applied.length, 0)
})

test('older backend names the upgrade required; a model edit is never saved instead of custom consent', () => {
  const data = customSpareStatus(); delete data.slot_capabilities.unified_save_schema
  const h = harness(data); editCustom(h); h.input('model-main-model', 'pending')
  assert.equal(h.byId('model-section-save').props.disabled, true); assert.match(text(h.tree), /claire.*통합 저장을 지원하지 않습니다/)
})


test('a removed target blocks by name until explicitly unticked; an old click cannot apply the remaining draft', async () => {
  const h = mixedDraft()
  const old = h.byId('model-section-save').props.onClick
  changeElsewhere(h, d => { d.profiles = d.profiles.filter(row => row.name !== 'other') })
  assert.equal(h.byId('model-section-save').props.disabled, true); assert.match(text(h.tree), /찾을 수 없어.*other/)
  h.check('model-target-other', false); old(); await h.flush(); assert.equal(h.calls.length, 0)
  h.click('model-section-save'); await h.flush()
  assert.deepEqual(h.applied.map(stage), stages)
  assert.deepEqual(h.applied.at(-1).body.updates.map(u => u.profile).sort(), ['claire', 'default'])
})

for (const change of ['installation', 'source-digest', 'source-raw', 'definition']) test(`excluded origin ${change} between custom preview and apply refuses the write`, async () => {
  const data = customSpareStatus()
  const target = data.profiles[0]; target.routing.enabled = true
  target.native_delegation.backend = 'model-router-auto'; target.native_delegation.auto_supported = true
  const h = harness(data); editCustom(h); h.check('model-target-default', true); h.check('model-target-claire', false)
  h.intercept((op, body, run) => {
    const reply = run()
    if (op === 'delegation-preview') {
      const d = h.data(), dto = d.profiles[1].native_delegation
      if (change === 'installation') d.readiness_context.base_identity = '0'.repeat(64)
      if (change === 'source-digest') dto.digest = '0'.repeat(64)
      if (change === 'source-raw') dto.custom_row_digests['model-router-auto']['custom:qa'] = '0'.repeat(64)
      if (change === 'definition') d.slot_capabilities.custom_slots[0].description = 'Changed scope'
    }
    return reply
  })
  h.click('model-section-save'); await h.flush()
  assert.equal(ops(h).filter(op => op === 'delegation-preview').length, 1); assert.equal(ops(h).includes('apply'), false)
})

for (const invalid of ['receipt-id', 'receipt-sha', 'unknown', 'effective-readback']) test(`a terminal ${invalid} failure is not retried or reloaded over the draft`, async () => {
  const h = harness(customSpareStatus()); editCustom(h)
  h.intercept((op, body, run) => {
    const result = run()
    if (op === 'apply') {
      if (invalid === 'receipt-id') result.plan_id = 'not-ours'
      if (invalid === 'receipt-sha') delete result.store_sha256
      if (invalid === 'unknown') return { status: 'unknown' }
      if (invalid === 'effective-readback') h.data().profiles[1].native_delegation.auto_custom_slot_policy = {}
    }
    return result
  })
  h.click('model-section-save'); await h.flush()
  assert.equal(ops(h).filter(op => op === 'apply').length, 1)
  assert.equal(h.byId('model-section-save').props.disabled, true)
  assert.equal(Object.values(h.storage.get('native-settings-save-fences-v1'))[0].state, 'unknown')
})

for (const tamper of ['identity', 'same-revision-store-bytes']) test(`custom edit keeps its original authority before clicking: ${tamper}`, async () => {
  const h = harness(customSpareStatus()); editCustom(h)
  const oldClick = h.byId('model-section-save').props.onClick
  changeElsewhere(h, data => {
    if (tamper === 'identity') data.readiness_context.base_identity = 'f'.repeat(64)
    else data.store_sha256 = 'f'.repeat(64)
  })
  assert.equal(h.byId('model-section-save').props.disabled, true)
  assert.match(text(h.tree), /설치 또는 저장소 기준이 바뀌었습니다/)
  oldClick(); await h.flush()
  assert.equal(h.calls.length, 0, 'neither a new render nor an earlier click may adopt the new authority')
})

function deletionStatus(count = 3, distinct = false, custom = false) {
  const data = customSpareStatus()
  for (let i = 0; i < 8; i++) data.profiles.push({ ...structuredClone(data.profiles[0]), name: `fixture-${i}` })
  data.slot_capabilities.builtin_v3_batch_schema = 1
  for (const row of data.profiles) {
    const dto = row.native_delegation
    dto.backend = 'model-router-auto'; dto.auto_supported = true; dto.auto_policy_schema = 3
    row.routing.enabled = true
    const models = ['spare-a', 'spare-b', 'spare-c'].slice(0, count)
    if (distinct && row.name !== 'claire') models[0] = 'receiver-only'
    const map = custom ? dto.auto_custom_slot_policy : dto.auto_slot_policy
    map[custom ? 'custom:qa' : 'code-complex'] = { mode: 'custom', chain: models.map(model => ({ provider: 'vendor', model })) }
  }
  return data
}

for (const custom of [false, true]) test(`delete-only preserves ten receivers' different surviving routes (${custom ? 'custom' : 'built-in'})`, async () => {
  const h = harness(deletionStatus(3, true, custom)), id = custom ? 'custom:qa' : 'code-complex'
  h.click(`slot-${id}-spare-remove-1`); h.click('model-target-all')
  assert.equal(h.byId('model-section-save').props.disabled, false)
  h.click('model-section-save'); await h.flush()
  assert.equal(h.applied.length, 1)
  const body = h.applied[0].body
  assert.equal(body.updates.length, 11)
  for (const update of body.updates) {
    const patch = custom ? update.custom_slot_policy_patch : update.slot_policy_patch
    const expected = [update.profile === 'claire' ? 'spare-a' : 'receiver-only', 'spare-c']
    assert.deepEqual(Object.keys(patch), [id])
    assert.deepEqual(patch[id].chain.map(row => row.model), expected)
    const dto = h.data().profiles.find(row => row.name === update.profile).native_delegation
    assert.deepEqual((custom ? dto.auto_custom_slot_policy : dto.auto_slot_policy)[id].chain.map(row => row.model), expected)
    if (update.profile !== 'claire') assert.equal(patch[id].chain.some(row => row.model === 'spare-a'), false)
  }
  assert.doesNotMatch(text(h.tree), /자동으로 다시 불러오지 않았습니다/, 'different per-target survivors still count as fully saved edits')
})

for (const count of [1, 2]) for (const custom of [false, true]) test(`deleting all ${count} spare rows saves OFF across eleven targets (${custom ? 'custom' : 'built-in'})`, async () => {
  const h = harness(deletionStatus(count, false, custom)), id = custom ? 'custom:qa' : 'code-complex'
  for (let n = 0; n < count; n++) h.click(`slot-${id}-spare-remove-0`)
  h.click('model-target-all')
  assert.equal(h.selectValue(`slot-${id}-fallback-mode`), 'off')
  assert.equal(h.byId('model-section-save').props.disabled, false)
  h.click('model-section-save'); await h.flush()
  assert.equal(h.applied.length, 1)
  assert.equal(h.applied[0].body.updates.length, 11)
  for (const update of h.applied[0].body.updates) {
    const patch = custom ? update.custom_slot_policy_patch : update.slot_policy_patch
    assert.deepEqual(patch[id], { mode: 'off', chain: [] })
    const dto = h.data().profiles.find(row => row.name === update.profile).native_delegation
    assert.deepEqual((custom ? dto.auto_custom_slot_policy : dto.auto_slot_policy)[id], { mode: 'off', chain: [] })
  }
})

for (const custom of [false, true]) test(`an unmatched deleted route names its receiver and blocks the whole save (${custom ? 'custom' : 'built-in'})`, async () => {
  const data = deletionStatus(3, true, custom), id = custom ? 'custom:qa' : 'code-complex'
  const dto = data.profiles.find(row => row.name === 'fixture-3').native_delegation
  ;(custom ? dto.auto_custom_slot_policy : dto.auto_slot_policy)[id].chain[1].model = 'different-row'
  const h = harness(data)
  h.click(`slot-${id}-spare-remove-1`); h.click('model-target-all')
  assert.equal(h.byId('model-section-save').props.disabled, true)
  assert.match(text(h.tree), /fixture-3.*삭제할 예비 모델/)
  h.byId('model-section-save').props.onClick(); await h.flush()
  assert.equal(h.calls.length, 0)
})

for (const at of ['first-apply', 'followup-preview', 'first-preview']) test(`every unified stage pins the installation without custom edits: swap at ${at}`, async () => {
  const h = harness(deletionStatus())
  if (at !== 'first-preview') h.click('slot-code-complex-spare-remove-1')
  h.input('model-main-model', 'next-main'); h.click('model-target-all')
  const previews = []
  h.intercept((op, body, run) => {
    if (op.endsWith('preview')) previews.push({ op, identity: h.data().readiness_context.base_identity, body: structuredClone(body) })
    const reply = run()
    if ((at === 'first-apply' && op === 'apply' && h.applied.length === 1) ||
        (at === 'followup-preview' && op === 'preview' && h.applied.length === 1) ||
        (at === 'first-preview' && op === 'preview')) h.data().readiness_context.base_identity = 'f'.repeat(64)
    return reply
  })
  h.click('model-section-save'); await h.flush()
  assert.deepEqual(h.applied.map(stage), at === 'first-preview' ? [] : ['builtins'])
  assert.equal(h.calls.filter(call => call.operation === 'apply').length, at === 'first-preview' ? 0 : 1)
  assert.ok(previews.length)
  for (const preview of previews) {
    assert.equal(preview.identity, 'd'.repeat(64), 'no preview may issue against the replacement installation')
    assert.equal(preview.body.expected_base_identity, 'd'.repeat(64))
  }
  assert.match(text(h.tree), /설치가 바뀌었습니다/)
})

for (const custom of [false, true]) test(`cancelled blank rows cannot erase net deletion (${custom ? 'custom' : 'built-in'})`, async () => {
  const h = harness(deletionStatus(3, true, custom)), id = custom ? 'custom:qa' : 'code-complex'
  h.click(`slot-${id}-spare-remove-1`)
  h.click(`slot-${id}-fallback-add`); h.click(`slot-${id}-spare-remove-2`)
  h.click('model-target-all'); h.click('model-section-save'); await h.flush()
  assert.equal(h.applied.length, 1)
  assert.equal(h.applied[0].body.updates.length, 11)
  for (const update of h.applied[0].body.updates) {
    const patch = custom ? update.custom_slot_policy_patch : update.slot_policy_patch
    assert.deepEqual(patch[id].chain.map(row => row.model), [update.profile === 'claire' ? 'spare-a' : 'receiver-only', 'spare-c'])
  }
})

for (const when of ['before-click', 'first-status']) test(`negotiated protection cannot downgrade to legacy (${when})`, async () => {
  const h = harness(customSpareStatus()); h.input('model-main-model', 'pending')
  const old = h.byId('model-section-save').props.onClick
  const downgrade = data => { delete data.slot_capabilities.unified_save_schema; data.readiness_context.base_identity = 'f'.repeat(64) }
  if (when === 'before-click') {
    changeElsewhere(h, downgrade)
    assert.equal(h.byId('model-section-save').props.disabled, true)
    old()
  } else {
    h.intercept((op, body, run) => { if (op === 'status') downgrade(h.data()); return run() })
    h.click('model-section-save')
  }
  await h.flush()
  assert.equal(h.calls.some(call => call.operation.endsWith('preview') || call.operation === 'apply'), false)
  assert.match(text(h.tree), /저장 기능이 바뀌었습니다|설치 또는 저장소 기준이 바뀌었습니다/)
})

test('a draft opened on the older service keeps its original legacy wire', async () => {
  const h = harness(nativeStatus()); h.input('model-main-model', 'legacy-main')
  h.click('model-section-save'); await h.flush()
  assert.ok(h.calls.some(call => call.operation === 'apply'))
  const body = h.calls.find(call => call.operation === 'preview').body
  assert.equal('expected_base_identity' in body, false); assert.equal('expected_store_sha256' in body, false)
})

for (const afterModel of [false, true]) for (const tamper of ['source-row', 'foreign-unknown-fence']) test(`last awaited status checks the complete custom boundary (${tamper}, after model=${afterModel})`, async () => {
  const data = customSpareStatus(), target = data.profiles.find(row => row.name === 'default')
  target.routing.enabled = true; target.native_delegation.backend = 'model-router-auto'; target.native_delegation.auto_supported = true
  const h = harness(data); editCustom(h); h.check('model-target-default', true); h.check('model-target-claire', false)
  if (afterModel) h.input('model-main-model', 'next-main')
  let previewed = false, injected = false
  h.intercept((op, body, run) => {
    if (op === 'delegation-preview' && body.updates[0].custom_slot_policy_patch) {
      previewed = true
      assert.deepEqual(body.expected_origin, { profile: 'claire', digest: h.data().profiles.find(row => row.name === 'claire').native_delegation.digest })
    }
    const fences = h.storage.get('native-settings-save-fences-v1', {})
    const scope = Object.keys(fences)[0]
    if (!injected && previewed && op === 'status' && fences[scope]?.state === 'pending') {
      injected = true
      if (tamper === 'source-row') h.data().profiles.find(row => row.name === 'claire').native_delegation.custom_row_digests['model-router-auto']['custom:qa'] = 'f'.repeat(64)
      else h.storage.set('native-settings-save-fences-v1', { [scope]: { ...fences[scope], id: 'foreign-owner', state: 'unknown' } })
    }
    return run()
  })
  h.click('model-section-save'); await h.flush()
  assert.equal(injected, true)
  assert.deepEqual(h.applied.map(stage), afterModel ? ['models'] : [])
  assert.equal(h.calls.filter(call => call.operation === 'apply').length, afterModel ? 1 : 0)
  assert.deepEqual(h.data().profiles.find(row => row.name === 'default').native_delegation.auto_custom_slot_policy, {})
  if (tamper === 'source-row') assert.equal(Object.values(h.storage.get('native-settings-save-fences-v1', {})).some(record => record.state === 'pending'), false, 'an untransmitted custom step cannot leave a live pending fence')
  if (tamper === 'foreign-unknown-fence') {
    const record = Object.values(h.storage.get('native-settings-save-fences-v1'))[0]
    assert.equal(record.id, 'foreign-owner'); assert.equal(record.state, 'unknown')
  }
})

test('a one-click model/custom save keeps the independent definition draft visible', async () => {
  const data = customSpareStatus(); data.slot_capabilities.custom_slots_supported = true
  const h = harness(data)
  h.click('custom-slot-add'); h.input('custom-slot-1-id', 'notes'); h.input('custom-slot-1-label', 'NOTES'); h.input('custom-slot-1-description', 'Notes draft')
  editCustom(h); h.input('model-main-model', 'next-main')
  h.click('model-section-save'); await h.flush()
  assert.deepEqual(h.applied.map(stage), ['models', 'custom'])
  assert.equal(h.byId('custom-slot-1-id').props.value, 'notes')
  assert.equal(h.byId('custom-slot-1-label').props.value, 'NOTES')
  assert.equal(h.byId('custom-slot-1-description').props.value, 'Notes draft')
  assert.match(text(h.tree), /자동으로 다시 불러오지 않았습니다/)
  assert.equal(h.calls.some(call => call.operation === 'custom-slots-preview'), false)
})

for (const custom of [false, true]) test(`editing a row before deleting it cannot bypass the mixed receiver guard (${custom ? 'custom' : 'builtin'})`, async () => {
  const h = harness(deletionStatus(3, true, custom)), id = custom ? 'custom:qa' : 'code-complex'
  h.input(`slot-${id}-spare-model-1`, 'temporary-before-delete')
  h.click(`slot-${id}-spare-remove-1`)
  h.input(`slot-${id}-spare-model-1`, 'edited-c')
  h.click('model-target-all')
  assert.equal(h.byId('model-section-save').props.disabled, true)
  assert.match(text(h.tree), /default.*삭제와 다른 체인 편집/)
  h.byId('model-section-save').props.onClick(); await h.flush()
  assert.equal(h.calls.length, 0)
  for (const row of h.data().profiles.filter(row => row.name !== 'claire')) {
    const map = custom ? row.native_delegation.auto_custom_slot_policy : row.native_delegation.auto_slot_policy
    assert.deepEqual(map[id].chain.map(route => route.model), ['receiver-only', 'spare-b', 'spare-c'])
  }
})

test('the final native status checks an excluded builtin origin, not just its installation', async () => {
  const h = harness(deletionStatus(3, true)), before = structuredClone(h.data().profiles.find(row => row.name === 'default').native_delegation.auto_slot_policy)
  h.click('slot-code-complex-spare-remove-1'); h.check('model-target-default', true); h.check('model-target-claire', false)
  let changed = false
  h.intercept((op, body, run) => {
    const pending = Object.values(h.storage.get('native-settings-save-fences-v1', {})).some(f => f.state === 'pending')
    if (op === 'status' && pending && !changed) {
      changed = true
      const dto = h.data().profiles.find(row => row.name === 'claire').native_delegation
      dto.auto_slot_policy['code-complex'].chain[0].model = 'external-source-edit'; dto.digest = 'f'.repeat(64)
    }
    return run()
  })
  h.click('model-section-save'); await h.flush()
  assert.equal(changed, true); assert.equal(h.calls.filter(call => call.operation === 'apply').length, 0)
  assert.deepEqual(h.data().profiles.find(row => row.name === 'default').native_delegation.auto_slot_policy, before)
  assert.equal(Object.values(h.storage.get('native-settings-save-fences-v1', {})).some(f => f.state === 'pending'), false)
})

test('an identified follow-up partial receipt remains visible with applied and remaining targets', async () => {
  const data = customSpareStatus()
  for (const row of data.profiles) { row.routing.enabled = true; row.native_delegation.backend = 'model-router-auto'; row.native_delegation.auto_supported = true }
  const h = harness(data); editCustom(h); h.input('model-main-model', 'next-main'); h.click('model-target-all'); h.check('model-target-claire', false)
  let updates, partial
  h.intercept((op, body, run) => {
    if (op === 'delegation-preview') updates = structuredClone(body.updates)
    if (op === 'apply' && h.applied.length === 1) {
      const first = updates[0], rest = updates.slice(1)
      Object.assign(h.data().profiles.find(row => row.name === first.profile).native_delegation.auto_custom_slot_policy, first.custom_slot_policy_patch)
      partial = { status: 'partial', plan_id: body.plan_id, revision: h.data().revision,
        applied: [{ profile: first.profile, key: 'delegation.backends.model-router-auto.slot_policy' }],
        remaining: rest.map(row => ({ profile: row.profile, key: 'delegation.backends.model-router-auto.slot_policy' })) }
      return partial
    }
    return run()
  })
  const oldClick = h.byId('model-section-save').props.onClick
  h.click('model-section-save'); await h.flush()
  assert.ok(partial)
  assert.match(text(h.tree), /일부만 저장했습니다/)
  assert.doesNotMatch(text(h.tree), /‘사용자지정 예비 모델’: 저장 결과를 확인할 수 없습니다/)
  const details = [...walk(h.tree)].filter(node => node.type === 'pre').map(node => text(node))
    .find(value => value.includes('사용자지정 예비 모델') && value.includes('remaining'))
  assert.ok(details, 'both successful and partial receipts must be available in details')
  assert.deepEqual(JSON.parse(details)['사용자지정 예비 모델'], partial)
  oldClick(); await h.flush()
  assert.equal(h.calls.filter(call => call.operation === 'apply').length, 2, 'partial results must never be replayed')
})

for (const custom of [false, true]) test(`new-row cancellation is neutral after ordinary edits (${custom ? 'custom' : 'builtin'})`, async () => {
  const bodies = []
  for (const cancellation of ['none', 'blank', 'edited-and-moved']) {
    const h = harness(deletionStatus(3, true, custom)), id = custom ? 'custom:qa' : 'code-complex'
    h.input(`slot-${id}-spare-model-0`, 'z')
    if (cancellation !== 'none') {
      h.click(`slot-${id}-fallback-add`)
      let index = 3
      if (cancellation === 'edited-and-moved') {
        h.input(`slot-${id}-spare-provider-3`, 'new-provider'); h.input(`slot-${id}-spare-model-3`, 'new-value')
        h.click(`slot-${id}-spare-up-3`); h.click(`slot-${id}-spare-up-2`); index = 1
      }
      h.click(`slot-${id}-spare-remove-${index}`)
    }
    h.click('model-target-all')
    assert.equal(h.byId('model-section-save').props.disabled, false, cancellation)
    h.click('model-section-save'); await h.flush()
    assert.equal(h.applied.length, 1)
    bodies.push(h.applied[0].body)
    for (const update of h.applied[0].body.updates) {
      const patch = custom ? update.custom_slot_policy_patch : update.slot_policy_patch
      assert.deepEqual(patch[id].chain.map(row => row.model), ['z', 'spare-b', 'spare-c'])
    }
    assert.equal(JSON.stringify(h.applied[0].body).includes('spareRowOrigins'), false)
  }
  assert.deepEqual(bodies[1], bodies[0]); assert.deepEqual(bodies[2], bodies[0])
})

for (const custom of [false, true]) test(`an original row retains deletion identity after blank text and moves (${custom ? 'custom' : 'builtin'})`, async () => {
  const h = harness(deletionStatus(3, true, custom)), id = custom ? 'custom:qa' : 'code-complex'
  h.input(`slot-${id}-spare-provider-1`, ''); h.input(`slot-${id}-spare-model-1`, '')
  h.click(`slot-${id}-spare-down-1`); h.click(`slot-${id}-spare-remove-2`)
  h.input(`slot-${id}-spare-model-1`, 'edited-c'); h.click('model-target-all')
  assert.equal(h.byId('model-section-save').props.disabled, true)
  assert.match(text(h.tree), /default.*삭제와 다른 체인 편집/)
  h.byId('model-section-save').props.onClick(); await h.flush(); assert.equal(h.calls.length, 0)
})

for (const wroteUnconfirmed of [false, true]) test(`empty partial confirmation never claims some saved or definitely no writes (unconfirmed write=${wroteUnconfirmed})`, async () => {
  const data = customSpareStatus()
  for (const row of data.profiles) { row.routing.enabled = true; row.native_delegation.backend = 'model-router-auto'; row.native_delegation.auto_supported = true }
  const h = harness(data); editCustom(h); h.input('model-main-model', 'next-main'); h.click('model-target-all'); h.check('model-target-claire', false)
  let updates, partial
  h.intercept((op, body, run) => {
    if (op === 'delegation-preview') updates = structuredClone(body.updates)
    if (op === 'apply' && h.applied.length === 1) {
      if (wroteUnconfirmed) Object.assign(h.data().profiles.find(row => row.name === updates[0].profile).native_delegation.auto_custom_slot_policy, updates[0].custom_slot_policy_patch)
      partial = { status: 'partial', plan_id: body.plan_id, revision: h.data().revision, applied: [],
        remaining: updates.map(row => ({ profile: row.profile, key: 'delegation.backends.model-router-auto.slot_policy' })) }
      return partial
    }
    return run()
  })
  h.click('model-section-save'); await h.flush()
  const outcome = [...walk(h.tree)].find(node => node.props?.['aria-live'] === 'polite')
  assert.match(text(outcome), /모델 변경.*저장했습니다.*이 단계에서 저장이 확인된 항목은 없습니다/)
  assert.doesNotMatch(text(outcome), /사용자지정 예비 모델’: 일부만 저장했습니다|아무것도 저장하지 않았|설정은 변경되지 않았/)
  const details = [...walk(outcome)].filter(node => node.type === 'pre').map(node => text(node)).find(value => value.includes('remaining'))
  assert.deepEqual(JSON.parse(details)['사용자지정 예비 모델'], partial)
  assert.equal(h.calls.filter(call => call.operation === 'apply').length, 2)
  const first = h.data().profiles.find(row => row.name === updates[0].profile).native_delegation.auto_custom_slot_policy
  assert.equal(Boolean(first['custom:qa']), wroteUnconfirmed)
})

for (const custom of [false, true]) test(`reverting a structural edit resets origins and deletion intent (${custom ? 'custom' : 'builtin'})`, async () => {
  for (const finalEdit of ['ordinary', 'mixed']) {
    const h = harness(deletionStatus(3, true, custom)), id = custom ? 'custom:qa' : 'code-complex'
    h.click(`slot-${id}-spare-remove-1`); h.click(`slot-${id}-fallback-add`)
    h.input(`slot-${id}-spare-provider-2`, 'vendor'); h.input(`slot-${id}-spare-model-2`, 'spare-b'); h.click(`slot-${id}-spare-up-2`)
    assert.equal(h.byId('model-section-save').props.disabled, true, 'restoring the original value is not an edit')
    if (finalEdit === 'ordinary') h.input(`slot-${id}-spare-model-0`, 'z')
    else {
      h.input(`slot-${id}-spare-model-1`, 'temp'); h.click(`slot-${id}-spare-remove-1`); h.input(`slot-${id}-spare-model-1`, 'd')
    }
    h.click('model-target-all')
    assert.equal(h.byId('model-section-save').props.disabled, finalEdit === 'mixed')
    h.byId('model-section-save').props.onClick(); await h.flush()
    assert.equal(h.applied.length, finalEdit === 'ordinary' ? 1 : 0)
  }
})
