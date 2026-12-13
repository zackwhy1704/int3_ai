// Page tests for the launcher UI (app.js) with no browser and no dependencies: the real app.js runs in a vm
// against a fake DOM built from index.html's ids (each element's initial `hidden` as written), and every
// Rust command is scripted. Run: node launcher/ui/test_app.mjs
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import vm from 'node:vm'
import assert from 'node:assert/strict'

const here = path.dirname(fileURLToPath(import.meta.url))
const HTML = readFileSync(path.join(here, 'index.html'), 'utf8')
const APP = readFileSync(path.join(here, 'app.js'), 'utf8')

function fakeEl(id, hidden = false) {
  const el = {
    id, hidden, textContent: '', value: '', disabled: false, className: '', dataset: {}, open: false, children: [],
    attrs: {}, listeners: {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    focus() {}, showModal() { this.open = true }, close() { this.open = false }, click() { if (this.onclick) this.onclick({ preventDefault() {} }) },
    setAttribute(k, v) { this.attrs[k] = v }, getAttribute(k) { return this.attrs[k] ?? null },
    append() {}, appendChild(c) { return c }, replaceChildren() {}, querySelector: () => fakeEl('q'), querySelectorAll: () => [],
    addEventListener(t, f) { (this.listeners[t] ||= []).push(f) },
  }
  el.lastChild = { textContent: '' }
  return el
}

function page(commands) {
  const els = {}
  for (const m of HTML.matchAll(/<[a-zA-Z][^>]*\bid="([^"]+)"[^>]*>/g)) {
    els[m[1]] = fakeEl(m[1], /\shidden(\s|>|=|\/)/.test(m[0]))
  }
  const calls = []
  const winListeners = {}
  const window = {
    __TAURI__: {
      core: {
        invoke: async (cmd, args) => {
          calls.push(cmd)
          const h = commands[cmd]
          if (h === undefined) return {}
          return typeof h === 'function' ? h(args) : h
        },
      },
      event: { listen: async () => () => {} },
    },
    addEventListener(t, f) { (winListeners[t] ||= []).push(f) },
  }
  const document = {
    getElementById: id => els[id] || (els[id] = fakeEl(id)),
    querySelectorAll: () => [],
    createElement: () => fakeEl('new'),
  }
  const timers = []
  const ctx = vm.createContext({
    window, document, console, Date, Promise, String, Math, JSON, Error, Object, Array, Number, Boolean,
    setTimeout: (f, ms) => { const t = setTimeout(f, ms); timers.push(t); return t },
    clearTimeout,
    setInterval: (f, ms) => { const t = setInterval(f, ms); timers.push(t); return t },
    clearInterval,
  })
  vm.runInContext(APP, ctx)
  return {
    els, calls,
    fire: async t => { for (const f of winListeners[t] || []) await f() },
    view: () => ['gethermes', 'signin', 'app'].filter(v => !els[`view-${v}`].hidden),
    stop: () => timers.forEach(t => { clearTimeout(t); clearInterval(t) }),
  }
}

const tick = (ms = 50) => new Promise(r => setTimeout(r, ms))
async function until(cond, ms = 6000) {
  const end = Date.now() + ms
  while (Date.now() < end) { if (cond()) return; await tick(25) }
  assert.fail('timed out waiting')
}

const READY = { found: true, version: '2026.8299.1770.0', installing: false, os_supported: true }
const ME = { user: { name: 'Priya', email: 'priya@example.com' }, tenant: { name: 'Example', launch_mode: 'local' }, brains: [] }
const STATUS_OK = { found: true, version: '2026.8299.1770.0', policy: { state: 'supported', message: '' }, running: false }

