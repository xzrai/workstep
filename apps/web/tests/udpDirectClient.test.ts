import './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import { installDomEnvironment } from './helpers/domEnv'
import {
  hasNativeUdpDirect,
  loadDirectMode,
  saveDirectMode,
  type NativeUdpDirectBridge,
} from '../src/webrtc/directMode'
import { connectUdpMultiDirect, deriveUdpDirectSecretHex } from '../src/webrtc/udpDirectClient'
import { connectP2pDirect, detectCellularNetwork } from '../src/webrtc/directConnector'
import { ConnectionDiagnostics, WebRtcConnectionError, type ConnectionSnapshot } from '../src/webrtc/connectionDiagnostics'
import { connectionDiagnosticReport } from '../src/webrtc/diagnosticPresentation'
import type { WebRtcConnectionHandle } from '../src/webrtc/peerClient'

test('directMode persists per-device mode and falls back when native UDP bridge is absent', async () => {
  const { window } = installDomEnvironment()
  try {
    assert.equal(hasNativeUdpDirect(), false)
    assert.equal(loadDirectMode('dev-1'), 'auto')
    saveDirectMode('dev-1', 'ipv6')
    assert.equal(loadDirectMode('dev-1'), 'ipv6')
    saveDirectMode('dev-1', 'udp-multi')
    // Without native bridge, loading udp-multi safely falls back to auto.
    assert.equal(loadDirectMode('dev-1'), 'auto')

    window.WorkStepUdpDirect = { postMessage() {}, onmessage: null }
    assert.equal(hasNativeUdpDirect(), true)
    assert.equal(loadDirectMode('dev-1'), 'udp-multi')
  } finally {
    delete window.WorkStepUdpDirect
    await window.happyDOM.close()
  }
})

