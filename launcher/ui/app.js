// int3 launcher UI. Every action is a Rust command (src-tauri/src/main.rs); this page
// never sees a token and stores nothing.
'use strict'

const invoke = (cmd, args) => window.__TAURI__.core.invoke(cmd, args)
const $ = id => document.getElementById(id)

function show(view) {
  for (const v of ['gethermes', 'signin', 'app']) $(`view-${v}`).hidden = v !== view
}

// Prerequisite screen: until hermes::detect() finds Hermes Desktop, show "Get Hermes" and re-check every
// 3 s; resolve (and stop checking) as soon as it is installed. Checking also stops if the window goes away.
function untilHermesInstalled() {
  return new Promise(resolve => {
    let timer = null
    let busy = false
    const stop = () => { if (timer) clearInterval(timer); timer = null }
    window.addEventListener('pagehide', stop, { once: true })
    const check = async () => {
      if (busy) return
      busy = true
      try {
        const p = await invoke('hermes_present')
        if (p.found) {
          stop()
          if (followingInstall) await hermesReady()
          resolve(p)
          return
        }
        if (!timer) {
          // first check: an install started before int3 was (re)opened is still running → follow it
          const ip = await invoke('install_progress').catch(() => null)
          if (ip && ip.running) followInstall()
        }
        // The package is there but not usable yet (the Store is still writing it, or Hermes doesn't answer):
        // not installed. Say so when int3 isn't following an install of its own.
        if (p.installing && !installPoll) {
          $('gethermes-wait').textContent = `Hermes is on this PC but not ready yet: ${p.why}. int3 carries on by itself once it is.`
        }
        if (!p.os_supported) {
          $('gethermes-os').textContent = `Hermes Desktop needs Windows 11 (version 22H2 or later). This PC runs Windows build ${p.os_build}.`
          $('gethermes-os').hidden = false
          $('get-store').disabled = true
        }
        show('gethermes')
        if (!timer) timer = setInterval(check, 3000)
      } catch (e) {
        $('gethermes-wait').textContent = message(e)
        show('gethermes')
        if (!timer) timer = setInterval(check, 3000)
      } finally {
        busy = false
      }
    }
    check()
  })
}

function tab(name) {
  for (const b of document.querySelectorAll('.nav')) b.classList.toggle('active', b.dataset.tab === name)
  for (const t of ['library', 'memory', 'review', 'account']) $(`tab-${t}`).hidden = t !== name
  if (name === 'account') loadAccount()
  if (name === 'memory') loadMemory()
  if (name === 'review') loadReview()
}

function message(e) {
  return (e && e.message) || String(e)
}

// Any command can report that this device was signed out (revoked elsewhere, refresh expired).
async function call(cmd, args) {
  try {
    return await invoke(cmd, args)
  } catch (e) {
    if (e && e.kind === 'signed_out') showSignin('You were signed out on this device. Sign in again.')
    throw e
  }
}

// The background check can sign this device out (local mode: Hermes connected to Hermes Cloud).
window.__TAURI__.event.listen('int3-signed-out', ev => {
  showSignin(String(ev.payload || 'You were signed out on this device.'))
})

// The background check found Hermes's setup changed and the server refused it: the brain has stopped.
// It has its own line (brain-msg): the launch message above it stays as it was.
window.__TAURI__.event.listen('int3-posture-refused', ev => {
  const msg = $('brain-msg')
  msg.hidden = false
  msg.className = 'notice error'
  msg.textContent = `The company brain has stopped: ${String(ev.payload || 'Hermes\'s setup changed')}. Fix it, or click Launch Hermes to set Hermes up again.`
  offerUpdate(msg)
})
window.__TAURI__.event.listen('int3-posture-ok', () => {
  const msg = $('brain-msg')
  msg.hidden = false
  msg.className = 'notice'
  msg.textContent = 'Hermes\'s setup is fine again; the company brain is back.'
})

