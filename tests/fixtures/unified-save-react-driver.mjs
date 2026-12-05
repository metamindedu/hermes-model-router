// The Python test owns the service and YAML. Only Desktop primitives, query/CLI transport,
// and scoped client storage are substituted; RouterPage runs with real React and DOM events.
import assert from 'node:assert/strict'
import { readFileSync, readSync, writeSync } from 'node:fs'
import { createRequire } from 'node:module'
import path from 'node:path'

const [scenario, pluginPath, desktopPackage] = process.argv.slice(2)
const require = createRequire(path.resolve(desktopPackage))
const dependencies = ['jsdom', 'react', 'react-dom/client', 'react/jsx-runtime']
for (const name of dependencies) {
  try { require.resolve(name) } catch (error) {
    if (error.code !== 'MODULE_NOT_FOUND') throw error
    console.error(`Optional Desktop test dependency is missing: ${name}`)
    process.exit(77)
  }
}
const { JSDOM } = require('jsdom')
const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://fixture.invalid/' })
globalThis.window = dom.window
globalThis.document = dom.window.document
globalThis.IS_REACT_ACT_ENVIRONMENT = true
const React = require('react')
const { createRoot } = require('react-dom/client')
const runtime = require('react/jsx-runtime')
const { jsx } = runtime

// One synchronous line per request/reply. The host still returns promises to the page;
// React.act can drain them without sleeps or an arbitrary delay after clicking Save.
function rpc(op, body = {}, phase = null) {
  writeSync(1, JSON.stringify({ op, body, phase }) + '\n')
  const buffer = Buffer.alloc(65536), chunks = []
  for (;;) {
    const n = readSync(0, buffer, 0, buffer.length, null)
    if (!n) throw new Error(`Python bridge closed during ${op}`)
    chunks.push(Buffer.from(buffer.subarray(0, n)))
    if (buffer[n - 1] === 10) return JSON.parse(Buffer.concat(chunks).toString('utf8'))
  }
}

const store = new Map()
const ctx = { storage: {
  get: (key, fallback) => structuredClone(store.has(key) ? store.get(key) : fallback),
  set: (key, value) => store.set(key, structuredClone(value)),
} }
const fences = () => store.get('native-settings-save-fences-v1') || {}
const fence = () => Object.values(fences())[0]
let foreign = null
function request(op, body) {
  const pending = fence()
  const result = rpc(op, body, pending?.state)
  if (scenario === 'foreign-custom' && op === 'status' && pending?.state === 'pending' && !foreign) {
    // A second client acquired this scope while the status read was outstanding.
    foreign = { ...pending, state: 'unknown', id: 'other-save' }
    fences()[pending.scopeKey] = structuredClone(foreign)
  }
  return result
}
let data = request('init', {})
const host = {
  state: Object.fromEntries(Object.entries({ profile: 'default', connectionId: 'local', gateway: 'open' })
    .map(([key, value]) => [key, { get: () => value }])),
  request: async (_, { argv }) => {
    const op = argv[argv.indexOf('model-router') + 1]
    return { code: 0, output: 'MODEL_ROUTER_JSON:' + JSON.stringify(request(op, JSON.parse(argv.at(-1)))) + '\n' }
  },
}
const empty = () => null
const sdk = {
  host, useValue: atom => atom.get(),
  useQuery: () => ({ data, isPending: false, isFetching: false, isError: false,
    refetch: async () => ({ data: data = request('status', {}) }) }),
  Button: ({ id, disabled, onClick, children }) => jsx('button', { id, disabled: !!disabled, onClick, children }),
  Input: ({ id, value, onChange, disabled }) => jsx('input', { id, value, onChange, disabled: !!disabled }),
  Checkbox: ({ id, disabled, checked, onCheckedChange }) => jsx('input', { type: 'checkbox', id,
    disabled, checked: !!checked, onChange: event => onCheckedChange(event.target.checked) }),
  Badge: ({ children }) => jsx('span', { children }), Select: ({ children }) => jsx('div', { children }),
  SelectTrigger: ({ id }) => jsx('span', { id }), SelectContent: empty, SelectItem: empty, SelectValue: empty,
  GlyphSpinner: empty, Codicon: empty,
}
const code = readFileSync(pluginPath, 'utf8')
  .replace(/import\s*\{([^}]+)\}\s*from\s*'(@hermes\/plugin-sdk|react|react\/jsx-runtime)'/g,
    (_, names, mod) => `const {${names}} = ${mod === 'react' ? 'React' : mod === 'react/jsx-runtime' ? 'runtime' : 'sdk'};`)
  .replace("import * as DesktopSDK from '@hermes/plugin-sdk'", 'const DesktopSDK = sdk;')
  .replace(/export default /g, 'const pluginDefinition = ').replace(/^export\s+/gm, '')
