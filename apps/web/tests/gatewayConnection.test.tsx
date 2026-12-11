import assert from 'node:assert/strict'
import test, { beforeEach } from 'node:test'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { installDomEnvironment } from './helpers/domEnv'
import { I18nProvider , useLocaleStore } from '../src/i18n/index.tsx'
import GatewayConnectionStatus from '../src/components/GatewayConnectionStatus.tsx'
import GatewayPlatformSettings from '../src/pages/GatewayPlatformSettings.tsx'
import { useGatewayConnectionStore } from '../src/stores/gatewayConnectionStore.ts'
import { useGatewaySessionStore } from '../src/stores/gatewaySessionStore'
import { useWebSocketConnectionStore } from '../src/stores/webSocketConnectionStore'
import { useUserSettingsStore } from '../src/stores/userSettingsStore'

beforeEach(() => useLocaleStore.getState().setLocale('zh-CN'))

test('disconnecting an offline gateway reloads the name editability', async () => {
  const { window } = installDomEnvironment()
  const originalFetch = globalThis.fetch
  const originalLoad = useUserSettingsStore.getState().load
  let loads = 0
  useUserSettingsStore.setState({ load: async () => { loads++ } })
  useGatewayConnectionStore.setState({ status: { enabled:true, authenticated:false } as never })
  globalThis.fetch = async () => Response.json({ enabled:false, authenticated:false })
  try {
    await useGatewayConnectionStore.getState().refresh()
    assert.equal(loads, 1)
  } finally {
    globalThis.fetch = originalFetch
    useUserSettingsStore.setState({ load: originalLoad })
    useGatewayConnectionStore.setState({ status:null })
    await window.happyDOM.close()
  }
})

test('remote sidebar shows WebSocket latency without adding requests and hides stale samples', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.test/workspace/device-1/chat')
  const oldFetch = globalThis.fetch
  const oldSession = useGatewaySessionStore.getState()
  let calls = 0
  globalThis.fetch = async () => { calls++; throw Error('Unexpected probe') }
  useGatewaySessionStore.setState({ session: { device_id: 'device-1' } as never, error: '', errorStatus: null })
  useWebSocketConnectionStore.setState({ connected: true, latencyMs: 128 })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><GatewayConnectionStatus onOpenSettings={() => {}} /></I18nProvider>))
    assert.equal(container.querySelector('[role=status]')!.textContent, '网关 · 128 ms')
    assert.match(container.querySelector('button')!.title, /128 ms/)
    for (const [latencyMs, warning, slow] of [[499, false, false], [500, true, false], [1000, true, false], [1001, false, true], [128, false, false]] as const) {
      await act(async () => useWebSocketConnectionStore.setState({ latencyMs }))
      const number = container.querySelector('.gateway-connection-latency')!
      assert.equal(number.textContent, ` · ${latencyMs} ms`)
      assert.equal(number.classList.contains('gateway-connection-latency--warning'), warning)
      assert.equal(number.classList.contains('gateway-connection-latency--slow'), slow)
      assert.equal(container.querySelector('button')!.className, 'gateway-connection-status gateway-connection-status--online')
    }
    await act(async () => useWebSocketConnectionStore.setState({ latencyMs: null }))
    assert.equal(container.querySelector('[role=status]')!.textContent, '网关已连接')
    assert.ok(container.querySelector('.gateway-connection-latency') === null)
    await act(async () => useWebSocketConnectionStore.setState({ connected: false, latencyMs: null }))
    assert.match(container.querySelector('[role=status]')!.textContent!, /连接中/)
    assert.doesNotMatch(container.textContent!, /128 ms/)
    await act(async () => useWebSocketConnectionStore.setState({ connected: true, latencyMs: 45 }))
    assert.match(container.querySelector('[role=status]')!.textContent!, /45 ms/)
    assert.equal(calls, 0)
  } finally {
    await act(async () => root.unmount())
    useGatewaySessionStore.setState(oldSession)
    useWebSocketConnectionStore.setState({ connected: false, latencyMs: null })
    globalThis.fetch = oldFetch
    await window.happyDOM.close()
  }
})