// One-click install. The install runs in a detached helper (`int3.exe --install-hermes`, install.rs) that
// writes its step and numbers (progress.rs) every 2 s; this page only polls install_progress, so closing
// and reopening int3 mid-install picks the same install up again instead of starting a second winget.
const STEPS = ['found', 'downloading', 'installing', 'ready']
const STORE_OPEN_MSG = 'int3 couldn\'t install Hermes by itself, so the Microsoft Store is open: click Get or Install there. int3 carries on by itself once Hermes is installed.'
let followingInstall = false // this window started or resumed an install: show "✓ Hermes is installed" and notify
let installPoll = null
function stopInstallPoll() { if (installPoll) clearInterval(installPoll); installPoll = null }

function elapsedText(s) {
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`
}

// Which checklist item is current (the ones before it are done). Ready is only ever set by detect().
function currentStep(p) {
  const st = p.state
  if (!st) return 0
  if (st.outcome === 'installed' || st.outcome === 'pending') return 2
  return { starting: 0, found: 1, downloading: 1, installing: 2 }[st.view.step] ?? 0
}

function paintSteps(current, allDone) {
  for (const li of $('install-steps').children) {
    const i = STEPS.indexOf(li.dataset.step)
    li.classList.toggle('done', allDone || i < current)
    li.classList.toggle('current', !allDone && i === current)
  }
}

// One poll result onto the Get Hermes screen. Returns false once the helper is finished with nothing more
// to follow (failed, unavailable, killed), true while it is (or may still be) installing.
function renderInstall(p) {
  const panel = $('install-panel')
  const wait = $('gethermes-wait')
  const st = p.state
  const outcome = st && st.outcome
  if (outcome === 'failed' || outcome === 'unavailable' || p.orphaned) {
    panel.hidden = true
    $('get-store-row').hidden = false
    if (p.orphaned) wait.textContent = 'The install stopped before it finished. Click Install to try again.'
    else {
      wait.textContent = STORE_OPEN_MSG
      call('open_hermes_store').catch(e => { wait.textContent = message(e) })
    }
    return false
  }
  // Nothing running and no state: the helper ended without a word, or (just after Install) it has not taken
  // its lock yet. Seen live on 2026-12-13: the first poll can beat the helper's start, so give it 15 s.
  if (!p.running && !st) return Date.now() - followStarted < 15000
  panel.hidden = false
  $('get-store-row').hidden = true
  wait.textContent = ''
  const current = currentStep(p)
  paintSteps(current, false)
  const v = st ? st.view : {}
  let numbers = ''
  // winget prints no sizes or percentage for Store installs (seen on 2026-12-13): then the page shows the
  // elapsed time (below), the usual range and the Store's own view, from the start of the download.
  if (current === 1) numbers = (!v.no_numbers && p.line) || 'Usually 2–20 minutes. To see it in the Store, click Watch in Microsoft Store.'
  if (outcome === 'pending') numbers = ''
  $('install-numbers').textContent = numbers
  $('install-stuck').hidden = !(v.stalled && current === 1)
  const installing = $('install-steps').querySelector('[data-step="installing"]')
  installing.lastChild.textContent = outcome === 'pending' ? 'Installing (finishing in the Microsoft Store)' : 'Installing'
  $('install-elapsed').textContent = p.elapsed != null ? `(${elapsedText(p.elapsed)} so far)` : ''
  return true
}

// Follow the install every 2 s until it ends; Hermes appearing is noticed by untilHermesInstalled.
let followStarted = 0
function followInstall() {
  followingInstall = true
  followStarted = Date.now()
  const tick = async () => {
    const p = await invoke('install_progress').catch(() => null)
    if (p && !renderInstall(p)) stopInstallPoll()
  }
  stopInstallPoll()
  installPoll = setInterval(tick, 2000)
  tick()
}

async function installHermes() {
  const button = $('get-store')
  button.disabled = true
  $('install-stuck').hidden = true
  try {
    await call('install_hermes') // {started} or {running}: either way there is one install to follow
    $('install-panel').hidden = false
    $('get-store-row').hidden = true
    $('gethermes-wait').textContent = ''
    paintSteps(0, false)
    followInstall()
  } catch (e) {
    $('gethermes-wait').textContent = message(e)
  } finally {
    button.disabled = false
  }
}

// Hermes found after an install this window followed: every step done, a Windows notification (int3 may
// be behind other windows), and an explicit "✓ Hermes is installed" before moving on to sign in.
function hermesReady() {
  stopInstallPoll()
  paintSteps(STEPS.length - 1, true)
  $('install-numbers').textContent = ''
  $('install-stuck').hidden = true
  $('install-keepgoing').hidden = true
  $('watch-store').hidden = true
  $('gethermes-wait').textContent = ''
  $('hermes-ready').hidden = false
  invoke('notify_hermes_installed').catch(() => {})
  return new Promise(resolve => { $('hermes-continue').onclick = () => resolve() })
}

// The Get Hermes screen as on first open (it may have been left in its "✓ installed" state).
function resetGetHermes() {
  $('hermes-continue').textContent = 'Back to the Library' // only reached from the Library: already signed in
  $('hermes-ready').hidden = true
  $('install-keepgoing').hidden = false
  $('watch-store').hidden = false
  $('install-panel').hidden = true
  $('get-store-row').hidden = false
  $('gethermes-wait').textContent = ''
  followingInstall = false
  show('gethermes')
}

// Launcher self-update (src-tauri/src/update.rs). Checked on start and before each launch; one click installs.
let updateCheck = null
function checkUpdate() {
  updateCheck = invoke('check_update').then(r => {
    if (r.available) {
      $('update-text').textContent = `int3 ${r.version} is available (you have ${r.current}).`
      $('update-box').hidden = false
    }
    return r
  }).catch(() => ({ available: false }))
  return updateCheck
}

async function updateInt3(button) {
  const box = $('update-box')
  const line = $('update-text')
  box.hidden = false
  button.disabled = true
  line.textContent = 'Updating int3… It closes and opens again by itself when the update is installed.'
  const r = await invoke('install_update').catch(e => ({ installed: false, error: message(e) }))
  button.disabled = false
  if (r.installed) return // on Windows int3 has already closed for the installer
  line.textContent = r.latest ? 'You already have the latest int3.' : (r.error || 'int3 couldn\'t update. This version keeps working.')
}

// The server says "Update int3" when this launcher is too old for a check: offer the same one-click action.
function offerUpdate(el) {
  if (!/Update int3/.test(el.textContent) || el.querySelector('button')) return
  const b = text(document.createElement('button'), 'Update int3')
  b.type = 'button'
  b.className = 'primary small'
  b.onclick = () => updateInt3(b)
  el.append(' ', b)
}

function text(el, value) {
  el.textContent = value == null ? '' : String(value)
  return el
}

function row(dl, term, value) {
  dl.append(text(document.createElement('dt'), term), text(document.createElement('dd'), value))
}

let launchMode = 'hosted'

function renderMe(me) {
  launchMode = (me.tenant && me.tenant.launch_mode) || 'hosted'
  $('choose-model').hidden = launchMode !== 'local'
  $('nav-memory').hidden = launchMode !== 'local'
  text($('who-name'), me.user.name)
  text($('who-tenant'), me.tenant.name)
  text($('hero-tenant'), me.tenant.name)
  const list = $('brains')
  list.replaceChildren()
  for (const b of me.brains) {
    const li = document.createElement('li')
    li.className = 'brain'
    const tile = document.createElement('span')
    tile.className = 'tile'
    tile.textContent = (b.name || '?').slice(0, 1).toUpperCase()
    li.append(tile, text(document.createElement('span'), b.name))
    list.append(li)
  }
}

async function refreshHermesLine() {
  const line = $('hermes-line')
  try {
    const h = await call('hermes_status')
    $('get-hermes').hidden = h.found
    // The "not tested with this version" note is about an installed Hermes: none when there isn't one.
    $('hermes-note').hidden = !h.found
    if (!h.found) {
      // Not ready = not launchable: Launch stays disabled until hermes::assess says ready.
      line.textContent = !h.os_supported
        ? `Hermes Desktop needs Windows 11 (version 22H2 or later). This PC runs Windows build ${h.os_build}.`
        : h.installing ? `Hermes isn't ready: ${h.why}.` : 'Hermes isn\'t ready: it isn\'t installed.'
      $('launch').disabled = true
      return
    }
    $('launch').disabled = h.policy.state === 'blocked'
    // The exact version stays on screen so it can be screenshotted and recorded (store-test.sh --record).
    line.textContent = `Hermes version: ${h.version === 'dev' ? 'development build' : h.version}`
    const note = $('hermes-note')
    note.textContent = h.policy.state === 'supported' ? '' : h.policy.message
    note.hidden = h.policy.state === 'supported'
  } catch (e) {
    line.textContent = message(e)
  }
}

