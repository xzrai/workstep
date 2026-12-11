import './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import { installDomEnvironment } from './helpers/domEnv'
import { mountDirectTestPage } from '../src/webrtc/bootstrap/directTestPage'
import { zhCN } from '../src/i18n/locales/zh-CN'
import { enUS } from '../src/i18n/locales/en-US'
import type { connectWebRtcDirect, WebRtcConnectionHandle } from '../src/webrtc/peerClient'
import type { runTcpProbe } from '../src/webrtc/tcpProbeClient'

test('test page requires key, sends selected family, verifies ping then closes the session', async () => {
  const { document, window } = installDomEnvironment()
  const root = document.createElement('div'); document.body.append(root)
  let mode = '', closed = 0, pinged = 0, copied = ''
  Object.defineProperty(window.navigator, 'clipboard', { configurable: true, value: { async writeText(value: string) { copied = value } } })
  const connect = (async options => {
    mode = options.addressFamily || ''
    return { addressFamily: 'ipv6', candidateInfo: { localType: 'host', remoteType: 'srflx' }, close() { closed++ }, transport: { async ping() { pinged++; return 42 } } } as unknown as WebRtcConnectionHandle
  }) as typeof connectWebRtcDirect
  mountDirectTestPage(root, 'device', zhCN.webrtcP2p, connect)
  const button = root.querySelector<HTMLButtonElement>('[type=submit]')!
  assert.equal(button.disabled, true)
  const key = root.querySelector<HTMLInputElement>('input')!
  key.value = 'a'.repeat(32); key.dispatchEvent(new Event('input'))
  root.querySelector<HTMLButtonElement>('[data-method=ipv6] button[data-run]')!.click()
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.equal(mode, 'ipv6'); assert.equal(pinged, 1); assert.equal(closed, 1)
  assert.match(root.querySelector('[data-method=ipv6] summary')!.textContent!, /成功 · 42 ms \/ \d+\.\ds/)
  root.querySelector<HTMLButtonElement>('[data-method=ipv6] button[data-copy]')!.click()
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.equal(JSON.parse(copied).method, 'ipv6')
  assert.equal(JSON.parse(copied).rttMs, 42)
  assert.equal(copied.includes(key.value), false)
  await window.happyDOM.close()
})

test('stop aborts pending test and never reports success', async () => {
  const { document, window } = installDomEnvironment()
  const root = document.createElement('div'); document.body.append(root)
  let aborted = 0
  const connect = (options => new Promise((_resolve, reject) => {
    options.signal!.addEventListener('abort', () => { aborted++; reject(new Error('cancelled')) })
  })) as typeof connectWebRtcDirect
  mountDirectTestPage(root, 'device', zhCN.webrtcP2p, connect)
  const key = root.querySelector<HTMLInputElement>('input')!
  key.value = 'a'.repeat(32); key.dispatchEvent(new Event('input'))
  root.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }))
  root.querySelector<HTMLButtonElement>('.cancel')!.click()
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.equal(aborted, 7)
  assert.equal(root.querySelectorAll("[data-result=stopped]").length, 4)
  assert.equal(root.querySelector('[role=status]')!.textContent, '已停止')
  assert.equal(root.querySelector<HTMLButtonElement>('[type=submit]')!.disabled, false)
  await window.happyDOM.close()
})

test('lists independently copyable connection methods', async () => {
  const { document, window } = installDomEnvironment()
  try {
    const root = document.createElement('div')
    mountDirectTestPage(root, 'device', zhCN.webrtcP2p)
    assert.deepEqual(Array.from(root.querySelectorAll('details[data-method]'), el => el.getAttribute('data-method')),
      ['lan', 'ipv6', 'relay', 'upnp', 'udp', 'webrtc-multi', 'udp-multi', 'tcp'])
    assert.equal(root.querySelectorAll('button[data-copy]').length, 8)
    const udpMultiRow = root.querySelector('[data-method=udp-multi]')!
    assert.equal(udpMultiRow.getAttribute('data-result'), 'skipped')
    assert.equal(udpMultiRow.querySelector<HTMLButtonElement>('[data-run]')!.hidden, true)
    assert.match(udpMultiRow.querySelector('p')!.textContent!, /WorkStep App/)
    assert.doesNotMatch(udpMultiRow.querySelector('p')!.textContent!, /Android|安卓/)
  } finally { await window.happyDOM.close() }
})