test('header shares gateway status requests and reflects live connection changes', async () => {
  const { window } = installDomEnvironment()
  const original = globalThis.fetch
  let calls = 0; let online = false; let opened = 0
  globalThis.fetch = async () => { calls++; return Response.json({ url:'http://localhost:8700', enabled:true, authenticated:true, online, pending_device:false, package_locked:false }) }
  const container = document.body.appendChild(document.createElement('div')); const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><GatewayConnectionStatus onOpenSettings={() => opened++} /><GatewayPlatformSettings /></I18nProvider>))
    assert.equal(calls, 1)
    assert.match(container.querySelector('.gateway-connection-status')!.textContent!, /连接中/)
    await act(async () => container.querySelector<HTMLButtonElement>('.gateway-connection-status')!.click())
    assert.equal(opened, 1)
    online = true
    await act(async () => useGatewayConnectionStore.getState().refresh())
    assert.equal(container.querySelector('.gateway-connection-status')!.textContent, '网关已连接')
    assert.match(container.querySelector('.gateway-platform-settings [role=status]')!.textContent!, /已连接/)
  } finally { await act(async () => root.unmount()); globalThis.fetch = original; container.remove(); await window.happyDOM.close() }
})


test('gateway workspace never requests device gateway settings', async () => {
 const { window } = installDomEnvironment()
 window.history.replaceState({}, '', '/workspace/device-1/chat')
 const original = globalThis.fetch
 let calls = 0
 globalThis.fetch = async () => { calls++; return Response.json({}, { status: 403 }) }
 const container = document.body.appendChild(document.createElement('div'))
 const root = createRoot(container)
 try {
  await act(async () => root.render(<I18nProvider><GatewayPlatformSettings /></I18nProvider>))
  assert.equal(calls, 0)
  assert.equal(container.querySelector<HTMLInputElement>('#gateway-platform-url')?.disabled, true)
  await act(async () => useGatewayConnectionStore.getState().refresh())
  assert.equal(calls, 0)
 } finally {
  await act(async () => root.unmount()); globalThis.fetch = original
  container.remove(); await window.happyDOM.close()
 }
})


test('stable gateway status has no polling interval and refreshes only on a change event', async () => {
  const { window } = installDomEnvironment()
  const original = globalThis.fetch
  let calls = 0
  let intervals = 0
  const interval = globalThis.setInterval
  globalThis.setInterval = ((...args: Parameters<typeof setInterval>) => { intervals++; return interval(...args) }) as typeof setInterval
  globalThis.fetch = async () => { calls++; return Response.json({ enabled: true, online: true, authenticated: true, url: 'http://localhost:8700' }) }
  useGatewayConnectionStore.setState({ status: null, error: false })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  try {
    await act(async () => root.render(<I18nProvider><GatewayConnectionStatus onOpenSettings={() => {}} /></I18nProvider>))
    assert.equal(calls, 1)
    assert.equal(intervals, 0)
    await act(async () => {
      for (let i = 0; i < 3; i++) window.dispatchEvent(new window.Event('focus'))
    })
    assert.equal(calls, 1, 'returning from developer tools must not reload settings')
    await act(async () => document.dispatchEvent(new window.Event('visibilitychange')))
    assert.equal(calls, 2)
    await act(async () => window.dispatchEvent(new window.Event('workstep:reconnected')))
    assert.equal(calls, 3)
    await act(async () => window.dispatchEvent(new window.Event('workstep:gateway-connection-changed')))
    assert.equal(calls, 4)
  } finally {
    await act(async () => root.unmount()); globalThis.setInterval = interval; globalThis.fetch = original; await window.happyDOM.close()
  }
})