let reviewTimer = null
async function enterApp() {
  const me = await call('me')
  renderMe(me)
  show('app')
  tab('library')
  refreshHermesLine()
  refreshReviewBadge()
  if (!reviewTimer) {
    reviewTimer = setInterval(refreshReviewBadge, 60_000)
    window.addEventListener('focus', refreshReviewBadge)
  }
}

// Each launch step as it starts (main.rs `step`): "Setting up Hermes… (step n of m): what".
window.__TAURI__.event.listen('int3-launch-step', ev => {
  const s = ev.payload || {}
  const msg = $('launch-msg')
  if (!$('launch').disabled) return // not launching (a late event)
  msg.hidden = false
  msg.className = 'notice'
  msg.textContent = `Setting up Hermes… (step ${s.n} of ${s.m}): ${s.what}`
})

// Hermes must always be there. When Launch, a refocus of the int3 window or the check before Launch finds it
// removed or not answering, int3 switches to the Get Hermes screen with the reason, and back to the Library
// once Hermes is ready again.
let hermesGone = false
let launching = false
function missingReason(p) {
  return p.installing ? `Hermes isn't responding (${p.why}). int3 carries on by itself once it is ready, or install it again here.`
    : 'Hermes was removed from this PC. Install it again to carry on.'
}
async function hermesMissing(reason) {
  if (hermesGone) return
  hermesGone = true
  $('launch-msg').hidden = true
  resetGetHermes()
  $('gethermes-reason').textContent = reason
  $('gethermes-reason').hidden = false
  try {
    await untilHermesInstalled()
  } finally {
    $('gethermes-reason').hidden = true
    hermesGone = false
  }
  await enterApp() // the Library
}
// Ready or not, as hermes::assess sees it now; null if the check itself failed (then nothing changes).
async function recheckHermes() {
  const p = await invoke('hermes_present').catch(() => null)
  if (p && !p.found) { hermesMissing(missingReason(p)); return false }
  return true
}
window.addEventListener('focus', () => {
  if (!$('view-app').hidden && !hermesGone && !launching) recheckHermes()
})