const { RouterPage, pluginDefinition } = new Function('sdk', 'React', 'runtime', code + '\nreturn {RouterPage, pluginDefinition}')(
  sdk, React, runtime)
pluginDefinition.register({ ...ctx, registerSettingsPage() {}, registerMany() {} })
const root = createRoot(document.getElementById('root'))
const byId = id => document.getElementById(id)
async function click(id) {
  const element = byId(id)
  assert.ok(element && !element.disabled, `Missing or disabled: ${id}`)
  await React.act(async () => element.click())
}
async function input(id, value) {
  const element = byId(id)
  assert.ok(element && !element.disabled, `Missing or disabled: ${id}`)
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, 'value').set.call(element, value)
    element.dispatchEvent(new dom.window.Event('input', { bubbles: true }))
  })
}
try {
  await React.act(async () => root.render(jsx(RouterPage, { ctx })))
  const definition = scenario === 'definition'
  const orphanCleanup = scenario === 'orphan-cleanup-custom'
  const inactiveCleanup = scenario === 'inactive-cleanup-custom'
  const slot = definition || scenario.endsWith('-custom') ? 'custom:qa' : 'code-complex'
  if (definition) {
    await click('custom-slot-add')
    await input('custom-slot-2-id', 'notes')
    await input('custom-slot-2-label', 'NOTES')
    await input('custom-slot-2-description', 'Draft description')
  }
  if (orphanCleanup) {
    assert.match(byId('slot-custom:retired-remove-orphan')?.parentElement.textContent || '', /old-only/)
    await click('slot-custom:retired-remove-orphan')
  } else if (inactiveCleanup) {
    assert.match(byId(`slot-${slot}-fallback`)?.textContent || '', /fixture\/a.*fixture\/b.*fixture\/c/)
    assert.equal(byId(`slot-${slot}-spare-remove-0`) === null, true)
    assert.equal(byId(`slot-${slot}-fallback-add`) === null, true)
    await click(`slot-${slot}-clear-inactive-spare`)
    assert.equal(byId(`slot-${slot}-fallback-add`) === null, true)
  } else if (/^(plain|cancel|typed-cancel)-/.test(scenario)) {
    // Edit an original row in place. The cancelled fourth row is a row the profile never stored.
    await input(`slot-${slot}-spare-model-0`, 'z')
    if (!scenario.startsWith('plain-')) {
      await click(`slot-${slot}-fallback-add`)
      if (scenario.startsWith('typed-cancel-')) await input(`slot-${slot}-spare-model-3`, 'never-saved')
      await click(`slot-${slot}-spare-remove-3`)
    }
  } else {
    if (scenario.startsWith('mixed-')) await input(`slot-${slot}-spare-model-1`, 'temporary-b')
    await click(`slot-${slot}-spare-remove-1`)
    if (scenario.startsWith('mixed-')) await input(`slot-${slot}-spare-model-1`, 'd')
    if (scenario.startsWith('blank-') || scenario.startsWith('mixed-cancel-')) {
      await click(`slot-${slot}-fallback-add`)
      await click(`slot-${slot}-spare-remove-2`)
    }
  }
  if (!definition && !orphanCleanup && !inactiveCleanup) {
    await click('model-target-p1')
    await click('model-target-default')
  }
  const modelThenTwoCustomTargets = ['partial-custom', 'locked-custom', 'ambiguous-custom'].includes(scenario)
  if (modelThenTwoCustomTargets) await click('model-target-p2')
  if (definition || modelThenTwoCustomTargets || ['after-model-custom', 'foreign-custom'].includes(scenario)) {
    await input('model-main-model', 'next-main')
  }
  const disabled = byId('model-section-save').disabled
  if (!disabled) await click('model-section-save')
  // The page's save outcome: what it tells the operator, next to the receipts it shows on request.
  const live = document.querySelector('[role="status"][aria-live="polite"]')
  const details = live?.querySelector(':scope > details')
  if (details) await React.act(async () => details.querySelector('summary').click())
  rpc('end', { disabled, alerts: [...document.querySelectorAll('[role=alert]')].map(el => el.textContent),
    live: live ? { heading: live.querySelector(':scope > strong')?.textContent ?? null,
      message: live.querySelector(':scope > p')?.textContent ?? null } : null,
    details: details?.open ? JSON.parse(details.querySelector('pre').textContent) : null,
    fences: fences(), foreign, notes: ['id', 'label', 'description'].map(key => byId(`custom-slot-2-${key}`)?.value) })
} finally {
  await React.act(async () => root.unmount())
  dom.window.close()
}
