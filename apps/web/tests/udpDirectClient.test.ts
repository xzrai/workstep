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
import type { ConnectionSnapshot } from '../src/webrtc/connectionDiagnostics'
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
                udp_direct: { host: '183.34.161.16', port: 56134 },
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
                host: '112.96.56.239',
                port: 25884,
                candidatePorts: [25884, 25910],
              }),
            })
          })
        } else if (cmd.cmd === 'connect') {
          assert.equal(cmd.host, '183.34.161.16')
          assert.equal(cmd.port, 56134)
          queueMicrotask(() => {
            native.onmessage?.({
              data: 'C' + JSON.stringify({
                event: 'open',
                peer: '183.34.161.16:56134',
                localEndpoint: '112.96.56.239:25884',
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