async function launch(restart) {
  if (hermesGone) return
  launching = true
  try { await launchOnce(restart) } finally { launching = false }
}

async function launchOnce(restart) {
  if (!(await recheckHermes())) return
  const msg = $('launch-msg')
  msg.hidden = false
  msg.className = 'notice'
  msg.textContent = 'Setting up Hermes…'
  $('brain-msg').hidden = true // a new launch sets Hermes up again; the old check result no longer applies
  $('launch').disabled = true
  // Before each launch: is a newer int3 out? Shown, never blocking (at most 5 s).
  await Promise.race([checkUpdate(), new Promise(r => setTimeout(r, 5000))])
  try {
    const r = await call(launchMode === 'local' ? 'launch_local' : 'launch', { restart })
    if (r.needs_restart) {
      msg.hidden = true
      $('restart-dialog').showModal()
      return
    }
    const until = new Date(r.expires_at).toLocaleString([], {
      weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
    })
    if (r.mode === 'local') {
      msg.textContent = `Hermes is starting on this PC, connected to your company brain until ${until}. The assistant can save files only in ${r.workspace}. To pick or change the AI model, use "Choose AI model".`
      return
    }
    msg.textContent = `Hermes is starting, connected as ${r.label}. ${r.backend_online ? 'Your backend is online.' : 'Your backend did not answer yet.'} This connection is valid until ${until}; launch again from here after that.`
  } catch (e) {
    if (e && e.kind === 'hermes_missing') { msg.hidden = true; hermesMissing(message(e)); return }
    msg.className = 'notice error'
    msg.textContent = message(e)
    offerUpdate(msg)
  } finally {
    $('launch').disabled = false
    refreshHermesLine() // Hermes may have stopped being ready: that disables Launch and offers Set up Hermes
  }
}