const tests = {
  async 'no known server: the invite screen, with the explanation'() {
    const p = page({ hermes_present: READY, status: { signed_in: false, server_known: false, email_signin: false } })
    await p.fire('DOMContentLoaded')
    await until(() => p.view()[0] === 'signin')
    assert.equal(p.els['step-invite'].hidden, false)
    assert.equal(p.els['step-email'].hidden, true)
    assert.equal(p.els['use-email'].hidden, true, 'no way to the email screen')
    assert.match(p.els['signin-error'].textContent, /doesn't know your int3 server/)
    p.stop()
  },
  async 'known server, email not available: the invite screen, no email link'() {
    const p = page({ hermes_present: READY, status: { signed_in: false, server_known: true, email_signin: false } })
    await p.fire('DOMContentLoaded')
    await until(() => p.view()[0] === 'signin')
    assert.equal(p.els['step-invite'].hidden, false)
    assert.equal(p.els['step-email'].hidden, true)
    assert.equal(p.els['use-email'].hidden, true)
    assert.equal(p.els['signin-error'].hidden, true)
    p.stop()
  },
  async 'known server, email available: email first with "Have an invite link?"'() {
    const p = page({ hermes_present: READY, status: { signed_in: false, server_known: true, email_signin: true } })
    await p.fire('DOMContentLoaded')
    await until(() => p.view()[0] === 'signin')
    assert.equal(p.els['step-email'].hidden, false)
    assert.equal(p.els['step-invite'].hidden, true)
    assert.equal(p.els['have-invite'].hidden, false)
    p.stop()
  },
  async 'the page as written (before any script) shows the invite step, never email'() {
    const p = page({})
    assert.equal(p.els['step-invite'].hidden, false)
    assert.equal(p.els['step-email'].hidden, true)
    assert.equal(p.els['have-invite'].hidden, true)
    p.stop()
  },
  async 'Launch with Hermes removed: Get Hermes with the reason, then the Library once it is back'() {
    let present = READY
    const p = page({ hermes_present: () => present, status: { signed_in: true, server_known: true }, me: ME, hermes_status: STATUS_OK,
                     install_progress: { running: false } })
    await p.fire('DOMContentLoaded')
    await until(() => p.view()[0] === 'app')
    present = { found: false, installing: false, os_supported: true }
    p.els.launch.onclick()
    await until(() => p.view()[0] === 'gethermes')
    assert.equal(p.els['gethermes-reason'].hidden, false)
    assert.match(p.els['gethermes-reason'].textContent, /^Hermes was removed/)
    assert.ok(!p.calls.includes('launch_local'), 'no launch attempted')
    present = READY
    await until(() => p.view()[0] === 'app', 8000)
    assert.equal(p.els['gethermes-reason'].hidden, true)
    p.stop()
  },
  async 'Launch that finds Hermes not answering (hermes_missing from Rust): Get Hermes with the reason'() {
    let present = READY
    let launched = 0
    const p = page({ hermes_present: () => present, status: { signed_in: true, server_known: true }, me: ME, hermes_status: STATUS_OK,
                     install_progress: { running: false },
                     launch_local: () => { launched++; present = { found: false, installing: true, why: "it doesn't answer", os_supported: true }
                                           throw { kind: 'hermes_missing', message: "Hermes isn't responding (it doesn't answer). int3 carries on by itself once it is ready, or install it again here." } } })
    await p.fire('DOMContentLoaded')
    await until(() => p.view()[0] === 'app')
    p.els.launch.onclick()
    await until(() => p.view()[0] === 'gethermes')
    assert.equal(launched, 1)
    assert.match(p.els['gethermes-reason'].textContent, /^Hermes isn't responding/)
    assert.equal(p.els['launch-msg'].hidden, true, 'no error line on the Library')
    p.stop()
  },
  async 'refocusing int3 re-checks Hermes: removed while open -> Get Hermes'() {
    let present = READY
    const p = page({ hermes_present: () => present, status: { signed_in: true, server_known: true }, me: ME, hermes_status: STATUS_OK,
                     install_progress: { running: false } })
    await p.fire('DOMContentLoaded')
    await until(() => p.view()[0] === 'app')
    const before = p.calls.filter(c => c === 'hermes_present').length
    await p.fire('focus')
    await tick()
    assert.equal(p.view()[0], 'app', 'still there: stays in the Library')
    assert.ok(p.calls.filter(c => c === 'hermes_present').length > before, 'focus re-checked')
    present = { found: false, installing: false, os_supported: true }
    await p.fire('focus')
    await until(() => p.view()[0] === 'gethermes')
    assert.match(p.els['gethermes-reason'].textContent, /^Hermes was removed/)
    p.stop()
  },
}

let failed = 0
for (const [name, t] of Object.entries(tests)) {
  try { await t(); console.log(`ok   ${name}`) } catch (e) { failed++; console.log(`FAIL ${name}\n     ${e.message}`) }
}
console.log(failed ? `${failed} failed` : `${Object.keys(tests).length} passed`)
process.exit(failed ? 1 : 0)
