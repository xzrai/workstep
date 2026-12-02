import './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import { installDomEnvironment } from './helpers/domEnv'
import { mountDirectTestPage } from '../src/webrtc/bootstrap/directTestPage'
import { zhCN } from '../src/i18n/locales/zh-CN'
import type { connectWebRtcDirect, WebRtcConnectionHandle } from '../src/webrtc/peerClient'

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
  assert.match(root.querySelector('[data-method=ipv6] summary')!.textContent!, /成功 · 42 ms/)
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
      ['lan', 'ipv6', 'relay', 'upnp', 'udp', 'webrtc-multi', 'tcp'])
    assert.equal(root.querySelectorAll('button[data-copy]').length, 7)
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