async function loadAccount() {
  const meDl = $('acct-me')
  const health = $('acct-health')
  const devices = $('devices')
  meDl.replaceChildren(); health.replaceChildren(); devices.replaceChildren()
  try {
    const a = await call('account')
    row(meDl, 'Name', a.me.user.name)
    row(meDl, 'Email', a.me.user.email)
    row(meDl, 'Company', a.me.tenant.name)
    row(meDl, 'Role', a.me.user.is_admin ? 'Admin' : 'Member')
    row(health, 'int3 version', await invoke('app_version').catch(() => '?'))
    row(health, 'Server', a.server)
    row(health, 'Server status', 'Reachable')
    row(health, 'Backend Hermes', a.backend_release)
    $('acct-byok').hidden = !a.me.user.is_admin
    for (const d of a.devices) {
      const li = document.createElement('li')
      const label = text(document.createElement('span'), `${d.label} · ${d.platform}${d.current ? ' · this device' : ''}`)
      const state = text(document.createElement('span'), d.revoked ? 'signed out' : `last seen ${new Date(d.last_seen || d.created_at).toLocaleString()}`)
      state.className = 'muted small'
      li.append(label, state)
      if (!d.revoked && !d.current) {
        const b = text(document.createElement('button'), 'Sign out device')
        b.className = 'secondary small'
        b.onclick = async () => { await call('revoke_device', { deviceId: d.id }); loadAccount() }
        li.append(b)
      }
      devices.append(li)
    }
  } catch (e) {
    row(health, 'Server status', message(e))
  }
}

// Local mode M2: the user's memories as kept by int3. Content is shown as text only (textContent).
async function loadMemory() {
  const list = $('memories')
  const msg = $('memory-msg')
  list.replaceChildren()
  msg.hidden = true
  try {
    const r = await call('memory_list')
    $('memory-clear').hidden = r.total === 0
    if (r.total === 0) {
      msg.hidden = false
      msg.className = 'notice'
      msg.textContent = 'Nothing saved yet. Ask the assistant to "remember" something and it will show up here.'
      return
    }
    for (const m of r.memories) {
      const li = document.createElement('li')
      const body = text(document.createElement('span'), (m.kind === 'preference' ? 'Preference: ' : '') + m.content)
      const when = text(document.createElement('span'), new Date(m.created_at).toLocaleString())
      when.className = 'muted small'
      const b = text(document.createElement('button'), 'Delete')
      b.className = 'secondary small'
      b.onclick = async () => {
        b.disabled = true
        try { await call('memory_delete', { id: m.id, all: false }) } catch (e) { b.disabled = false; return memoryError(e) }
        loadMemory()
      }
      li.append(body, when, b)
      list.append(li)
    }
    if (r.total > r.memories.length) {
      msg.hidden = false
      msg.className = 'notice'
      msg.textContent = `Showing the newest ${r.memories.length} of ${r.total}.`
    }
  } catch (e) {
    memoryError(e)
  }
}

// M5 Review (docs/M5_M365_INGEST_DESIGN.md §5): a scope owner's pending proposals, one decision at a time.
// The badge polls every 60 s and on focus; Rust shows a Windows notification when more are waiting.
async function refreshReviewBadge() {
  if (launchMode !== 'local') return
  try {
    const r = await invoke('review_count')
    $('nav-review').hidden = !r.owner
    $('review-badge').hidden = !r.pending
    $('review-badge').textContent = r.pending ? String(r.pending) : ''
  } catch (e) { /* signed out or offline: the badge just stays as it was */ }
}