test('browser multi-port row runs without a native bridge and copies race evidence', async () => {
  const { document, window } = installDomEnvironment()
  try {
    const root = document.createElement('div')
    let copied = '', closed = 0
    Object.defineProperty(window.navigator, 'clipboard', { configurable: true, value: { async writeText(value: string) { copied = value } } })
    const connect = (async options => {
      assert.equal(options.multiPortProbe, true)
      return { addressFamily: 'ipv4', candidateInfo: { localType: 'srflx', remoteType: 'prflx', testedPath: 'ipv4-punch' },
        close() { closed++ }, transport: { async ping() { return 21 } } } as unknown as WebRtcConnectionHandle
    }) as typeof connectWebRtcDirect
    mountDirectTestPage(root, 'device', zhCN.webrtcP2p, connect)
    const key = root.querySelector<HTMLInputElement>('input')!
    key.value = 'a'.repeat(32); key.dispatchEvent(new Event('input'))
    const row = root.querySelector('[data-method=webrtc-multi]')!
    row.querySelector<HTMLButtonElement>('[data-run]')!.click()
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.equal(row.getAttribute('data-result'), 'success')
    assert.equal(closed, 4)
    row.querySelector<HTMLButtonElement>('[data-copy]')!.click()
    await new Promise(resolve => setTimeout(resolve, 0))
    const report = JSON.parse(copied)
    assert.equal(report.multiPort.started, 4)
    assert.equal(report.rttMs, 21)
    assert.equal(copied.includes(key.value), false)
  } finally { await window.happyDOM.close() }
})

test('native UDP multi-port row works for any app bridge (Android/iOS) and copies diagnostics', async () => {
  const { document, window } = installDomEnvironment()
  try {
    window.WorkStepTcpProbe = { postMessage() {}, onmessage: null }
    const root = document.createElement('div')
    let copied = '', calledUdpMode: boolean | undefined
    Object.defineProperty(window.navigator, 'clipboard', { configurable: true, value: { async writeText(value: string) { copied = value } } })
    const probe = (async options => {
      calledUdpMode = options.udpMode
      options.onStage('udpMapping')
      options.onDiagnostics?.({
        stage: 'udpPunch',
        mode: 'udp',
        localEndpoint: '198.51.100.22:54642',
        remoteEndpoint: '198.51.100.20:63999',
        opened: 256,
        sent: 1230,
        received: 5,
        validReceived: 5,
        desktopSent: 3503,
        desktopReceived: 5,
        desktopValidReceived: 5,
        peer: '198.51.100.20:63999',
        desktopPeer: '198.51.100.22:37368',
        authenticated: true,
        desktopAuthenticated: true,
      })
      return 16.4
    }) as typeof runTcpProbe
    mountDirectTestPage(root, 'device', zhCN.webrtcP2p, undefined, probe)
    const key = root.querySelector<HTMLInputElement>('input')!
    key.value = 'b'.repeat(32); key.dispatchEvent(new Event('input'))
    const row = root.querySelector('[data-method=udp-multi]')!
    assert.equal(row.getAttribute('data-result'), 'waiting')
    assert.equal(row.querySelector<HTMLButtonElement>('[data-run]')!.hidden, false)
    row.querySelector<HTMLButtonElement>('[data-run]')!.click()
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.equal(calledUdpMode, true)
    assert.equal(row.getAttribute('data-result'), 'success')
    assert.match(row.querySelector('summary')!.textContent!, /成功 · 16 ms \/ \d+\.\ds/)
    const detailsText = row.querySelector('dl')!.textContent!
    assert.match(detailsText, /112\.96\.45\.28:54642/)
    assert.match(detailsText, /183\.34\.161\.16:63999/)
    assert.match(detailsText, /256/)
    assert.match(detailsText, /1230 \/ 5/)
    assert.match(detailsText, /直连延迟16 ms/)
    assert.match(detailsText, /总耗时/)
    row.querySelector<HTMLButtonElement>('[data-copy]')!.click()
    await new Promise(resolve => setTimeout(resolve, 0))
    const report = JSON.parse(copied)
    assert.equal(report.method, 'udp-multi')
    assert.equal(report.rttMs, 16)
    assert.equal(report.udpMulti.opened, 256)
    assert.equal(copied.includes(key.value), false)
  } finally { await window.happyDOM.close() }
})

