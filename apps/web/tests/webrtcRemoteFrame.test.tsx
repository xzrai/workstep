import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import test from 'node:test'

import WebRtcRemoteFrame, {
  WEBRTC_HEARTBEAT_INTERVAL_MS,
  WEBRTC_NET_CHANGE_PROBE_TIMEOUT_MS,
} from '../src/webrtc/WebRtcRemoteFrame'
import GatewayConnectionStatus from '../src/components/GatewayConnectionStatus'
import { useWebRtcConnectionStore } from '../src/webrtc/webrtcConnectionStore'
import { ICE_DISCONNECT_GRACE_MS } from '../src/webrtc/peerClient'
import { I18nProvider, useLocaleStore } from '../src/i18n'

test('WebRtcRemoteFrame requires the device key even when gateway claims session_authorized', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-bound-1/tasks')

  const originalFetch = globalThis.fetch
  const pairBodies: Array<Record<string, unknown>> = []

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    if (url.startsWith('/api/webrtc/config?')) {
      return new Response(
        JSON.stringify({
          online: true,
          device_id: 'dev-bound-1',
          device_name: 'Office Mac',
          stun_urls: ['stun:gateway.example.com:3478'],
          direct_only: true,
          session_authorized: true,
          pair_key_salt: 'test-salt',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (url === '/api/webrtc/pair') {
      pairBodies.push(JSON.parse(String(init?.body || '{}')) as Record<string, unknown>)
      return new Response(JSON.stringify({ detail: 'Invalid pairing key' }), {
        status: 403,
        headers: { 'Content-Type': 'application/json' },
      })
    }
    return new Response('{}', { status: 404 })
  }) as typeof fetch

  const root = createRoot(document.body.appendChild(document.createElement('div')))
  try {
    await act(async () => {
      root.render(
        <I18nProvider>
          <WebRtcRemoteFrame>
            <div>remote-content</div>
          </WebRtcRemoteFrame>
        </I18nProvider>,
      )
    })
    for (let i = 0; i < 6; i++) {
      await act(async () => {
        await Promise.resolve()
      })
    }

    assert.equal(pairBodies.length, 0)
    // After 403 fallback, manual pair key form stays usable and reveals the error.
    assert.equal(document.getElementById('webrtc-remote-pair-key') !== null, true)
    assert.equal(Boolean(document.querySelector('.webrtc-pair-error')), false)
    assert.equal((document.querySelector('.webrtc-pair-form button[type=submit]') as HTMLButtonElement).disabled, true)
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('WebRtcRemoteFrame preserves the workbench and restarts total timing for each reconnect attempt', async (context) => {
  assert.equal(ICE_DISCONNECT_GRACE_MS, 8000)

  const { window } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 390, height: 844 })
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-reconn-1/tasks')
  sessionStorage.setItem('workstep-webrtc-pair-key:dev-reconn-1', 'local-secret-1234567890-abcdef')
  useLocaleStore.getState().setLocale('zh-CN')

  const originalFetch = globalThis.fetch
  const originalRtc = globalThis.RTCPeerConnection
  const originalWs = globalThis.WebSocket

  const activePeers: Array<{ pc: FakePeerConnection; channel: FakeChannel }> = []
  let pairCount = 0
  const pendingPair = Promise.withResolvers<void>()
  const pendingAnswer = Promise.withResolvers<void>()
  const pendingRetry = Promise.withResolvers<void>()
  let now = 1000
  context.mock.method(performance, 'now', () => now)
  const elapsed = () => document.querySelector('.webrtc-reconnect-total .webrtc-reconnect-elapsed')?.textContent
  const stageElapsed = () => document.querySelector('.webrtc-reconnect-stage .webrtc-reconnect-stage-elapsed')?.textContent
  const tickElapsed = () => act(async () => { await new Promise(resolve => setTimeout(resolve, 300)) })

  class FakeChannel {
    readyState: RTCDataChannelState = 'connecting'
    bufferedAmount = 0
    binaryType: BinaryType = 'arraybuffer'
    dropPings = false
    onopen: ((ev: Event) => unknown) | null = null
    onclose: ((ev: Event) => unknown) | null = null
    onerror: ((ev: RTCErrorEvent) => unknown) | null = null
    onmessage: ((ev: MessageEvent) => unknown) | null = null

    send(data: string | ArrayBuffer | ArrayBufferView): void {
      if (typeof data !== 'string') return
      const frame = JSON.parse(data) as Record<string, unknown>
      if (frame.type === 'p2p.auth') {
        queueMicrotask(() => {
          this.onmessage?.({ data: JSON.stringify({ type: 'p2p.ready' }) } as MessageEvent)
        })
        return
      }
      if (frame.type === 'p2p.ping' && !this.dropPings) {
        queueMicrotask(() => {
          if (this.readyState === 'open') {
            this.onmessage?.({ data: JSON.stringify({ type: 'p2p.pong', nonce: frame.nonce }) } as MessageEvent)
          }
        })
      }
    }

    close(): void {
      if (this.readyState === 'closed') return
      this.readyState = 'closed'
      this.onclose?.(new Event('close'))
    }
  }

  class FakePeerConnection {
    iceGatheringState: RTCIceGatheringState = 'gathering'
    iceConnectionState: RTCIceConnectionState = 'new'
    localDescription: RTCSessionDescription | null = null
    onicecandidate: ((ev: RTCPeerConnectionIceEvent) => unknown) | null = null
    oniceconnectionstatechange: (() => unknown) | null = null
    private channel: FakeChannel | null = null

    addEventListener(): void {}
    removeEventListener(): void {}

    createDataChannel(): RTCDataChannel {
      const ch = new FakeChannel()
      this.channel = ch
      activePeers.push({ pc: this, channel: ch })
      return ch as unknown as RTCDataChannel
    }

    async createOffer(): Promise<RTCSessionDescriptionInit> {
      return { type: 'offer', sdp: 'v=0\r\na=candidate:1 1 udp 1 192.168.1.5 50000 typ host\r\n' }
    }

    async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
      this.localDescription = desc as RTCSessionDescription
    }

    async setRemoteDescription(): Promise<void> {
      if (pairCount === 2) await pendingAnswer.promise
      this.iceConnectionState = 'connected'
      queueMicrotask(() => {
        if (this.channel && this.channel.readyState !== 'closed') {
          this.channel.readyState = 'open'
          this.channel.onopen?.(new Event('open'))
        }
      })
    }

    async addIceCandidate(): Promise<void> {}

    async getStats(): Promise<RTCStatsReport> {
      return new Map<string, Record<string, unknown>>([
        ['tp', { type: 'transport', selectedCandidatePairId: 'pair-1' }],
        ['pair-1', { type: 'candidate-pair', state: 'succeeded', nominated: true, localCandidateId: 'l1', remoteCandidateId: 'r1', currentRoundTripTime: 0.01 }],
        ['l1', { type: 'local-candidate', candidateType: 'host' }],
        ['r1', { type: 'remote-candidate', candidateType: 'srflx' }],
      ]) as unknown as RTCStatsReport
    }

    close(): void {
      this.iceConnectionState = 'closed'
    }
  }

  class FakeWebSocket {
    static OPEN = 1
    readyState = 1
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    onerror: (() => unknown) | null = null
    onclose: (() => unknown) | null = null

    constructor() {
      queueMicrotask(() => {
        this.onmessage?.({ data: JSON.stringify({ type: 'client_ready' }) } as MessageEvent)
      })
    }

    send(raw: string): void {
      const msg = JSON.parse(raw) as Record<string, unknown>
      if (msg.type === 'offer') {
        queueMicrotask(() => {
          this.onmessage?.({
            data: JSON.stringify({ type: 'answer', sdp: 'v=0\r\na=candidate:1 1 udp 1 198.51.100.2 40000 typ srflx\r\n' }),
          } as MessageEvent)
        })
      }
    }

    close(): void {
      this.readyState = 3
    }
  }

  globalThis.RTCPeerConnection = FakePeerConnection as unknown as typeof RTCPeerConnection
  globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    if (url.startsWith('/api/webrtc/config?')) {
      return new Response(JSON.stringify({
        online: true,
        device_id: 'dev-reconn-1',
        device_name: 'Office Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
        direct_only: true,
        session_authorized: true,
          pair_key_salt: 'test-salt',
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    if (url === '/api/webrtc/pair') {
      pairCount += 1
      if (pairCount === 2) await pendingPair.promise
      if (pairCount === 3) {
        now += 2000
        return new Response(JSON.stringify({ detail: 'relay not allowed' }), { status: 500 })
      }
      if (pairCount === 4) await pendingRetry.promise
      if (pairCount >= 5) {
        return new Response(JSON.stringify({ detail: 'Invalid pairing key' }), { status: 403 })
      }
      return new Response(JSON.stringify({
        session_id: `sess-${pairCount}`,
        session_token: `tok-${pairCount}`,
        p2p_ticket: `ticket-${pairCount}`,
        device_name: 'Office Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response('{}', { status: 404 })
  }) as typeof fetch

  const root = createRoot(document.body.appendChild(document.createElement('div')))
  try {
    await act(async () => {
      root.render(
        <I18nProvider>
          <WebRtcRemoteFrame>
            <textarea data-testid="workbench-child" defaultValue="remote draft" />
          </WebRtcRemoteFrame>
        </I18nProvider>,
      )
    })
    for (let i = 0; i < 12; i++) {
      await act(async () => {
        await new Promise((r) => setTimeout(r, 10))
      })
    }

    assert.equal(pairCount, 1)
    assert.equal(Boolean(document.querySelector('[data-webrtc-connected="true"]')), true)
    const childEl = document.querySelector<HTMLTextAreaElement>('[data-testid="workbench-child"]')
    assert.equal(childEl !== null, true)
    await act(async () => { window.dispatchEvent(new Event('resize')) })

    // Brief ICE 'disconnected' flicker that recovers immediately does NOT drop connection.
    await act(async () => {
      activePeers[0].pc.iceConnectionState = 'disconnected'
      activePeers[0].pc.oniceconnectionstatechange?.()
      await new Promise((r) => setTimeout(r, 30))
      activePeers[0].pc.iceConnectionState = 'connected'
      activePeers[0].pc.oniceconnectionstatechange?.()
    })
    assert.equal(pairCount, 1)
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-dialog')), false)

    const deadlines = new Map<number, () => void>()
    const schedule = window.setTimeout.bind(window)
    context.mock.method(window, 'setTimeout', (callback: () => void, delay: number, ...args: unknown[]) => {
      if (delay === 3000 || delay === 10000) {
        deadlines.set(delay, callback)
        return delay
      }
      return schedule(callback, delay, ...args)
    })
    // Unexpected DataChannel close triggers automatic reconnect while keeping workbench child mounted.
    await act(async () => {
      activePeers[0].channel.close()
    })
    assert.equal(document.querySelector('[data-testid="workbench-child"]') === childEl, true)
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-dialog')), false)
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-status')), false)
    await act(async () => { deadlines.get(3000)!() })
    assert.match(document.querySelector('.webrtc-reconnect-status')?.textContent ?? '', /重连/)
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-dialog')), false)
    await act(async () => { deadlines.get(10000)!() })
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-status')), false)
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-dialog[open]')), true)
    assert.match(document.querySelector('.webrtc-reconnect-dialog')?.textContent ?? '', /等待重试/)
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-retry')), true)
    assert.equal(elapsed(), '0毫秒')
    assert.equal(stageElapsed(), undefined)
    const cancel = new Event('cancel', { cancelable: true, bubbles: true })
    await act(async () => { document.querySelector('.webrtc-reconnect-dialog')?.dispatchEvent(cancel) })
    assert.equal(cancel.defaultPrevented, true)

    // The browser can resume long after the retry was scheduled.
    now += 3_601_500
    for (let i = 0; i < 30 && pairCount < 2; i++) {
      await act(async () => {
        await new Promise((r) => setTimeout(r, 60))
      })
    }
    assert.equal(pairCount >= 2, true)
    assert.equal(document.querySelector('.webrtc-reconnect-stage-label')?.textContent, '请求设备配对')
    assert.equal(document.querySelectorAll('.webrtc-reconnect-stage').length, 1)
    await tickElapsed()
    assert.equal(elapsed(), '0毫秒')
    assert.equal(stageElapsed(), '0毫秒')
    await act(async () => { window.happyDOM.setWindowSize({ width: 1024, height: 844 }) })
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-dialog')), false)
    assert.equal(document.querySelector('[data-testid="workbench-child"]') === childEl, true)
    await act(async () => { window.happyDOM.setWindowSize({ width: 1023, height: 844 }) })
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-dialog[open]')), true)
    now += 1000
    await act(async () => { pendingPair.resolve() })
    await tickElapsed()
    assert.notEqual(document.querySelector('.webrtc-reconnect-stage-label')?.textContent, '请求设备配对')
    assert.equal(document.querySelectorAll('.webrtc-reconnect-elapsed').length, 1)
    assert.match(document.querySelector('.webrtc-reconnect-total')?.textContent ?? '', /^总耗时/)
    assert.equal(elapsed(), '1.0秒')
    assert.equal(stageElapsed(), '0毫秒')
    now += 500
    await tickElapsed()
    assert.equal(elapsed(), '1.5秒')
    assert.equal(stageElapsed(), '500毫秒')
    await act(async () => { pendingAnswer.resolve() })
    assert.equal(document.querySelector('[data-testid="workbench-child"]') === childEl, true)
    assert.equal(Boolean(document.querySelector('[data-webrtc-connected="true"]')), true)
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-dialog')), false)

    await act(async () => {
      window.dispatchEvent(new Event('workstep:webrtc-reconnect'))
    })
    assert.equal(pairCount, 3)
    assert.match(document.querySelector('.webrtc-reconnect-dialog[open]')?.textContent ?? '', /重连失败/)
    assert.equal(document.querySelector('.webrtc-reconnect-stage-label')?.textContent, '请求设备配对')
    assert.equal(document.querySelector('[data-testid="workbench-child"]') === childEl, true)
    assert.equal(elapsed(), '2.0秒')
    assert.equal(stageElapsed(), '2.0秒')
    now += 9000
    await tickElapsed()
    assert.equal(elapsed(), '2.0秒')
    assert.equal(stageElapsed(), '2.0秒')
    await assert.rejects(fetch('/api/tasks'), /DataChannel is disconnected/)
    assert.equal(pairCount, 3)

    await act(async () => {
      document.querySelector<HTMLButtonElement>('.webrtc-reconnect-dialog button')?.click()
    })
    assert.equal(pairCount, 4)
    assert.equal(elapsed(), '0毫秒')
    await act(async () => { pendingRetry.resolve() })
    assert.equal(Boolean(document.querySelector('[data-webrtc-connected="true"]')), true)
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-dialog')), false)
    assert.equal(document.querySelector('[data-testid="workbench-child"]') === childEl, true)
    assert.equal(childEl?.value, 'remote draft')

    await act(async () => {
      window.dispatchEvent(new Event('workstep:webrtc-reconnect'))
    })
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-dialog')), false)
    assert.equal(Boolean(document.getElementById('webrtc-remote-pair-key')), true)
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    globalThis.RTCPeerConnection = originalRtc
    globalThis.WebSocket = originalWs
    await window.happyDOM.close()
  }
})


test('WebRtcRemoteFrame shows live millisecond latency matching Gateway and actively reconnects on network change probe failure', async () => {
  assert.equal(WEBRTC_HEARTBEAT_INTERVAL_MS, 10000)
  assert.equal(WEBRTC_NET_CHANGE_PROBE_TIMEOUT_MS, 1500)

  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-probe-1/tasks')
  sessionStorage.setItem('workstep-webrtc-pair-key:dev-probe-1', 'local-secret-1234567890-abcdef')

  const originalFetch = globalThis.fetch
  const originalRtc = globalThis.RTCPeerConnection
  const originalWs = globalThis.WebSocket
  const origNavConn = Object.getOwnPropertyDescriptor(window.navigator, 'connection')
  const connTarget = new window.EventTarget()
  Object.defineProperty(window.navigator, 'connection', { configurable: true, value: connTarget })

  const activePeers: Array<{ pc: FakePeerConnection; channel: FakeChannel }> = []
  let pairCount = 0

  class FakeChannel {
    readyState: RTCDataChannelState = 'connecting'
    bufferedAmount = 0
    binaryType: BinaryType = 'arraybuffer'
    dropPings = false
    pingDelayMs = 12
    onopen: ((ev: Event) => unknown) | null = null
    onclose: ((ev: Event) => unknown) | null = null
    onerror: ((ev: RTCErrorEvent) => unknown) | null = null
    onmessage: ((ev: MessageEvent) => unknown) | null = null

    send(data: string | ArrayBuffer | ArrayBufferView): void {
      if (typeof data !== 'string') return
      const frame = JSON.parse(data) as Record<string, unknown>
      if (frame.type === 'p2p.auth') {
        queueMicrotask(() => {
          this.onmessage?.({ data: JSON.stringify({ type: 'p2p.ready' }) } as MessageEvent)
        })
        return
      }
      if (frame.type === 'p2p.ping' && !this.dropPings) {
        setTimeout(() => {
          if (this.readyState === 'open') {
            this.onmessage?.({ data: JSON.stringify({ type: 'p2p.pong', nonce: frame.nonce }) } as MessageEvent)
          }
        }, this.pingDelayMs)
      }
    }

    close(): void {
      if (this.readyState === 'closed') return
      this.readyState = 'closed'
      this.onclose?.(new Event('close'))
    }
  }

  class FakePeerConnection {
    iceGatheringState: RTCIceGatheringState = 'complete'
    iceConnectionState: RTCIceConnectionState = 'new'
    localDescription: RTCSessionDescription | null = null
    onicecandidate: ((ev: RTCPeerConnectionIceEvent) => unknown) | null = null
    oniceconnectionstatechange: (() => unknown) | null = null
    private channel: FakeChannel | null = null

    addEventListener(): void {}
    removeEventListener(): void {}

    createDataChannel(): RTCDataChannel {
      const ch = new FakeChannel()
      this.channel = ch
      activePeers.push({ pc: this, channel: ch })
      return ch as unknown as RTCDataChannel
    }

    async createOffer(): Promise<RTCSessionDescriptionInit> {
      return { type: 'offer', sdp: 'v=0\r\na=candidate:1 1 udp 1 192.168.1.5 50000 typ host\r\n' }
    }

    async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
      this.localDescription = desc as RTCSessionDescription
    }

    async setRemoteDescription(): Promise<void> {
      this.iceConnectionState = 'connected'
      queueMicrotask(() => {
        if (this.channel && this.channel.readyState !== 'closed') {
          this.channel.readyState = 'open'
          this.channel.onopen?.(new Event('open'))
        }
      })
    }

    async addIceCandidate(): Promise<void> {}

    async getStats(): Promise<RTCStatsReport> {
      return new Map<string, Record<string, unknown>>([
        ['tp', { type: 'transport', selectedCandidatePairId: 'pair-1' }],
        ['pair-1', { type: 'candidate-pair', state: 'succeeded', nominated: true, localCandidateId: 'l1', remoteCandidateId: 'r1', currentRoundTripTime: 0.025 }],
        ['l1', { type: 'local-candidate', candidateType: 'host' }],
        ['r1', { type: 'remote-candidate', candidateType: 'srflx' }],
      ]) as unknown as RTCStatsReport
    }

    close(): void {
      this.iceConnectionState = 'closed'
    }
  }

  class FakeWebSocket {
    static OPEN = 1
    readyState = 1
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    onerror: (() => unknown) | null = null
    onclose: (() => unknown) | null = null

    constructor() {
      queueMicrotask(() => {
        this.onmessage?.({ data: JSON.stringify({ type: 'client_ready' }) } as MessageEvent)
      })
    }

    send(raw: string): void {
      const msg = JSON.parse(raw) as Record<string, unknown>
      if (msg.type === 'offer') {
        queueMicrotask(() => {
          this.onmessage?.({
            data: JSON.stringify({ type: 'answer', sdp: 'v=0\r\na=candidate:1 1 udp 1 198.51.100.2 40000 typ srflx\r\n' }),
          } as MessageEvent)
        })
      }
    }

    close(): void {
      this.readyState = 3
    }
  }

  globalThis.RTCPeerConnection = FakePeerConnection as unknown as typeof RTCPeerConnection
  globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    if (url.startsWith('/api/webrtc/config?')) {
      return new Response(JSON.stringify({
        online: true,
        device_id: 'dev-probe-1',
        device_name: 'Studio Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
        direct_only: true,
        session_authorized: true,
          pair_key_salt: 'test-salt',
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    if (url === '/api/webrtc/pair') {
      pairCount += 1
      return new Response(JSON.stringify({
        session_id: `sess-${pairCount}`,
        session_token: `tok-${pairCount}`,
        p2p_ticket: `ticket-${pairCount}`,
        device_name: 'Studio Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response('{}', { status: 404 })
  }) as typeof fetch

  useWebRtcConnectionStore.setState({ connected: false, reconnecting: false, latencyMs: null, deviceName: '' })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  let resumeCount = 0
  const onResumeEvent = () => {
    resumeCount += 1
  }
  window.addEventListener('workstep:resume', onResumeEvent)

  try {
    await act(async () => {
      root.render(
        <I18nProvider>
          <WebRtcRemoteFrame>
            <div data-testid="workbench-child">
              <GatewayConnectionStatus onOpenSettings={() => {}} />
            </div>
          </WebRtcRemoteFrame>
        </I18nProvider>,
      )
    })

    for (let i = 0; i < 20; i++) {
      await act(async () => {
        await new Promise((r) => setTimeout(r, 10))
      })
    }

    assert.equal(pairCount, 1)
    const childEl = container.querySelector('[data-testid="workbench-child"]')
    assert.ok(childEl !== null)
    const pathEl = container.querySelector('[data-testid="webrtc-candidate-path"]')
    assert.equal(pathEl?.textContent, 'host ↔ srflx')

    const latencyEl = container.querySelector('[data-testid="webrtc-latency"]')
    assert.ok(latencyEl !== null)
    assert.match(latencyEl.textContent || '', /^· \d+ ms$/)

    const sidebarStatus = container.querySelector('.gateway-connection-status')
    assert.ok(sidebarStatus !== null)
    assert.equal(sidebarStatus.classList.contains('gateway-connection-status--online'), true)
    assert.match(sidebarStatus.querySelector('[role=status]')?.textContent || '', /^(?:直连|Direct) · \d+ ms$/)

    // Threshold styling matches Gateway (499 normal, 500-1000 warning, >1000 slow)
    for (const [ms, warning, slow] of [
      [499, false, false],
      [500, true, false],
      [1000, true, false],
      [1001, false, true],
    ] as const) {
      await act(async () => {
        useWebRtcConnectionStore.setState({ connected: true, reconnecting: false, latencyMs: ms, deviceName: 'Studio Mac' })
      })
      const sidebarLatency = container.querySelector('.gateway-connection-status .gateway-connection-latency')
      assert.ok(sidebarLatency !== null)
      assert.equal(sidebarLatency.textContent, ` · ${ms} ms`)
      assert.equal(sidebarLatency.classList.contains('gateway-connection-latency--warning'), warning)
      assert.equal(sidebarLatency.classList.contains('gateway-connection-latency--slow'), slow)
    }

    // Benign network change where peer still responds to p2p.ping does NOT tear down or re-pair.
    await act(async () => {
      connTarget.dispatchEvent(new Event('change'))
      await new Promise((r) => setTimeout(r, 60))
    })
    assert.equal(pairCount, 1)
    assert.equal(container.querySelector('[data-testid="workbench-child"]') === childEl, true)

    // Silent network drop (channel stays 'open' & ICE stays 'connected', but UDP path drops pings)
    // triggers probe timeout -> automatic reconnect preserving workbench child and firing workstep:resume.
    activePeers[0].channel.dropPings = true
    await act(async () => {
      connTarget.dispatchEvent(new Event('change'))
      await new Promise((r) => setTimeout(r, 100))
      activePeers[0].channel.dropPings = false
      await new Promise((r) => setTimeout(r, 1550))
    })
    assert.equal(pairCount, 1, 'one lost probe must not close the working channel')

    activePeers[0].channel.dropPings = true
    await act(async () => {
      connTarget.dispatchEvent(new Event('change'))
    })

    for (let i = 0; i < 70 && pairCount < 2; i++) {
      await act(async () => {
        await new Promise((r) => setTimeout(r, 60))
      })
    }

    assert.equal(pairCount >= 2, true)
    assert.equal(container.querySelector('[data-testid="workbench-child"]') === childEl, true)
    assert.equal(Boolean(container.querySelector('[data-webrtc-connected="true"]')), true)
    assert.equal(resumeCount >= 1, true)
    const recoveredStatus = container.querySelector('.gateway-connection-status [role=status]')?.textContent || ''
    assert.match(recoveredStatus, /^(?:直连|Direct) · \d+ ms$/)
    assert.match(container.querySelector('[data-testid="webrtc-latency"]')?.textContent || '', /^· \d+ ms$/)

    const recoveredPeer = activePeers.at(-1)!
    const recoveredPairCount = pairCount
    await act(async () => {
      recoveredPeer.channel.onerror?.(new Event('error') as RTCErrorEvent)
      await new Promise((r) => setTimeout(r, 1200))
    })
    assert.equal(pairCount, recoveredPairCount + 1)
    assert.equal(container.querySelector('[data-testid="workbench-child"]') === childEl, true)
    assert.ok(container.querySelector('[data-webrtc-connected="true"]'))
  } finally {
    container.remove()
    window.removeEventListener('workstep:resume', onResumeEvent)
    if (origNavConn) Object.defineProperty(window.navigator, 'connection', origNavConn)
    else Reflect.deleteProperty(window.navigator, 'connection')
    await act(async () => root.unmount())
    useWebRtcConnectionStore.setState({ connected: false, reconnecting: false, latencyMs: null, deviceName: '' })
    globalThis.fetch = originalFetch
    globalThis.RTCPeerConnection = originalRtc
    globalThis.WebSocket = originalWs
    await window.happyDOM.close()
  }
})



test('pairing errors offer one-click diagnostics even without a connection snapshot', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-copy')
  const key = 'K'.repeat(32)
  sessionStorage.setItem('workstep-webrtc-pair-key:dev-copy', key)
  const originalFetch = globalThis.fetch
  let copied = ''
  Object.defineProperty(window.navigator, 'clipboard', { configurable: true, value: { async writeText(text: string) { copied = text } } })
  globalThis.fetch = (async (input: RequestInfo | URL) => String(input).includes('/config?')
    ? new Response(JSON.stringify({ online: true, device_name: 'Mac', pair_key_salt: 'salt', stun_urls: [] }))
    : new Response(JSON.stringify({detail:'Pairing failed (403)'}), {status:403})) as typeof fetch
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => { root.render(<I18nProvider><WebRtcRemoteFrame><div /></WebRtcRemoteFrame></I18nProvider>); await new Promise(r => setTimeout(r, 40)) })
    const copy = [...container.querySelectorAll('button')].find(button => button.textContent === '复制诊断信息')
    assert.equal(Boolean(copy), true)
    await act(async () => { copy!.click(); await Promise.resolve() })
    assert.match(copied, /Pairing failed/)
    assert.equal(JSON.parse(copied).deviceId, 'dev-copy')
    assert.equal(copied.includes(key), false)
    assert.equal(container.querySelector('.webrtc-error-details [role=status]')?.textContent, '已复制')
  } finally {
    await act(async () => root.unmount())
    container.remove()
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('GatewayConnectionStatus labels direct connection method (IPv6, IPv4, LAN, UDP multi-port)', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-label/')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => {
      root.render(
        <I18nProvider>
          <GatewayConnectionStatus onOpenSettings={() => {}} />
        </I18nProvider>,
      )
    })

    const cases = [
      { state: { connected: true, reconnecting: false, latencyMs: 15, deviceName: 'Mac', transportMode: 'webrtc' as const, addressFamily: 'ipv6', testedPath: undefined }, expected: /^V6 直连 · 15 ms$/ },
      { state: { connected: true, reconnecting: false, latencyMs: 16, deviceName: 'Mac', transportMode: 'udp-multi' as const, addressFamily: 'ipv4', testedPath: 'udp-multi' }, expected: /^UDP 多端口 · 16 ms$/ },
      { state: { connected: true, reconnecting: false, latencyMs: 5, deviceName: 'Mac', transportMode: 'webrtc' as const, addressFamily: 'ipv4', testedPath: 'lan' }, expected: /^局域网直连 · 5 ms$/ },
      { state: { connected: true, reconnecting: false, latencyMs: 20, deviceName: 'Mac', transportMode: 'webrtc' as const, addressFamily: 'ipv4', testedPath: 'ipv4-punch' }, expected: /^V4 直连 · 20 ms$/ },
      { state: { connected: true, reconnecting: false, latencyMs: 12, deviceName: 'Mac', transportMode: 'webrtc' as const, addressFamily: '', testedPath: undefined }, expected: /^直连 · 12 ms$/ },
    ]
    for (const item of cases) {
      await act(async () => {
        useWebRtcConnectionStore.setState(item.state)
      })
      const statusText = container.querySelector('.gateway-connection-status [role=status]')?.textContent || ''
      assert.match(statusText, item.expected)
    }
  } finally {
    await act(async () => root.unmount())
    useWebRtcConnectionStore.setState({ connected: false, reconnecting: false, latencyMs: null, deviceName: '', transportMode: undefined, addressFamily: '', testedPath: undefined })
    container.remove()
    await window.happyDOM.close()
  }
})

test('global WebRTC fetch waits for reconnect instead of immediately throwing DataChannel disconnected', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-wait/')
  const { installGlobalWebRtcTransport } = await import('../src/webrtc/transportAdapter')
  type TransportLike = Parameters<typeof installGlobalWebRtcTransport>[0]
  const closedTransport = {
    isOpen: false,
    async fetch() { throw new TypeError('WebRTC P2P DataChannel is disconnected') },
    createWebSocket() { throw new Error('unused') },
  } as unknown as TransportLike
  const freshTransport = {
    isOpen: true,
    async fetch() { return new Response(JSON.stringify({ ok: true }), { status: 200 }) },
    createWebSocket() { throw new Error('unused') },
  } as unknown as TransportLike

  let waited = 0
  const restore = installGlobalWebRtcTransport(closedTransport, async () => {
    waited++
    await new Promise(resolve => setTimeout(resolve, 10))
    return freshTransport
  })
  try {
    const res = await globalThis.fetch('/api/health')
    assert.equal(waited, 1)
    assert.equal(res.status, 200)
    assert.deepEqual(await res.json(), { ok: true })
  } finally {
    restore()
    await window.happyDOM.close()
  }
})

test('WebRtcRemoteFrame retries the resume probe before reconnecting and shields concurrent fetches', async () => {
  const { WEBRTC_RESUME_PROBE_TIMEOUT_MS } = await import('../src/webrtc/WebRtcRemoteFrame')
  assert.equal(WEBRTC_RESUME_PROBE_TIMEOUT_MS, 800)

  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-resume-1/tasks')
  sessionStorage.setItem('workstep-webrtc-pair-key:dev-resume-1', 'local-secret-1234567890-abcdef')

  const originalFetch = globalThis.fetch
  const originalRtc = globalThis.RTCPeerConnection
  const originalWs = globalThis.WebSocket

  const activePeers: Array<{ channel: FakeChannel }> = []
  let pairCount = 0

  class FakeChannel {
    readyState: RTCDataChannelState = 'connecting'
    bufferedAmount = 0
    binaryType: BinaryType = 'arraybuffer'
    dropAll = false
    dropNextPing = false
    pingCount = 0
    onopen: ((ev: Event) => unknown) | null = null
    onclose: ((ev: Event) => unknown) | null = null
    onerror: ((ev: RTCErrorEvent) => unknown) | null = null
    onmessage: ((ev: MessageEvent) => unknown) | null = null

    send(data: string | ArrayBuffer | ArrayBufferView): void {
      if (typeof data !== 'string') return
      const frame = JSON.parse(data) as Record<string, unknown>
      if (frame.type === 'p2p.auth') {
        queueMicrotask(() => {
          this.onmessage?.({ data: JSON.stringify({ type: 'p2p.ready' }) } as MessageEvent)
        })
        return
      }
      if (frame.type === 'p2p.ping') {
        this.pingCount += 1
        if (this.dropAll || this.dropNextPing) {
          this.dropNextPing = false
          return
        }
        queueMicrotask(() => {
          if (this.readyState === 'open') {
            this.onmessage?.({ data: JSON.stringify({ type: 'p2p.pong', nonce: frame.nonce }) } as MessageEvent)
          }
        })
        return
      }
      if (this.dropAll) return
      if (frame.type === 'http.request') {
        const payload = frame.payload as Record<string, unknown>
        if (payload.phase === 'start') {
          const streamId = String(frame.stream_id)
          queueMicrotask(() => {
            if (this.readyState !== 'open') return
            this.onmessage?.({
              data: JSON.stringify({
                stream_id: streamId,
                type: 'http.response',
                payload: { phase: 'start', status: 200, headers: [['content-type', 'application/json']] },
              }),
            } as MessageEvent)
            this.onmessage?.({
              data: JSON.stringify({
                stream_id: streamId,
                type: 'http.response',
                payload: { phase: 'end' },
              }),
            } as MessageEvent)
          })
        }
      }
    }

    close(): void {
      if (this.readyState === 'closed') return
      this.readyState = 'closed'
      this.onclose?.(new Event('close'))
    }
  }

  class FakePeerConnection {
    iceGatheringState: RTCIceGatheringState = 'complete'
    iceConnectionState: RTCIceConnectionState = 'new'
    localDescription: RTCSessionDescription | null = null
    onicecandidate: ((ev: RTCPeerConnectionIceEvent) => unknown) | null = null
    oniceconnectionstatechange: (() => unknown) | null = null
    private channel: FakeChannel | null = null

    addEventListener(): void {}
    removeEventListener(): void {}
    createDataChannel(): RTCDataChannel {
      const ch = new FakeChannel()
      this.channel = ch
      activePeers.push({ channel: ch })
      return ch as unknown as RTCDataChannel
    }
    async createOffer(): Promise<RTCSessionDescriptionInit> {
      return { type: 'offer', sdp: 'v=0\r\na=candidate:1 1 udp 1 192.168.1.5 50000 typ host\r\n' }
    }
    async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
      this.localDescription = desc as RTCSessionDescription
    }
    async setRemoteDescription(): Promise<void> {
      this.iceConnectionState = 'connected'
      queueMicrotask(() => {
        if (this.channel && this.channel.readyState !== 'closed') {
          this.channel.readyState = 'open'
          this.channel.onopen?.(new Event('open'))
        }
      })
    }
    async addIceCandidate(): Promise<void> {}
    async getStats(): Promise<RTCStatsReport> {
      return new Map<string, Record<string, unknown>>([
        ['tp', { type: 'transport', selectedCandidatePairId: 'pair-1' }],
        ['pair-1', { type: 'candidate-pair', state: 'succeeded', nominated: true, localCandidateId: 'l1', remoteCandidateId: 'r1', currentRoundTripTime: 0.01 }],
        ['l1', { type: 'local-candidate', candidateType: 'host', address: '192.168.1.5' }],
        ['r1', { type: 'remote-candidate', candidateType: 'host', address: '192.168.1.9' }],
      ]) as unknown as RTCStatsReport
    }
    close(): void { this.iceConnectionState = 'closed' }
  }

  class FakeWebSocket {
    static OPEN = 1
    readyState = 1
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    onerror: (() => unknown) | null = null
    onclose: (() => unknown) | null = null
    constructor() {
      queueMicrotask(() => {
        this.onmessage?.({ data: JSON.stringify({ type: 'client_ready' }) } as MessageEvent)
      })
    }
    send(raw: string): void {
      const msg = JSON.parse(raw) as Record<string, unknown>
      if (msg.type === 'offer') {
        queueMicrotask(() => {
          this.onmessage?.({
            data: JSON.stringify({ type: 'answer', sdp: 'v=0\r\na=candidate:1 1 udp 1 192.168.1.9 40000 typ host\r\n' }),
          } as MessageEvent)
        })
      }
    }
    close(): void { this.readyState = 3 }
  }

  globalThis.RTCPeerConnection = FakePeerConnection as unknown as typeof RTCPeerConnection
  globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    if (url.startsWith('/api/webrtc/config?')) {
      return new Response(JSON.stringify({
        online: true,
        device_id: 'dev-resume-1',
        device_name: 'Office Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
        direct_only: true,
        pair_key_salt: 'test-salt',
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    if (url === '/api/webrtc/pair') {
      pairCount += 1
      return new Response(JSON.stringify({
        session_id: `sess-${pairCount}`,
        session_token: `tok-${pairCount}`,
        p2p_ticket: `ticket-${pairCount}`,
        device_name: 'Office Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response('{}', { status: 404 })
  }) as typeof fetch

  const root = createRoot(document.body.appendChild(document.createElement('div')))
  try {
    await act(async () => {
      root.render(
        <I18nProvider>
          <WebRtcRemoteFrame>
            <div data-testid="workbench-child">remote-content</div>
          </WebRtcRemoteFrame>
        </I18nProvider>,
      )
    })
    for (let i = 0; i < 15 && pairCount < 1; i++) {
      await act(async () => { await new Promise(r => setTimeout(r, 15)) })
    }
    assert.equal(pairCount, 1)
    assert.equal(Boolean(document.querySelector('[data-webrtc-connected="true"]')), true)

    // Advance past the initial-connect guard before dispatching foreground events.
    await act(async () => { await new Promise(r => setTimeout(r, 550)) })
    const channel = activePeers[0].channel
    const initialPingCount = channel.pingCount
    channel.dropNextPing = true

    await act(async () => {
      window.dispatchEvent(new Event('workstep:resume'))
      document.dispatchEvent(new Event('visibilitychange'))
      const response = await globalThis.fetch('/api/sessions')
      assert.equal(response.status, 200)
    })
    assert.equal(channel.pingCount - initialPingCount, 2, 'foreground events share one probe sequence')
    assert.equal(pairCount, 1, 'the second reply keeps the original connection')
    assert.equal(channel.readyState, 'open')

    channel.dropNextPing = true
    const beforeOnline = channel.pingCount
    await act(async () => {
      window.dispatchEvent(new Event('online'))
      window.dispatchEvent(new Event('workstep:resume'))
      const response = await globalThis.fetch('/api/sessions')
      assert.equal(response.status, 200)
      assert.equal(channel.pingCount - beforeOnline, 2, 'chat refresh waits for the shared network and resume probe')
    })

    const healthyPingCount = channel.pingCount
    channel.dropAll = true

    // Simulate returning from another Android app: workstep:resume + immediate chat GET refresh.
    const startedAt = Date.now()
    let shieldedRes!: Response
    await act(async () => {
      window.dispatchEvent(new Event('workstep:resume'))
      const reqPromise = globalThis.fetch('/api/sessions')
      for (let i = 0; i < 40 && pairCount < 2; i++) {
        await new Promise(r => setTimeout(r, 60))
      }
      shieldedRes = await reqPromise
    })

    const elapsedMs = Date.now() - startedAt
    assert.equal(channel.pingCount - healthyPingCount, 2, 'the silent channel gets two probes')
    assert.equal(pairCount, 2, 'two failed resume probes trigger one reconnect')
    assert.ok(elapsedMs < 3500, `expected fast resume recovery (<3.5s), took ${elapsedMs}ms`)
    assert.equal(shieldedRes.status, 200, 'concurrent fetch on resume must be transparently shielded')
  } finally {
    await act(async () => root.unmount())
    useWebRtcConnectionStore.setState({ connected: false, reconnecting: false, latencyMs: null, deviceName: '' })
    globalThis.fetch = originalFetch
    globalThis.RTCPeerConnection = originalRtc
    globalThis.WebSocket = originalWs
    await window.happyDOM.close()
  }
})


test('WebRtcRemoteFrame handles workstep:soft-reload in-place without re-pairing when P2P is active', async () => {
  const { useEffect } = await import('react')
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-soft-reload/tasks')
  sessionStorage.setItem('workstep-webrtc-pair-key:dev-soft-reload', 'local-secret-1234567890-abcdef')

  const originalFetch = globalThis.fetch
  const originalRtc = globalThis.RTCPeerConnection
  const originalWs = globalThis.WebSocket

  let pairCount = 0
  let mountCount = 0

  function CountingChild() {
    useEffect(() => {
      mountCount += 1
    }, [])
    return <div data-testid="soft-reload-child">mounted</div>
  }

  class FakeChannel {
    readyState: RTCDataChannelState = 'connecting'
    bufferedAmount = 0
    binaryType: BinaryType = 'arraybuffer'
    onopen: ((ev: Event) => unknown) | null = null
    onclose: ((ev: Event) => unknown) | null = null
    onerror: ((ev: RTCErrorEvent) => unknown) | null = null
    onmessage: ((ev: MessageEvent) => unknown) | null = null

    send(data: string | ArrayBuffer | ArrayBufferView): void {
      if (typeof data !== 'string') return
      const frame = JSON.parse(data) as Record<string, unknown>
      if (frame.type === 'p2p.auth') {
        queueMicrotask(() => {
          this.onmessage?.({ data: JSON.stringify({ type: 'p2p.ready' }) } as MessageEvent)
        })
      } else if (frame.type === 'p2p.ping') {
        queueMicrotask(() => {
          if (this.readyState === 'open') {
            this.onmessage?.({ data: JSON.stringify({ type: 'p2p.pong', nonce: frame.nonce }) } as MessageEvent)
          }
        })
      }
    }

    close(): void {
      if (this.readyState === 'closed') return
      this.readyState = 'closed'
      this.onclose?.(new Event('close'))
    }
  }

  class FakePeerConnection {
    iceGatheringState: RTCIceGatheringState = 'complete'
    iceConnectionState: RTCIceConnectionState = 'new'
    localDescription: RTCSessionDescription | null = null
    onicecandidate: ((ev: RTCPeerConnectionIceEvent) => unknown) | null = null
    oniceconnectionstatechange: (() => unknown) | null = null
    private channel: FakeChannel | null = null

    addEventListener(): void {}
    removeEventListener(): void {}
    createDataChannel(): RTCDataChannel {
      const ch = new FakeChannel()
      this.channel = ch
      return ch as unknown as RTCDataChannel
    }
    async createOffer(): Promise<RTCSessionDescriptionInit> {
      return { type: 'offer', sdp: 'v=0\r\na=candidate:1 1 udp 1 192.168.1.5 50000 typ host\r\n' }
    }
    async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
      this.localDescription = desc as RTCSessionDescription
    }
    async setRemoteDescription(): Promise<void> {
      this.iceConnectionState = 'connected'
      queueMicrotask(() => {
        if (this.channel && this.channel.readyState !== 'closed') {
          this.channel.readyState = 'open'
          this.channel.onopen?.(new Event('open'))
        }
      })
    }
    async addIceCandidate(): Promise<void> {}
    async getStats(): Promise<RTCStatsReport> {
      return new Map<string, Record<string, unknown>>([
        ['tp', { type: 'transport', selectedCandidatePairId: 'pair-1' }],
        ['pair-1', { type: 'candidate-pair', state: 'succeeded', nominated: true, localCandidateId: 'l1', remoteCandidateId: 'r1', currentRoundTripTime: 0.008 }],
        ['l1', { type: 'local-candidate', candidateType: 'host', address: '192.168.1.5' }],
        ['r1', { type: 'remote-candidate', candidateType: 'host', address: '192.168.1.9' }],
      ]) as unknown as RTCStatsReport
    }
    close(): void { this.iceConnectionState = 'closed' }
  }

  class FakeWebSocket {
    static OPEN = 1
    readyState = 1
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    onerror: (() => unknown) | null = null
    onclose: (() => unknown) | null = null
    constructor() {
      queueMicrotask(() => {
        this.onmessage?.({ data: JSON.stringify({ type: 'client_ready' }) } as MessageEvent)
      })
    }
    send(raw: string): void {
      const msg = JSON.parse(raw) as Record<string, unknown>
      if (msg.type === 'offer') {
        queueMicrotask(() => {
          this.onmessage?.({
            data: JSON.stringify({ type: 'answer', sdp: 'v=0\r\na=candidate:1 1 udp 1 192.168.1.9 40000 typ host\r\n' }),
          } as MessageEvent)
        })
      }
    }
    close(): void { this.readyState = 3 }
  }

  globalThis.RTCPeerConnection = FakePeerConnection as unknown as typeof RTCPeerConnection
  globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    if (url.startsWith('/api/webrtc/config?')) {
      return new Response(JSON.stringify({
        online: true,
        device_id: 'dev-soft-reload',
        device_name: 'Office Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
        direct_only: true,
        pair_key_salt: 'test-salt',
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    if (url === '/api/webrtc/pair') {
      pairCount += 1
      return new Response(JSON.stringify({
        session_id: `sess-${pairCount}`,
        session_token: `tok-${pairCount}`,
        p2p_ticket: `ticket-${pairCount}`,
        device_name: 'Office Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response('{}', { status: 404 })
  }) as typeof fetch

  const root = createRoot(document.body.appendChild(document.createElement('div')))
  try {
    await act(async () => {
      root.render(
        <I18nProvider>
          <WebRtcRemoteFrame>
            <CountingChild />
          </WebRtcRemoteFrame>
        </I18nProvider>,
      )
    })
    for (let i = 0; i < 15 && pairCount < 1; i++) {
      await act(async () => { await new Promise(r => setTimeout(r, 15)) })
    }
    assert.equal(pairCount, 1)
    assert.equal(mountCount, 1)
    const beforeEl = document.querySelector('[data-testid="soft-reload-child"]')
    assert.ok(beforeEl !== null)

    // Dispatch workstep:soft-reload -> handled in-place, remounts workbench, ZERO re-pairing!
    const detail = { handled: false }
    await act(async () => {
      window.dispatchEvent(new window.CustomEvent('workstep:soft-reload', { detail }))
      await new Promise(r => setTimeout(r, 30))
    })
    assert.equal(detail.handled, true)
    assert.equal(pairCount, 1, 'soft reload must keep existing P2P tunnel without re-pairing')
    assert.equal(mountCount, 2, 'soft reload must remount workbench children to refresh data')
    assert.equal(document.querySelector('[data-testid="soft-reload-child"]') !== beforeEl, true)
    assert.equal(Boolean(document.querySelector('[data-webrtc-connected="true"]')), true)
  } finally {
    await act(async () => root.unmount())
    useWebRtcConnectionStore.setState({ connected: false, reconnecting: false, latencyMs: null, deviceName: '' })
    globalThis.fetch = originalFetch
    globalThis.RTCPeerConnection = originalRtc
    globalThis.WebSocket = originalWs
    await window.happyDOM.close()
  }
})


test('WebRtcRemoteFrame ignores navigator.connection jitter when transport type is unchanged and probes on actual type switch', async () => {
  const { WEBRTC_HEARTBEAT_TIMEOUT_MS, WEBRTC_HEARTBEAT_MISS_LIMIT } = await import('../src/webrtc/WebRtcRemoteFrame')
  assert.equal(WEBRTC_HEARTBEAT_TIMEOUT_MS, 5000)
  assert.equal(WEBRTC_HEARTBEAT_MISS_LIMIT, 3)

  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-jitter/tasks')
  sessionStorage.setItem('workstep-webrtc-pair-key:dev-jitter', 'local-secret-1234567890-abcdef')

  const originalFetch = globalThis.fetch
  const originalRtc = globalThis.RTCPeerConnection
  const originalWs = globalThis.WebSocket
  const origNavConn = Object.getOwnPropertyDescriptor(window.navigator, 'connection')
  const connTarget = Object.assign(new window.EventTarget(), { type: 'cellular' })
  Object.defineProperty(window.navigator, 'connection', { configurable: true, value: connTarget })

  let pairCount = 0
  let pingCount = 0

  class FakeChannel {
    readyState: RTCDataChannelState = 'connecting'
    bufferedAmount = 0
    binaryType: BinaryType = 'arraybuffer'
    onopen: ((ev: Event) => unknown) | null = null
    onclose: ((ev: Event) => unknown) | null = null
    onerror: ((ev: RTCErrorEvent) => unknown) | null = null
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    send(data: string | ArrayBuffer | ArrayBufferView): void {
      if (typeof data !== 'string') return
      const frame = JSON.parse(data) as Record<string, unknown>
      if (frame.type === 'p2p.auth') {
        queueMicrotask(() => { this.onmessage?.({ data: JSON.stringify({ type: 'p2p.ready' }) } as MessageEvent) })
        return
      }
      if (frame.type === 'p2p.ping') {
        pingCount += 1
        queueMicrotask(() => {
          if (this.readyState === 'open') {
            this.onmessage?.({ data: JSON.stringify({ type: 'p2p.pong', nonce: frame.nonce }) } as MessageEvent)
          }
        })
      }
    }
    close(): void { this.readyState = 'closed' }
  }

  class FakePeerConnection {
    iceGatheringState: RTCIceGatheringState = 'complete'
    iceConnectionState: RTCIceConnectionState = 'new'
    localDescription: RTCSessionDescription | null = null
    onicecandidate: ((ev: RTCPeerConnectionIceEvent) => unknown) | null = null
    oniceconnectionstatechange: (() => unknown) | null = null
    private channel: FakeChannel | null = null
    addEventListener(): void {}
    removeEventListener(): void {}
    createDataChannel(): RTCDataChannel {
      const ch = new FakeChannel()
      this.channel = ch
      return ch as unknown as RTCDataChannel
    }
    async createOffer(): Promise<RTCSessionDescriptionInit> {
      return { type: 'offer', sdp: 'v=0\r\na=candidate:1 1 udp 1 192.168.1.5 50000 typ host\r\n' }
    }
    async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
      this.localDescription = desc as RTCSessionDescription
    }
    async setRemoteDescription(): Promise<void> {
      this.iceConnectionState = 'connected'
      queueMicrotask(() => {
        if (this.channel && this.channel.readyState !== 'closed') {
          this.channel.readyState = 'open'
          this.channel.onopen?.(new Event('open'))
        }
      })
    }
    async addIceCandidate(): Promise<void> {}
    async getStats(): Promise<RTCStatsReport> {
      return new Map<string, Record<string, unknown>>([
        ['tp', { type: 'transport', selectedCandidatePairId: 'pair-1' }],
        ['pair-1', { type: 'candidate-pair', state: 'succeeded', nominated: true, localCandidateId: 'l1', remoteCandidateId: 'r1', currentRoundTripTime: 0.02 }],
        ['l1', { type: 'local-candidate', candidateType: 'host' }],
        ['r1', { type: 'remote-candidate', candidateType: 'srflx' }],
      ]) as unknown as RTCStatsReport
    }
    close(): void { this.iceConnectionState = 'closed' }
  }

  class FakeWebSocket {
    static OPEN = 1
    readyState = 1
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    onerror: (() => unknown) | null = null
    onclose: (() => unknown) | null = null
    constructor() {
      queueMicrotask(() => { this.onmessage?.({ data: JSON.stringify({ type: 'client_ready' }) } as MessageEvent) })
    }
    send(raw: string): void {
      const msg = JSON.parse(raw) as Record<string, unknown>
      if (msg.type === 'offer') {
        queueMicrotask(() => {
          this.onmessage?.({
            data: JSON.stringify({ type: 'answer', sdp: 'v=0\r\na=candidate:1 1 udp 1 198.51.100.2 40000 typ srflx\r\n' }),
          } as MessageEvent)
        })
      }
    }
    close(): void { this.readyState = 3 }
  }

  globalThis.RTCPeerConnection = FakePeerConnection as unknown as typeof RTCPeerConnection
  globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    if (url.startsWith('/api/webrtc/config?')) {
      return new Response(JSON.stringify({
        online: true, device_id: 'dev-jitter', device_name: 'Office Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'], direct_only: true, pair_key_salt: 'test-salt',
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    if (url === '/api/webrtc/pair') {
      pairCount += 1
      return new Response(JSON.stringify({
        session_id: `sess-${pairCount}`, session_token: `tok-${pairCount}`, p2p_ticket: `ticket-${pairCount}`,
        device_name: 'Office Mac', stun_urls: ['stun:stun.cloudflare.com:3478'],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response('{}', { status: 404 })
  }) as typeof fetch

  const root = createRoot(document.body.appendChild(document.createElement('div')))
  try {
    await act(async () => {
      root.render(
        <I18nProvider>
          <WebRtcRemoteFrame>
            <div>jitter-child</div>
          </WebRtcRemoteFrame>
        </I18nProvider>,
      )
    })
    for (let i = 0; i < 15 && pairCount < 1; i++) {
      await act(async () => { await new Promise(r => setTimeout(r, 15)) })
    }
    assert.equal(pairCount, 1)
    const pingsAfterConnect = pingCount

    // Cellular downlink/rtt estimate jitter (type remains 'cellular') must NOT trigger a probe.
    await act(async () => {
      connTarget.dispatchEvent(new Event('change'))
      await new Promise(r => setTimeout(r, 40))
    })
    assert.equal(pingCount, pingsAfterConnect, 'unchanged connection.type must not trigger aggressive network probe')

    // Actual interface switch ('cellular' -> 'wifi') MUST trigger a probe.
    connTarget.type = 'wifi'
    await act(async () => {
      connTarget.dispatchEvent(new Event('change'))
      await new Promise(r => setTimeout(r, 40))
    })
    assert.equal(pingCount, pingsAfterConnect + 1, 'real connection.type switch must trigger network probe')

    // Offline transition ('wifi' -> 'none') must NOT fire a futile probe while offline.
    connTarget.type = 'none'
    await act(async () => {
      connTarget.dispatchEvent(new Event('change'))
      await new Promise(r => setTimeout(r, 40))
    })
    assert.equal(pingCount, pingsAfterConnect + 1, 'transition to none must not probe while offline')

    // Android WebView builds where connection.type is undefined/unknown must NOT probe on downlink/rtt jitter.
    connTarget.type = undefined as unknown as string
    await act(async () => {
      connTarget.dispatchEvent(new Event('change'))
      await new Promise(r => setTimeout(r, 40))
    })
    assert.equal(pingCount, pingsAfterConnect + 1, 'missing connection.type must not trigger aggressive network probe')

    // Network events while hidden in background must not probe or tear down the tunnel.
    const origVis = Object.getOwnPropertyDescriptor(document, 'visibilityState')
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' })
    try {
      connTarget.type = 'cellular'
      await act(async () => {
        connTarget.dispatchEvent(new Event('change'))
        window.dispatchEvent(new Event('online'))
        await new Promise(r => setTimeout(r, 40))
      })
      assert.equal(pingCount, pingsAfterConnect + 1, 'hidden background network events must not probe')
    } finally {
      if (origVis) Object.defineProperty(document, 'visibilityState', origVis)
      else Reflect.deleteProperty(document, 'visibilityState')
    }
  } finally {
    if (origNavConn) Object.defineProperty(window.navigator, 'connection', origNavConn)
    else Reflect.deleteProperty(window.navigator, 'connection')
    await act(async () => root.unmount())
    useWebRtcConnectionStore.setState({ connected: false, reconnecting: false, latencyMs: null, deviceName: '' })
    globalThis.fetch = originalFetch
    globalThis.RTCPeerConnection = originalRtc
    globalThis.WebSocket = originalWs
    await window.happyDOM.close()
  }
})

test('WebRtcRemoteFrame defers hidden disconnects until foreground return and reconnects silently without backoff', async () => {
  const { WEBRTC_RESUME_PROBE_RETRY_TIMEOUT_MS } = await import('../src/webrtc/WebRtcRemoteFrame')
  assert.ok(WEBRTC_RESUME_PROBE_RETRY_TIMEOUT_MS >= 1800)

  const { window, document } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 390, height: 844 })
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-bg-defer/tasks')
  sessionStorage.setItem('workstep-webrtc-pair-key:dev-bg-defer', 'local-secret-1234567890-abcdef')

  const originalFetch = globalThis.fetch
  const originalRtc = globalThis.RTCPeerConnection
  const originalWs = globalThis.WebSocket
  const origVisibility = Object.getOwnPropertyDescriptor(document, 'visibilityState')
  let visState: DocumentVisibilityState = 'visible'
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visState })

  const activePeers: Array<{ channel: FakeChannel }> = []
  let pairCount = 0

  class FakeChannel {
    readyState: RTCDataChannelState = 'connecting'
    bufferedAmount = 0
    binaryType: BinaryType = 'arraybuffer'
    onopen: ((ev: Event) => unknown) | null = null
    onclose: ((ev: Event) => unknown) | null = null
    onerror: ((ev: RTCErrorEvent) => unknown) | null = null
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    send(data: string | ArrayBuffer | ArrayBufferView): void {
      if (typeof data !== 'string') return
      const frame = JSON.parse(data) as Record<string, unknown>
      if (frame.type === 'p2p.auth') {
        queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ type: 'p2p.ready' }) } as MessageEvent))
      } else if (frame.type === 'p2p.ping') {
        queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ type: 'p2p.pong', nonce: frame.nonce }) } as MessageEvent))
      }
    }
    close(): void {
      if (this.readyState === 'closed') return
      this.readyState = 'closed'
      this.onclose?.(new Event('close'))
    }
  }

  class FakePeerConnection {
    iceGatheringState: RTCIceGatheringState = 'complete'
    iceConnectionState: RTCIceConnectionState = 'new'
    localDescription: RTCSessionDescription | null = null
    onicecandidate: ((ev: RTCPeerConnectionIceEvent) => unknown) | null = null
    oniceconnectionstatechange: (() => unknown) | null = null
    private channel: FakeChannel | null = null
    addEventListener(): void {}
    removeEventListener(): void {}
    createDataChannel(): RTCDataChannel {
      const ch = new FakeChannel()
      this.channel = ch
      activePeers.push({ channel: ch })
      return ch as unknown as RTCDataChannel
    }
    async createOffer(): Promise<RTCSessionDescriptionInit> {
      return { type: 'offer', sdp: 'v=0\r\na=candidate:1 1 udp 1 192.168.1.5 50000 typ host\r\n' }
    }
    async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
      this.localDescription = desc as RTCSessionDescription
    }
    async setRemoteDescription(): Promise<void> {
      this.iceConnectionState = 'connected'
      queueMicrotask(() => {
        if (this.channel && this.channel.readyState !== 'closed') {
          this.channel.readyState = 'open'
          this.channel.onopen?.(new Event('open'))
        }
      })
    }
    async addIceCandidate(): Promise<void> {}
    async getStats(): Promise<RTCStatsReport> {
      return new Map<string, Record<string, unknown>>([
        ['tp', { type: 'transport', selectedCandidatePairId: 'pair-1' }],
        ['pair-1', { type: 'candidate-pair', state: 'succeeded', nominated: true, localCandidateId: 'l1', remoteCandidateId: 'r1', currentRoundTripTime: 0.005 }],
        ['l1', { type: 'local-candidate', candidateType: 'host', address: '192.168.1.5' }],
        ['r1', { type: 'remote-candidate', candidateType: 'host', address: '192.168.1.9' }],
      ]) as unknown as RTCStatsReport
    }
    close(): void { this.iceConnectionState = 'closed' }
  }

  class FakeWebSocket {
    static OPEN = 1
    readyState = 1
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    onerror: (() => unknown) | null = null
    onclose: (() => unknown) | null = null
    constructor() {
      queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ type: 'client_ready' }) } as MessageEvent))
    }
    send(raw: string): void {
      const msg = JSON.parse(raw) as Record<string, unknown>
      if (msg.type === 'offer') {
        queueMicrotask(() => this.onmessage?.({
          data: JSON.stringify({ type: 'answer', sdp: 'v=0\r\na=candidate:1 1 udp 1 192.168.1.9 40000 typ host\r\n' }),
        } as MessageEvent))
      }
    }
    close(): void { this.readyState = 3 }
  }

  globalThis.RTCPeerConnection = FakePeerConnection as unknown as typeof RTCPeerConnection
  globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    if (url.startsWith('/api/webrtc/config?')) {
      return new Response(JSON.stringify({
        online: true, device_id: 'dev-bg-defer', device_name: 'Office Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'], direct_only: true, pair_key_salt: 'test-salt',
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    if (url === '/api/webrtc/pair') {
      pairCount += 1
      return new Response(JSON.stringify({
        session_id: `sess-${pairCount}`, session_token: `tok-${pairCount}`, p2p_ticket: `ticket-${pairCount}`,
        device_name: 'Office Mac', stun_urls: ['stun:stun.cloudflare.com:3478'],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response('{}', { status: 404 })
  }) as typeof fetch

  const root = createRoot(document.body.appendChild(document.createElement('div')))
  try {
    await act(async () => {
      root.render(
        <I18nProvider>
          <WebRtcRemoteFrame>
            <div data-testid="bg-child">ok</div>
          </WebRtcRemoteFrame>
        </I18nProvider>,
      )
    })
    for (let i = 0; i < 15 && pairCount < 1; i++) {
      await act(async () => { await new Promise(r => setTimeout(r, 15)) })
    }
    assert.equal(pairCount, 1)

    // Switch app to background; channel closes while hidden.
    visState = 'hidden'
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
      activePeers[0].channel.close()
      await new Promise(r => setTimeout(r, 80))
    })
    assert.equal(pairCount, 1, 'hidden disconnect must not burn reconnect attempts in background')
    assert.equal(Boolean(document.querySelector('.webrtc-reconnect-dialog')), false)

    const reports: Record<string, unknown>[] = []
    window.WorkStepAndroid = { postMessage: raw => reports.push(JSON.parse(raw)) }
    // Return to foreground: reconnect starts immediately (0ms backoff) and stays silent when fast.
    visState = 'visible'
    let sawModalDuringFastResume = false
    const observer = new window.MutationObserver(() => {
      if (document.querySelector('.webrtc-reconnect-dialog[open]')) sawModalDuringFastResume = true
    })
    observer.observe(document.body, { childList: true, subtree: true, attributes: true })
    const resumedAt = Date.now()
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
      window.dispatchEvent(new Event('workstep:resume'))
      window.dispatchEvent(new Event('online'))
      for (let i = 0; i < 20 && pairCount < 2; i++) {
        await new Promise(r => setTimeout(r, 15))
      }
      await new Promise(r => setTimeout(r, 30))
    })
    observer.disconnect()
    delete window.WorkStepAndroid
    assert.equal(reports.filter(r => r.type === 'p2p-state' && r.connected && r.mode === 'webrtc').length, 1)
    assert.equal(pairCount, 2, 'returning to foreground must reconnect immediately')
    assert.ok(Date.now() - resumedAt < 500, 'foreground resume must skip 1s backoff delay')
    assert.equal(Boolean(document.querySelector('[data-webrtc-connected="true"]')), true)
    assert.equal(sawModalDuringFastResume, false, 'fast foreground resume reconnect should not flash blocking modal')
  } finally {
    if (origVisibility) Object.defineProperty(document, 'visibilityState', origVisibility)
    else Reflect.deleteProperty(document, 'visibilityState')
    await act(async () => root.unmount())
    useWebRtcConnectionStore.setState({ connected: false, reconnecting: false, latencyMs: null, deviceName: '' })
    globalThis.fetch = originalFetch
    globalThis.RTCPeerConnection = originalRtc
    globalThis.WebSocket = originalWs
    await window.happyDOM.close()
  }
})

test('connectWebRtcDirect defers ICE disconnected teardown while hidden and allows post-resume recovery', async () => {
  const { connectWebRtcDirect, ICE_DISCONNECT_GRACE_MS, ICE_RESUME_GRACE_MS } = await import('../src/webrtc/peerClient')
  assert.equal(ICE_DISCONNECT_GRACE_MS, 8000)
  assert.ok(ICE_RESUME_GRACE_MS >= 3000)

  const { window, document } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-ice-bg/')
  const originalFetch = globalThis.fetch
  const originalRtc = globalThis.RTCPeerConnection
  const originalWs = globalThis.WebSocket
  const originalSetTimeout = window.setTimeout
  const originalClearTimeout = window.clearTimeout
  const origVisibility = Object.getOwnPropertyDescriptor(document, 'visibilityState')
  let visState: DocumentVisibilityState = 'visible'
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visState })

  const timers = new Map<number, { fn: () => void; ms: number }>()
  let nextTimerId = 1000
  window.setTimeout = ((fn: () => void, ms = 0) => {
    if (ms === ICE_DISCONNECT_GRACE_MS || ms === ICE_RESUME_GRACE_MS) {
      const id = ++nextTimerId
      timers.set(id, { fn, ms })
      return id
    }
    return originalSetTimeout(fn, ms)
  }) as typeof window.setTimeout
  window.clearTimeout = ((id?: number) => {
    if (id !== undefined && timers.delete(id)) return
    originalClearTimeout(id)
  }) as typeof window.clearTimeout

  let createdPc!: FakePeerConnection
  class FakeChannel {
    readyState: RTCDataChannelState = 'connecting'
    binaryType: BinaryType = 'arraybuffer'
    onopen: ((ev: Event) => unknown) | null = null
    onclose: ((ev: Event) => unknown) | null = null
    onerror: ((ev: RTCErrorEvent) => unknown) | null = null
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    send(data: string | ArrayBuffer | ArrayBufferView): void {
      if (typeof data !== 'string') return
      const frame = JSON.parse(data) as Record<string, unknown>
      if (frame.type === 'p2p.auth') {
        queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ type: 'p2p.ready' }) } as MessageEvent))
      }
    }
    close(): void {
      if (this.readyState === 'closed') return
      this.readyState = 'closed'
      this.onclose?.(new Event('close'))
    }
  }
  class FakePeerConnection {
    iceGatheringState: RTCIceGatheringState = 'complete'
    iceConnectionState: RTCIceConnectionState = 'new'
    localDescription: RTCSessionDescription | null = null
    onicecandidate: ((ev: RTCPeerConnectionIceEvent) => unknown) | null = null
    oniceconnectionstatechange: (() => unknown) | null = null
    channel: FakeChannel | null = null
    constructor() { createdPc = this }
    addEventListener(): void {}
    removeEventListener(): void {}
    createDataChannel(): RTCDataChannel {
      this.channel = new FakeChannel()
      return this.channel as unknown as RTCDataChannel
    }
    async createOffer(): Promise<RTCSessionDescriptionInit> {
      return { type: 'offer', sdp: 'v=0\r\na=candidate:1 1 udp 1 192.168.1.5 50000 typ host\r\n' }
    }
    async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
      this.localDescription = desc as RTCSessionDescription
    }
    async setRemoteDescription(): Promise<void> {
      this.iceConnectionState = 'connected'
      queueMicrotask(() => {
        if (this.channel) {
          this.channel.readyState = 'open'
          this.channel.onopen?.(new Event('open'))
        }
      })
    }
    async addIceCandidate(): Promise<void> {}
    async getStats(): Promise<RTCStatsReport> {
      return new Map<string, Record<string, unknown>>([
        ['tp', { type: 'transport', selectedCandidatePairId: 'pair-1' }],
        ['pair-1', { type: 'candidate-pair', state: 'succeeded', nominated: true, localCandidateId: 'l1', remoteCandidateId: 'r1', currentRoundTripTime: 0.005 }],
        ['l1', { type: 'local-candidate', candidateType: 'host', address: '192.168.1.5' }],
        ['r1', { type: 'remote-candidate', candidateType: 'host', address: '192.168.1.9' }],
      ]) as unknown as RTCStatsReport
    }
    close(): void { this.iceConnectionState = 'closed' }
  }
  class FakeWebSocket {
    static OPEN = 1
    readyState = 1
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    onerror: (() => unknown) | null = null
    onclose: (() => unknown) | null = null
    constructor() {
      queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ type: 'client_ready' }) } as MessageEvent))
    }
    send(raw: string): void {
      const msg = JSON.parse(raw) as Record<string, unknown>
      if (msg.type === 'offer') {
        queueMicrotask(() => this.onmessage?.({
          data: JSON.stringify({ type: 'answer', sdp: 'v=0\r\na=candidate:1 1 udp 1 192.168.1.9 40000 typ host\r\n' }),
        } as MessageEvent))
      }
    }
    close(): void { this.readyState = 3 }
  }

  globalThis.RTCPeerConnection = FakePeerConnection as unknown as typeof RTCPeerConnection
  globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    if (url.startsWith('/api/webrtc/config?')) {
      return new Response(JSON.stringify({
        online: true, device_id: 'dev-ice-bg', device_name: 'Office Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'], direct_only: true, pair_key_salt: 'test-salt',
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response(JSON.stringify({
      session_id: 'sess-1', session_token: 'tok-1', p2p_ticket: 'ticket-1',
      device_name: 'Office Mac', stun_urls: ['stun:stun.cloudflare.com:3478'],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }) as typeof fetch

  let handle: Awaited<ReturnType<typeof connectWebRtcDirect>> | undefined
  try {
    handle = await connectWebRtcDirect({
      deviceId: 'dev-ice-bg',
      pairKey: 'local-secret-1234567890-abcdef',
    })
    assert.equal(handle.transport.isOpen, true)

    // Go hidden, ICE flips disconnected, 8s grace timer expires while hidden.
    visState = 'hidden'
    document.dispatchEvent(new Event('visibilitychange'))
    createdPc.iceConnectionState = 'disconnected'
    createdPc.oniceconnectionstatechange?.()
    assert.equal(timers.size, 1)
    const [firstId, firstTimer] = Array.from(timers.entries())[0]
    timers.delete(firstId)
    firstTimer.fn()
    assert.equal(handle.transport.isOpen, true, 'must not kill ICE while page is hidden')

    // Return to foreground: fresh resume grace timer is armed; ICE recovers -> stays open.
    visState = 'visible'
    document.dispatchEvent(new Event('visibilitychange'))
    assert.equal(timers.size, 1, 'should arm post-resume ICE recovery grace timer')
    createdPc.iceConnectionState = 'connected'
    createdPc.oniceconnectionstatechange?.()
    assert.equal(timers.size, 0, 'ICE recovery must cancel grace timer')
    assert.equal(handle.transport.isOpen, true)
  } finally {
    handle?.close()
    window.setTimeout = originalSetTimeout
    window.clearTimeout = originalClearTimeout
    if (origVisibility) Object.defineProperty(document, 'visibilityState', origVisibility)
    else Reflect.deleteProperty(document, 'visibilityState')
    globalThis.fetch = originalFetch
    globalThis.RTCPeerConnection = originalRtc
    globalThis.WebSocket = originalWs
    await window.happyDOM.close()
  }
})