function reviewNotice(text, isError) {
  const msg = $('review-msg')
  msg.hidden = !text
  msg.className = isError ? 'notice error' : 'notice'
  msg.textContent = text || ''
}

async function decide(p, action, extra) {
  try {
    await invoke('review_decide', { id: p.proposal_id, action, ...extra })
    reviewNotice(action === 'reject' ? 'Rejected.' : 'Approved: it is now company knowledge.')
    await loadReview(true)
    refreshReviewBadge()
  } catch (e) {
    const m = message(e)
    if (/document-authority/.test(m) && action !== 'reject') {
      // The scope's current value comes from a formal document: replacing it is an explicit second step.
      reviewNotice('The current value comes from a formal document. Replace it with this one anyway?', true)
      const yes = text(document.createElement('button'), 'Replace it anyway')
      yes.className = 'danger small'
      yes.onclick = () => decide(p, action, { ...extra, supersedeAnyway: true })
      $('review-msg').append(' ', yes)
      return
    }
    reviewNotice(m, true)
  }
}

function reviewCard(p) {
  const li = document.createElement('li')
  li.className = 'review-card'
  li.append(text(document.createElement('p'), p.statement))
  const who = text(document.createElement('p'),
    `Proposed by ${p.proposer_name}${p.sources.length ? ' · ' + p.sources.map(s => s.label).join(', ') : ''}`
    + ` · ${new Date(p.created_at).toLocaleString()}`)
  who.className = 'muted small'
  li.append(who)
  for (const s of p.sources) {
    if (s.context) {
      const q = text(document.createElement('blockquote'), s.context)
      q.className = 'small'
      li.append(q)
    }
  }
  if (!p.sources.length && p.quote) li.append(text(document.createElement('blockquote'), p.quote))
  if (p.conflict) {
    const c = text(document.createElement('p'),
      `Would replace: ${p.conflict.existing_value} (${p.conflict.authority}: ${p.conflict.doc_title})`)
    c.className = 'hermes-note small'
    li.append(c)
  }
  const actions = document.createElement('div')
  actions.className = 'actions'
  const approve = text(document.createElement('button'), 'Approve')
  approve.className = 'primary small'
  approve.onclick = () => decide(p, 'approve', {})
  const edit = text(document.createElement('button'), 'Edit…')
  edit.className = 'secondary small'
  edit.onclick = () => {
    const form = document.createElement('div')
    form.className = 'review-edit'
    const v = document.createElement('input')
    v.value = p.value
    v.setAttribute('aria-label', 'Value')
    const save = text(document.createElement('button'), 'Save and approve')
    save.className = 'primary small'
    save.onclick = () => decide(p, 'edit', { value: v.value, condition: null })
    form.append(v, save)
    edit.replaceWith(form)
  }
  const reject = text(document.createElement('button'), 'Reject')
  reject.className = 'danger small'
  reject.onclick = () => decide(p, 'reject', {})
  actions.append(approve, edit, reject)
  li.append(actions)
  return li
}

async function loadReview(keepNotice) {
  const root = $('review-scopes')
  root.replaceChildren()
  if (!keepNotice) reviewNotice('')
  try {
    const r = await invoke('review_list')
    let n = 0
    for (const s of r.scopes) {
      const h = text(document.createElement('h2'), s.name)
      const list = document.createElement('ul')
      list.className = 'devices'
      for (const p of s.proposals) { list.append(reviewCard(p)); n++ }
      if (!s.proposals.length) list.append(text(document.createElement('li'), 'Nothing waiting.'))
      root.append(h, list)
    }
    if (!n && !keepNotice) reviewNotice('Nothing is waiting for your review.')
  } catch (e) {
    reviewNotice(message(e), true)
  }
}

function memoryError(e) {
  const msg = $('memory-msg')
  msg.hidden = false
  msg.className = 'notice error'
  msg.textContent = message(e)
}