test('connectUdpMultiDirect authenticates over WorkStepUdpDirect and proxies ping + binary frames', async () => {
  const { window } = installDomEnvironment()
  const origFetch = globalThis.fetch
  const origWebSocket = globalThis.WebSocket
  const pairKey = 'K'.repeat(32)
  const ticket = 'ticket-udp-direct-1'

  try {
    const expectedSecret = await deriveUdpDirectSecretHex(pairKey, ticket)
    assert.match(expectedSecret, /^[0-9a-f]{64}$/)

    // Mock /api/webrtc/config and /api/webrtc/pair.
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/webrtc/config')) {
        return new Response(JSON.stringify({
          online: true,
          device_id: 'dev-udp',
          device_name: 'Mac Mini',
          stun_urls: ['stun:stun.cloudflare.com:3478'],
          direct_only: true,
          pair_key_salt: 'salt-1',
        }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }
      if (url.includes('/api/webrtc/pair')) {
        return new Response(JSON.stringify({
          session_id: 'sess-1',
          session_token: 'tok-1',
          p2p_ticket: ticket,
          device_name: 'Mac Mini',
          stun_urls: ['stun:stun.cloudflare.com:3478'],
        }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }
      throw new Error(`Unexpected fetch: ${url}`)
    }) as typeof fetch

    const wsSent: Record<string, unknown>[] = []
    class FakeWebSocket {
      static readonly OPEN = 1
      readyState = 1
      onopen: (() => void) | null = null
      onmessage: ((ev: { data: string }) => void) | null = null
      onerror: (() => void) | null = null
      onclose: (() => void) | null = null
      closed = false
      constructor(_url: string) {
        queueMicrotask(() => {
          this.onopen?.()
          this.onmessage?.({ data: JSON.stringify({ type: 'client_ready' }) })
        })
      }
      send(raw: string) {
        const msg = JSON.parse(raw) as Record<string, unknown>
        wsSent.push(msg)
        if (msg.type === 'offer') {
          queueMicrotask(() => {
            this.onmessage?.({
              data: JSON.stringify({
                type: 'answer',
                sdp: msg.sdp,
                udp_direct_version: 1,
                udp_direct: { host: '198.51.100.20', port: 56134 },
              }),
            })
          })
        }
      }
      close() {
        this.closed = true
      }
    }
    globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket

    const nativeSent: (string | ArrayBuffer)[] = []
    const native: NativeUdpDirectBridge = {
      onmessage: null,
      postMessage(msg: string | ArrayBuffer) {
        nativeSent.push(msg)
        if (typeof msg !== 'string') return
        if (msg.startsWith('T')) {
          const payload = JSON.parse(msg.slice(1)) as Record<string, unknown>
          if (payload.type === 'p2p.auth') {
            assert.equal(payload.ticket, ticket)
            assert.equal(payload.pair_key, pairKey)
            queueMicrotask(() => {
              native.onmessage?.({
                data: 'T' + JSON.stringify({
                  type: 'p2p.ready',
                  device_id: 'dev-udp',
                  candidate_info: { transport: 'udp-multi', local_type: 'udp-multi', remote_type: 'udp-multi' },
                }),
              })
            })
          } else if (payload.type === 'p2p.ping') {
            queueMicrotask(() => {
              native.onmessage?.({
                data: 'T' + JSON.stringify({ type: 'p2p.pong', nonce: payload.nonce }),
              })
            })
          }
          return
        }
        const cmd = JSON.parse(msg) as Record<string, unknown>
        if (cmd.cmd === 'prepare') {
          assert.equal(cmd.secret, expectedSecret)
          queueMicrotask(() => {
            native.onmessage?.({
              data: 'C' + JSON.stringify({
                event: 'prepared',
                host: '198.51.100.21',
                port: 25884,
                candidatePorts: [25884, 25910],
              }),
            })
          })
        } else if (cmd.cmd === 'connect') {
          assert.equal(cmd.host, '198.51.100.20')
          assert.equal(cmd.port, 56134)
          queueMicrotask(() => {
            native.onmessage?.({
              data: 'C' + JSON.stringify({
                event: 'open',
                peer: '198.51.100.20:56134',
                localEndpoint: '198.51.100.21:25884',
                rttMs: 19,
              }),
            })
          })
        }
      },
    }
    window.WorkStepUdpDirect = native

    const stages: string[] = []
    const snapshots: ConnectionSnapshot[] = []
    const handle = await connectUdpMultiDirect({
      deviceId: 'dev-udp',
      pairKey,
      onStage: stage => stages.push(stage),
      onDiagnostics: snapshot => snapshots.push(snapshot),
    })

    assert.equal(snapshots.at(-1)?.channelState, 'open')
    assert.equal(snapshots.at(-1)?.transportMode, 'udp-multi')
    assert.equal(snapshots.at(-1)?.stage, 'authentication')
    assert.equal(JSON.stringify(snapshots).includes('tok-1'), false)
    assert.equal(handle.deviceId, 'dev-udp')
    assert.equal(handle.deviceName, 'Mac Mini')
    assert.equal(handle.transportMode, 'udp-multi')
    assert.equal(handle.peerConnection, null)
    assert.equal(handle.candidateInfo.localType, 'udp-multi')
    assert.equal(handle.candidateInfo.rttMs, 19)
    assert.ok(stages.includes('configuration'))
    assert.ok(stages.includes('ice'))
    assert.ok(stages.includes('authentication'))

    // Offer carried udp_direct payload and non-empty SDP.
    const offer = wsSent.find(item => item.type === 'offer')!
    assert.equal((offer.udp_direct as Record<string, unknown>).version, 1)
    assert.equal((offer.udp_direct as Record<string, unknown>).port, 25884)

    // Verify live ping over the wrapped DataChannelLike transport.
    const rtt = await handle.transport.ping(2000)
    assert.ok(Number.isFinite(rtt) && rtt >= 0)

    handle.close()
    const reason = await handle.waitClosed
    assert.equal(reason, 'user_closed')
    assert.ok(nativeSent.some(m => typeof m === 'string' && m.includes('"cmd":"close"')))
  } finally {
    globalThis.fetch = origFetch
    globalThis.WebSocket = origWebSocket
    delete window.WorkStepUdpDirect
    await window.happyDOM.close()
  }
})

test('connectP2pDirect dispatches modes and falls back from WebRTC ICE failure to udp-multi in auto mode', async () => {
  const { window } = installDomEnvironment()
  try {
    const fakeHandle = (transportMode: 'webrtc' | 'udp-multi') => ({
      deviceId: 'dev-1',
      deviceName: 'Mac',
      transportMode,
      candidateInfo: { localType: transportMode, remoteType: transportMode, rttMs: 20 },
      transport: { isOpen: true, close() {} },
      peerConnection: null,
      close() {},
      waitClosed: Promise.resolve('closed'),
    }) as unknown as WebRtcConnectionHandle

    const calls: string[] = []
    // 1. Explicit ipv6 & lan route to connectWebRtcDirect with proper args.
    await connectP2pDirect({
      mode: 'ipv6',
      deviceId: 'dev-1',
      pairKey: 'K'.repeat(32),
      connectWebRtc: async opts => { calls.push(`webrtc:${opts.addressFamily}:${opts.testPath || ''}`); return fakeHandle('webrtc') },
      connectUdpMulti: async () => { calls.push('udp-multi'); return fakeHandle('udp-multi') },
    })
    await connectP2pDirect({
      mode: 'lan',
      deviceId: 'dev-1',
      pairKey: 'K'.repeat(32),
      connectWebRtc: async opts => { calls.push(`webrtc:${opts.addressFamily}:${opts.testPath || ''}`); return fakeHandle('webrtc') },
      connectUdpMulti: async () => { calls.push('udp-multi'); return fakeHandle('udp-multi') },
    })
    assert.deepEqual(calls, ['webrtc:ipv6:', 'webrtc:ipv4:lan'])

    // 2. Auto mode on Wi-Fi: fast WebRTC win never launches udp-multi.
    window.WorkStepUdpDirect = { postMessage() {}, onmessage: null }
    calls.length = 0
    const fastWebRtc = await connectP2pDirect({
      mode: 'auto',
      deviceId: 'dev-1',
      pairKey: 'K'.repeat(32),
      cellularOverride: false,
      staggerMs: 60,
      connectWebRtc: async () => { calls.push('webrtc'); return fakeHandle('webrtc') },
      connectUdpMulti: async () => { calls.push('udp-multi'); return fakeHandle('udp-multi') },
    })
    assert.equal(fastWebRtc.transportMode, 'webrtc')
    assert.deepEqual(calls, ['webrtc'])

    // 3. Auto mode on Wi-Fi: stalled WebRTC triggers parallel udp-multi after staggerMs, winner aborts loser.
    calls.length = 0
    let webRtcAborted = false
    const raceWinner = await connectP2pDirect({
      mode: 'auto',
      deviceId: 'dev-1',
      pairKey: 'K'.repeat(32),
      cellularOverride: false,
      staggerMs: 20,
      connectWebRtc: opts => new Promise((_resolve, reject) => {
        calls.push('webrtc')
        opts.signal?.addEventListener('abort', () => { webRtcAborted = true; reject(new DOMException('Aborted', 'AbortError')) }, { once: true })
      }),
      connectUdpMulti: async () => {
        calls.push('udp-multi')
        return fakeHandle('udp-multi')
      },
    })
    assert.equal(raceWinner.transportMode, 'udp-multi')
    assert.equal(webRtcAborted, true)
    assert.deepEqual(calls, ['webrtc', 'udp-multi'])

    // 4. Auto mode on cellular: launches udp-multi FIRST and races WebRTC in parallel, fastest wins and aborts loser.
    calls.length = 0
    let cellularWebRtcAborted = false
    const cellularRes = await connectP2pDirect({
      mode: 'auto',
      deviceId: 'dev-1',
      pairKey: 'K'.repeat(32),
      cellularOverride: true,
      connectWebRtc: opts => new Promise((_resolve, reject) => {
        calls.push('webrtc')
        opts.signal?.addEventListener('abort', () => { cellularWebRtcAborted = true; reject(new DOMException('Aborted', 'AbortError')) }, { once: true })
      }),
      connectUdpMulti: async () => {
        calls.push('udp-multi')
        return fakeHandle('udp-multi')
      },
    })
    assert.equal(cellularRes.transportMode, 'udp-multi')
    assert.equal(cellularWebRtcAborted, true)
    assert.deepEqual(calls, ['udp-multi', 'webrtc'])

    // 5. Auto mode does NOT fall back when pair key / auth fails.
    calls.length = 0
    await assert.rejects(
      () => connectP2pDirect({
        mode: 'auto',
        deviceId: 'dev-1',
        pairKey: 'K'.repeat(32),
        cellularOverride: false,
        staggerMs: 80,
        connectWebRtc: async () => {
          calls.push('webrtc')
          throw new Error('Pairing failed (403)')
        },
        connectUdpMulti: async () => {
          calls.push('udp-multi')
          return fakeHandle('udp-multi')
        },
      }),
      /Pairing failed/,
    )
    assert.deepEqual(calls, ['webrtc'])
  } finally {
    delete window.WorkStepUdpDirect
    await window.happyDOM.close()
  }
})

test('auto failure report preserves both transport errors and their stages', async () => {
  const { window } = installDomEnvironment()
  const pairKey = 'K'.repeat(32)
  const snapshot = new ConnectionDiagnostics('wss://gateway.example/ws').snapshot()
  window.WorkStepUdpDirect = { postMessage() {}, onmessage: null }
  try {
    await assert.rejects(() => connectP2pDirect({
      deviceId: 'dev-1', pairKey, staggerMs: 0, cellularOverride: false,
      connectWebRtc: async () => { throw new WebRtcConnectionError('WebRTC timed out', { ...snapshot, stage: 'ice' }) },
      connectUdpMulti: async () => { throw new WebRtcConnectionError('UDP mapping failed ' + pairKey, { ...snapshot, stage: 'exchange', transportMode: 'udp-multi' }) },
    }), error => {
      assert.ok(error instanceof WebRtcConnectionError)
      assert.equal(error.message, 'WebRTC timed out')
      const report = JSON.parse(connectionDiagnosticReport({
        deviceId: 'dev-1', pairKey, mode: 'auto', error: error.message, snapshot: error.diagnostics, timings: [],
      }))
      assert.deepEqual(report.diagnostics.attempts, {
        webrtc: { error: 'WebRTC timed out', stage: 'ice' },
        'udp-multi': { error: 'UDP mapping failed [redacted]', stage: 'exchange' },
      })
      return true
    })
  } finally {
    await window.happyDOM.close()
  }
})

test('detectCellularNetwork falls back to Android WorkStepUdpDirect native network query when navigator.connection is unknown', async () => {
  const { window } = installDomEnvironment()
  try {
    const native: NativeUdpDirectBridge = {
      onmessage: null,
      postMessage(msg) {
        if (typeof msg === 'string' && JSON.parse(msg).cmd === 'network') {
          queueMicrotask(() => {
            native.onmessage?.({ data: 'C' + JSON.stringify({ event: 'network', transport: 'cellular' }) })
          })
        }
      },
    }
    window.WorkStepUdpDirect = native
    assert.equal(await detectCellularNetwork(), true)
    assert.equal(native.onmessage, null)
  } finally {
    delete window.WorkStepUdpDirect
    await window.happyDOM.close()
  }
})

test('connectP2pDirect remembers winning path per device and network to eliminate Wi-Fi stagger on reconnect', async () => {
  const { window } = installDomEnvironment()
  const { clearDirectWinner, loadDirectWinner } = await import('../src/webrtc/directConnector')
  clearDirectWinner()
  try {
    window.WorkStepUdpDirect = { postMessage() {}, onmessage: null }
    const fakeHandle = (transportMode: 'webrtc' | 'udp-multi') => ({
      deviceId: 'dev-mem-1',
      deviceName: 'Mac',
      transportMode,
      candidateInfo: { localType: transportMode, remoteType: transportMode, rttMs: 18 },
      transport: { isOpen: true, close() {} },
      peerConnection: null,
      close() {},
      waitClosed: Promise.resolve('closed'),
    }) as unknown as WebRtcConnectionHandle

    // 1. First Wi-Fi connection where udp-multi wins after short explicit stagger.
    const first = await connectP2pDirect({
      mode: 'auto',
      deviceId: 'dev-mem-1',
      pairKey: 'K'.repeat(32),
      cellularOverride: false,
      staggerMs: 15,
      connectWebRtc: opts => new Promise((_resolve, reject) => {
        opts.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
      }),
      connectUdpMulti: async () => fakeHandle('udp-multi'),
    })
    assert.equal(first.transportMode, 'udp-multi')
    assert.equal(loadDirectWinner('dev-mem-1', false), 'udp-multi')
    assert.equal(loadDirectWinner('dev-mem-1', true), null)

    // 2. Reconnect on Wi-Fi WITHOUT explicit staggerMs must launch udp-multi immediately (no 1200ms wait!).
    const startedAt = Date.now()
    const calls: string[] = []
    const second = await connectP2pDirect({
      mode: 'auto',
      deviceId: 'dev-mem-1',
      pairKey: 'K'.repeat(32),
      cellularOverride: false,
      connectWebRtc: opts => new Promise((_resolve, reject) => {
        calls.push('webrtc')
        opts.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
      }),
      connectUdpMulti: async () => {
        calls.push('udp-multi')
        return fakeHandle('udp-multi')
      },
    })
    assert.equal(second.transportMode, 'udp-multi')
    assert.deepEqual(calls, ['udp-multi', 'webrtc'])
    assert.ok(Date.now() - startedAt < 400, 'remembered udp-multi winner must skip 1200ms Wi-Fi stagger')

    // 3. If WebRTC wins later on Wi-Fi, remembered winner updates back to webrtc.
    calls.length = 0
    const third = await connectP2pDirect({
      mode: 'auto',
      deviceId: 'dev-mem-1',
      pairKey: 'K'.repeat(32),
      cellularOverride: false,
      connectWebRtc: async () => { calls.push('webrtc'); return fakeHandle('webrtc') },
      connectUdpMulti: opts => new Promise((_resolve, reject) => {
        calls.push('udp-multi')
        opts.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
      }),
    })
    assert.equal(third.transportMode, 'webrtc')
    assert.equal(loadDirectWinner('dev-mem-1', false), 'webrtc')

    // 4. Subsequent Wi-Fi connect starts WebRTC first and does not eagerly launch udp-multi.
    calls.length = 0
    const fourth = await connectP2pDirect({
      mode: 'auto',
      deviceId: 'dev-mem-1',
      pairKey: 'K'.repeat(32),
      cellularOverride: false,
      connectWebRtc: async () => { calls.push('webrtc'); return fakeHandle('webrtc') },
      connectUdpMulti: async () => { calls.push('udp-multi'); return fakeHandle('udp-multi') },
    })
    assert.equal(fourth.transportMode, 'webrtc')
    assert.deepEqual(calls, ['webrtc'])
  } finally {
    clearDirectWinner()
    delete window.WorkStepUdpDirect
    await window.happyDOM.close()
  }
})

test('fetchWebRtcDeviceConfig caches device config for fast reconnects and invalidates cleanly on rotated salt 403', async () => {
  const { window } = installDomEnvironment()
  const {
    fetchWebRtcDeviceConfig,
    invalidateWebRtcDeviceConfigCache,
    pairWebRtcDevice,
  } = await import('../src/webrtc/peerClient')
  const origFetch = globalThis.fetch
  invalidateWebRtcDeviceConfigCache()

  let configFetches = 0
  let currentSalt = 'salt-v1'
  let pairAttempts = 0
  const pairKey = 'K'.repeat(32)

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/webrtc/config?')) {
      configFetches += 1
      return new Response(JSON.stringify({
        online: true,
        device_id: 'dev-cache-1',
        device_name: 'Office Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
        direct_only: true,
        pair_key_salt: currentSalt,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    if (url === '/api/webrtc/pair') {
      pairAttempts += 1
      const body = JSON.parse(String(init?.body || '{}')) as { pair_proof?: string }
      const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(`${currentSalt}:${pairKey}`))
      const expectedProof = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('')
      if (body.pair_proof !== expectedProof) {
        return new Response(JSON.stringify({ detail: 'Invalid pairing key' }), { status: 403 })
      }
      return new Response(JSON.stringify({
        session_id: `sess-${pairAttempts}`,
        session_token: `tok-${pairAttempts}`,
        p2p_ticket: `ticket-${pairAttempts}`,
        device_name: 'Office Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    throw new Error(`Unexpected fetch: ${url}`)
  }) as typeof fetch

  try {
    // 1. First cached pair fetches config once and caches it.
    const first = await pairWebRtcDevice({ deviceId: 'dev-cache-1', pairKey })
    assert.equal(first.session_id, 'sess-1')
    assert.equal(configFetches, 1)

    // 2. Second reconnect hits cache -> zero extra /api/webrtc/config RTT!
    const second = await pairWebRtcDevice({ deviceId: 'dev-cache-1', pairKey })
    assert.equal(second.session_id, 'sess-2')
    assert.equal(configFetches, 1)

    // 3. Direct fetchWebRtcDeviceConfig without useCache always hits network.
    await fetchWebRtcDeviceConfig('dev-cache-1')
    assert.equal(configFetches, 2)

    // 4. If server rotates pair_key_salt while cached, 403 invalidates cache, refreshes config once, and succeeds.
    currentSalt = 'salt-v2'
    const third = await pairWebRtcDevice({ deviceId: 'dev-cache-1', pairKey })
    assert.equal(third.session_id, 'sess-4')
    assert.equal(configFetches, 3)
  } finally {
    invalidateWebRtcDeviceConfigCache()
    globalThis.fetch = origFetch
    await window.happyDOM.close()
  }
})

test('pairWebRtcDevice persists device config in localStorage across cold reloads and refreshes on 403 salt rotation', async () => {
  const { window } = installDomEnvironment()
  const {
    invalidateWebRtcDeviceConfigCache,
    pairWebRtcDevice,
  } = await import('../src/webrtc/peerClient')
  const origFetch = globalThis.fetch
  invalidateWebRtcDeviceConfigCache()

  let configFetches = 0
  let currentSalt = 'salt-persisted-v1'
  const pairKey = 'P'.repeat(32)
  const deviceId = 'dev-persist-1'
  const storageKey = `workstep-p2p-config:${deviceId}`

  // Pre-seed localStorage as if a previous page session had cached the config (in-memory Map is empty).
  window.localStorage.setItem(storageKey, JSON.stringify({
    cachedAt: Date.now(),
    config: {
      online: true,
      device_id: deviceId,
      device_name: 'Persisted Mac',
      stun_urls: ['stun:stun.cloudflare.com:3478'],
      direct_only: true,
      pair_key_salt: currentSalt,
    },
  }))

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/webrtc/config?')) {
      configFetches += 1
      return new Response(JSON.stringify({
        online: true,
        device_id: deviceId,
        device_name: 'Persisted Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
        direct_only: true,
        pair_key_salt: currentSalt,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    if (url === '/api/webrtc/pair') {
      const body = JSON.parse(String(init?.body || '{}')) as { pair_proof?: string }
      const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(`${currentSalt}:${pairKey}`))
      const expectedProof = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('')
      if (body.pair_proof !== expectedProof) {
        return new Response(JSON.stringify({ detail: 'Invalid pairing key' }), { status: 403 })
      }
      return new Response(JSON.stringify({
        session_id: `sess-${currentSalt}`,
        session_token: `tok-${currentSalt}`,
        p2p_ticket: `ticket-${currentSalt}`,
        device_name: 'Persisted Mac',
        stun_urls: ['stun:stun.cloudflare.com:3478'],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    throw new Error(`Unexpected fetch: ${url}`)
  }) as typeof fetch

  try {
    // 1. Cold start reads persisted localStorage config -> zero /api/webrtc/config RTT!
    const first = await pairWebRtcDevice({ deviceId, pairKey })
    assert.equal(first.session_id, 'sess-salt-persisted-v1')
    assert.equal(configFetches, 0)

    // 2. When daemon rotates salt, 403 invalidates persisted cache, fetches new config once, and updates localStorage.
    currentSalt = 'salt-persisted-v2'
    const second = await pairWebRtcDevice({ deviceId, pairKey })
    assert.equal(second.session_id, 'sess-salt-persisted-v2')
    assert.equal(configFetches, 1)
    const saved = JSON.parse(window.localStorage.getItem(storageKey) || 'null') as { config?: { pair_key_salt?: string } } | null
    assert.equal(saved?.config?.pair_key_salt, 'salt-persisted-v2')

    // 3. Explicit invalidation removes localStorage entry too.
    invalidateWebRtcDeviceConfigCache(deviceId)
    assert.equal(window.localStorage.getItem(storageKey), null)
  } finally {
    invalidateWebRtcDeviceConfigCache()
    globalThis.fetch = origFetch
    await window.happyDOM.close()
  }
})