test('run-all serializes native udp-multi and tcp probes so they never collide on WorkStepTcpProbe', async () => {
  const { document, window } = installDomEnvironment()
  try {
    window.WorkStepTcpProbe = { postMessage() {}, onmessage: null }
    const root = document.createElement('div')
    let activeNative = 0, maxConcurrentNative = 0
    const order: string[] = []
    const connect = (async options => ({
      addressFamily: options.addressFamily || 'ipv4',
      candidateInfo: { localType: 'host', remoteType: 'host', testedPath: options.testPath || 'ipv6' },
      close() {},
      transport: { async ping() { return 12 } },
    } as unknown as WebRtcConnectionHandle)) as typeof connectWebRtcDirect
    const probe = (async options => {
      activeNative++
      maxConcurrentNative = Math.max(maxConcurrentNative, activeNative)
      order.push(options.udpMode ? 'udp-multi:start' : 'tcp:start')
      await new Promise(resolve => setTimeout(resolve, 15))
      order.push(options.udpMode ? 'udp-multi:end' : 'tcp:end')
      activeNative--
      return options.udpMode ? 18 : 25
    }) as typeof runTcpProbe
    mountDirectTestPage(root, 'device', zhCN.webrtcP2p, connect, probe)
    const key = root.querySelector<HTMLInputElement>('input')!
    key.value = 'c'.repeat(32); key.dispatchEvent(new Event('input'))
    root.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }))
    await new Promise(resolve => setTimeout(resolve, 80))
    assert.equal(maxConcurrentNative, 1)
    assert.deepEqual(order, ['udp-multi:start', 'udp-multi:end', 'tcp:start', 'tcp:end'])
    assert.equal(root.querySelector('[data-method=udp-multi]')!.getAttribute('data-result'), 'success')
    assert.equal(root.querySelector('[data-method=tcp]')!.getAttribute('data-result'), 'success')
  } finally { await window.happyDOM.close() }
})

test('back link invokes SPA callback without page reload and aborts running tests', async () => {
  const { document, window } = installDomEnvironment()
  try {
    const root = document.createElement('div')
    let backCalls = 0, aborted = 0
    const connect = (options => new Promise((_resolve, reject) => {
      options.signal!.addEventListener('abort', () => { aborted++; reject(new Error('cancelled')) })
    })) as typeof connectWebRtcDirect
    mountDirectTestPage(root, 'device', zhCN.webrtcP2p, connect, undefined, () => { backCalls++ })
    const key = root.querySelector<HTMLInputElement>('input')!
    key.value = 'd'.repeat(32); key.dispatchEvent(new Event('input'))
    root.querySelector<HTMLButtonElement>('[data-method=ipv6] button[data-run]')!.click()
    const back = root.querySelector<HTMLAnchorElement>('a.btn')!
    const click = new window.MouseEvent('click', { bubbles: true, cancelable: true, button: 0 })
    const notCancelled = back.dispatchEvent(click)
    assert.equal(notCancelled, false)
    assert.equal(backCalls, 1)
    assert.equal(aborted, 1)
  } finally { await window.happyDOM.close() }
})

test('toggles direct-test-active scroll class on mount and cleanup so expanded rows remain scrollable', async () => {
  const { document, window } = installDomEnvironment()
  try {
    const root = document.createElement('div')
    document.body.append(root)
    const cleanup = mountDirectTestPage(root, 'device', zhCN.webrtcP2p)
    assert.equal(document.documentElement.classList.contains('direct-test-active'), true)
    cleanup()
    assert.equal(document.documentElement.classList.contains('direct-test-active'), false)
  } finally { await window.happyDOM.close() }
})

test('renders fully localized English direct test page without hardcoded Chinese', async () => {
  const { document, window } = installDomEnvironment()
  try {
    window.WorkStepTcpProbe = { postMessage() {}, onmessage: null }
    const root = document.createElement('div'); document.body.append(root)
    const probe = (async options => {
      options.onStage('udpMapping')
      options.onDiagnostics?.({
        stage: 'udpPunch',
        mode: 'udp',
        localEndpoint: '198.51.100.22:54642',
        remoteEndpoint: '198.51.100.20:63999',
        opened: 256,
        sent: 120,
        received: 4,
        validReceived: 4,
        desktopSent: 300,
        desktopReceived: 4,
        desktopValidReceived: 4,
        peer: '198.51.100.20:63999',
        desktopPeer: '198.51.100.22:37368',
        authenticated: true,
        desktopAuthenticated: true,
      })
      return 18
    }) as typeof runTcpProbe
    mountDirectTestPage(root, 'device', enUS.webrtcP2p, undefined, probe)
    const key = root.querySelector<HTMLInputElement>('input')!
    key.value = 'e'.repeat(32); key.dispatchEvent(new Event('input'))
    root.querySelector<HTMLButtonElement>('[data-method=udp-multi] button[data-run]')!.click()
    await new Promise(resolve => setTimeout(resolve, 0))
    const text = root.textContent || ''
    assert.match(text, /Direct connection test/)
    assert.match(text, /Test all/)
    assert.match(text, /18 ms/)
    assert.doesNotMatch(text, /\p{Script=Han}/u, `Unexpected Chinese characters in English UI: ${text}`)
  } finally { await window.happyDOM.close() }
})