// ── sign-in (M6): work email -> 6-digit code; an invite link one click away ──────────────────────────
// The email and the code live only in these fields; the challenge never reaches this page (Rust keeps it).

// Email first only when this PC knows an int3 server AND that server says email sign-in works (its public
// email_signin_available flag: mail configured, sender healthy). Otherwise the invite screen, which always
// works, so invite-only testers are never stranded on an email screen.
let emailSignin = false
let resendTimer = null

function signinError(text) {
  $('signin-error').textContent = text || ''
  $('signin-error').hidden = !text
}

function signinStep(step) {
  for (const s of ['email', 'code', 'invite']) $(`step-${s}`).hidden = s !== step
  $('have-invite').hidden = step === 'invite'
  $('use-email').hidden = step !== 'invite' || !emailSignin
  if (step !== 'code') stopResendTimer()
  const focus = { email: 'email', code: 'code', invite: 'invite' }[step]
  setTimeout(() => $(focus).focus(), 0)
}

function stopResendTimer() {
  if (resendTimer) clearInterval(resendTimer)
  resendTimer = null
}

// "Send a new code" stays greyed for resend_after seconds (the server sends at most one code a minute).
function startResendTimer(seconds) {
  stopResendTimer()
  let left = seconds
  const link = $('resend')
  const tick = () => {
    link.setAttribute('aria-disabled', left > 0 ? 'true' : 'false')
    $('resend-wait').textContent = left > 0 ? `(in ${left} s)` : ''
    if (left <= 0) stopResendTimer()
    left -= 1
  }
  tick()
  resendTimer = setInterval(tick, 1000)
}

function showSignin(message) {
  $('email').value = ''
  $('code').value = ''
  $('invite').value = ''
  signinStep(emailSignin ? 'email' : 'invite')
  signinError(message)
  show('signin')
}

async function sendCode() {
  signinError('')
  const email = $('email').value.trim()
  $('send-code').disabled = true
  try {
    const r = await invoke('email_start', { email })
    $('code').value = ''
    $('code-sent').textContent = `Enter the 6-digit code we sent to ${email}. It expires in ${Math.round(r.expires_in / 60)} minutes.`
    signinStep('code')
    startResendTimer(r.resend_after)
  } catch (e) {
    signinError(message(e))
  } finally {
    $('send-code').disabled = false
  }
}

async function verifyCode() {
  signinError('')
  const code = $('code').value
  $('code').value = '' // sent once; never left in the field
  $('verify-code').disabled = true
  try {
    await call('email_verify', { code })
    $('email').value = ''
    stopResendTimer()
    await enterApp()
  } catch (e) {
    signinError(message(e))
    $('code').focus()
  } finally {
    $('verify-code').disabled = false
  }
}

async function signOut() {
  await call('sign_out').catch(() => {})
  emailSignin = !!(await invoke('status').catch(() => ({}))).email_signin // the last server stays known
  $('invite').value = ''
  $('email').value = ''
  $('code').value = ''
  signinStep(emailSignin ? 'email' : 'invite')
  $('signin-error').hidden = true
  $('launch-msg').hidden = true // the previous user's launch notice must not carry over
  $('brain-msg').hidden = true
  $('nav-review').hidden = true // the next user's own count decides
  $('review-badge').hidden = true
  show('signin')
}

window.addEventListener('DOMContentLoaded', async () => {
  for (const b of document.querySelectorAll('.nav')) b.onclick = () => tab(b.dataset.tab)
  $('update-int3').onclick = () => updateInt3($('update-int3'))
  checkUpdate() // on start, without waiting
  const signIn = async () => {
    const err = $('signin-error')
    err.hidden = true
    const inviteLink = $('invite').value
    $('invite').value = '' // single-use credential: never left in the field
    try {
      await call('sign_in', { inviteLink })
      await enterApp()
    } catch (e) {
      err.textContent = message(e)
      err.hidden = false
    }
  }
  $('signin').onclick = signIn
  $('invite').onkeydown = ev => { if (ev.key === 'Enter') signIn() }
  $('send-code').onclick = sendCode
  $('email').onkeydown = ev => { if (ev.key === 'Enter') sendCode() }
  $('verify-code').onclick = verifyCode
  $('code').oninput = () => { // a pasted "123 456" or "123-456" becomes 123456
    const digits = $('code').value.replace(/[^0-9]/g, '').slice(0, 6)
    if (digits !== $('code').value) $('code').value = digits
  }
  $('code').onkeydown = ev => { if (ev.key === 'Enter') verifyCode() }
  $('resend').onclick = ev => {
    ev.preventDefault()
    if ($('resend').getAttribute('aria-disabled') !== 'true') sendCode()
  }
  $('other-email').onclick = ev => {
    ev.preventDefault()
    invoke('email_cancel').catch(() => {})
    signinError('')
    $('code').value = ''
    signinStep('email')
  }
  $('have-invite').onclick = ev => { ev.preventDefault(); signinError(''); signinStep('invite') }
  $('use-email').onclick = ev => { ev.preventDefault(); signinError(''); signinStep('email') }
  $('launch').onclick = () => launch(false)
  // Library → "Set up Hermes": back to the Get Hermes screen with its progress (or its Install button), and
  // into the Library again only once Hermes is ready.
  $('get-hermes').onclick = async () => {
    resetGetHermes()
    await untilHermesInstalled()
    await enterApp()
  }
  $('get-store').onclick = () => installHermes()
  $('watch-store').onclick = () => call('open_store_downloads').catch(e => { $('gethermes-wait').textContent = message(e) })
  $('stuck-store').onclick = () => call('open_store_downloads').catch(e => { $('gethermes-wait').textContent = message(e) })
  $('stuck-retry').onclick = async () => {
    $('stuck-retry').disabled = true
    $('install-stuck').hidden = true
    try { await call('install_retry'); followInstall() } catch (e) { $('gethermes-wait').textContent = message(e) }
    $('stuck-retry').disabled = false
  }
  $('open-store').onclick = ev => {
    ev.preventDefault()
    $('gethermes-wait').textContent = 'The Microsoft Store is open: click Get or Install there. int3 carries on by itself once Hermes is installed.'
    call('open_hermes_store').catch(e => { $('gethermes-wait').textContent = message(e) })
  }
  $('store-blocked').onclick = ev => {
    ev.preventDefault()
    $('store-blocked-note').hidden = false
    call('open_hermes_download').catch(() => {})
  }
  $('choose-model').onclick = () => call('open_providers').catch(e => { $('launch-msg').hidden = false; $('launch-msg').className = 'notice error'; $('launch-msg').textContent = message(e) })
  $('restart-ok').onclick = () => { $('restart-dialog').close(); launch(true) }
  $('restart-cancel').onclick = () => $('restart-dialog').close()
  $('memory-refresh').onclick = loadMemory
  $('review-refresh').onclick = () => loadReview()
  $('memory-clear').onclick = () => $('clear-dialog').showModal()
  $('clear-cancel').onclick = () => $('clear-dialog').close()
  $('clear-ok').onclick = async () => {
    $('clear-dialog').close()
    try { await call('memory_delete', { id: null, all: true }) } catch (e) { return memoryError(e) }
    loadMemory()
  }
  $('sign-out').onclick = signOut
  $('switch-user').onclick = signOut
  $('byok').onclick = async () => {
    try {
      const r = await call('byok_link')
      $('byok-msg').textContent = `Opened in your browser. The link works once, for ${r.expires_in_hours} hours.`
    } catch (e) {
      $('byok-msg').textContent = message(e)
    }
  }

  await untilHermesInstalled()  // the prerequisite: nothing else is useful without Hermes Desktop
  const s = await invoke('status')
  emailSignin = !!s.email_signin
  if (!s.signed_in) return showSignin(s.server_known ? '' : "This PC doesn't know your int3 server yet. Use the invite link you were sent.")
  try {
    await enterApp()
  } catch (e) {
    if (!(e && e.kind === 'signed_out')) showSignin(message(e))
  }
})
