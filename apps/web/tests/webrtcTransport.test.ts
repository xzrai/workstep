import assert from 'node:assert/strict'
import test from 'node:test'
import { gzipSync } from 'node:zlib'

import {
  decodeBinaryFrame,
  encodeBinaryFrame,
  normalizeDaemonPath,
  shouldProxyWebRtcHttp,
  WebRtcBinaryKind,
  WebRtcTransportClient,
  verifyNonRelayCandidatePair,
  type DataChannelLike,
} from '../src/webrtc/transportAdapter'
import { isWebRtcRemoteBrowser, webrtcDeviceIdFromPath, webrtcWorkspacePath } from '../src/webrtc/webrtcLocation'

function installWindowLocation(url: string, fn: () => void | Promise<void>) {
  const parsed = new URL(url)
  const existing = Object.getOwnPropertyDescriptor(globalThis, 'window')
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      location: {
        href: parsed.href,
        origin: parsed.origin,
        protocol: parsed.protocol,
        host: parsed.host,
        hostname: parsed.hostname,
        port: parsed.port,
        pathname: parsed.pathname,
        search: parsed.search,
        hash: parsed.hash,
      },
    },
  })
  return Promise.resolve(fn()).finally(() => {
    if (existing) Object.defineProperty(globalThis, 'window', existing)
    else Reflect.deleteProperty(globalThis, 'window')
  })
}

class MockDataChannel implements DataChannelLike {
  readyState: RTCDataChannelState = 'open'
  bufferedAmount = 0
  binaryType: BinaryType = 'arraybuffer'
  onopen: ((ev: Event) => unknown) | null = null
  onclose: ((ev: Event) => unknown) | null = null
  onerror: ((ev: RTCErrorEvent) => unknown) | null = null
  onmessage: ((ev: MessageEvent) => unknown) | null = null
  sentTexts: string[] = []
  sentBytes: Uint8Array[] = []
  onSend?: (data: string | Uint8Array) => void

  send(data: string | ArrayBuffer | ArrayBufferView): void {
    if (typeof data === 'string') {
      this.sentTexts.push(data)
      this.onSend?.(data)
      return
    }
    const view = data instanceof ArrayBuffer
      ? new Uint8Array(data)
      : new Uint8Array(data.buffer, data.byteOffset, data.byteLength)
    const copy = new Uint8Array(view)
    this.sentBytes.push(copy)
    this.onSend?.(copy)
  }

  emitMessage(data: string | Uint8Array): void {
    const payload = typeof data === 'string'
      ? data
      : data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength)
    this.onmessage?.({ data: payload } as MessageEvent)
  }

  close(): void {
    this.readyState = 'closed'
    this.onclose?.(new Event('close'))
  }
}

test('large HTTP uploads wait for the channel buffer and honor cancellation', async () => {
  const channel = new MockDataChannel()
  const transport = new WebRtcTransportClient(channel)
  channel.onSend = (item) => {
    if (typeof item !== 'string') channel.bufferedAmount += item.byteLength
  }
  const controller = new AbortController()
  const upload = transport.fetch('https://signal.example.com/api/upload', {
    method: 'POST', body: 'x'.repeat(2 * 1024 * 1024), signal: controller.signal,
  })
  const rejected = assert.rejects(upload, { name: 'AbortError' })
  await new Promise(resolve => setTimeout(resolve, 20))
  const queued = channel.sentBytes.length
  assert.ok(queued > 0 && queued < 32)
  channel.bufferedAmount = 0
  await new Promise(resolve => setTimeout(resolve, 30))
  assert.ok(channel.sentBytes.length > queued && channel.sentBytes.length < 64)
  controller.abort()
  await rejected
  const stopped = channel.sentBytes.length
  channel.bufferedAmount = 0
  await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(channel.sentBytes.length, stopped)
  transport.close()
})

test('upload credits bound queued data without delaying heartbeats', async () => {
  const channel = new MockDataChannel()
  const transport = new WebRtcTransportClient(channel)
  channel.onSend = (item) => {
    if (typeof item !== 'string') return
    const message = JSON.parse(item)
    if (message.type === 'p2p.auth') channel.emitMessage(JSON.stringify({ type: 'p2p.ready', upload_flow_control: true }))
    if (message.type === 'p2p.ping') channel.emitMessage(JSON.stringify({ type: 'p2p.pong', nonce: message.nonce }))
  }
  await transport.authenticate('ticket', 'secret')
  const abort = new AbortController()
  const upload = transport.fetch('/api/upload', { method: 'POST', body: 'x'.repeat(2 * 1024 * 1024), signal: abort.signal })
  const rejected = assert.rejects(upload, { name: 'AbortError' })
  try {
    await new Promise(resolve => setTimeout(resolve, 20))
    const start = channel.sentTexts.map(text => JSON.parse(text)).find(message => message.type === 'http.request')
    assert.equal(start.payload.upload_flow_control, true)
    assert.equal(channel.sentBytes.length, 0)
    channel.emitMessage(JSON.stringify({ stream_id: start.stream_id, type: 'window.update', payload: { credits: 2 } }))
    await new Promise(resolve => setTimeout(resolve, 30))
    assert.equal(channel.sentBytes.length, 2)
    assert.ok(await transport.ping() >= 0)
    assert.equal(channel.sentBytes.length, 2)
  } finally {
    abort.abort()
    await rejected
    transport.close()
  }
})

test('detects /p2p/<device_id> basename and device id', async () => {
  await installWindowLocation('https://signal.example.com/p2p/dev-123/tasks?project=p1', () => {
    assert.equal(webrtcWorkspacePath(), '/p2p/dev-123')
    assert.equal(webrtcDeviceIdFromPath(), 'dev-123')
    assert.equal(isWebRtcRemoteBrowser(), true)
  })
  await installWindowLocation('https://signal.example.com/workspace/dev-123/tasks', () => {
    assert.equal(webrtcWorkspacePath(), '')
    assert.equal(webrtcDeviceIdFromPath(), '')
    assert.equal(isWebRtcRemoteBrowser(), false)
  })
})

test('verifyNonRelayCandidatePair rejects relay candidates and accepts host/srflx/prflx', async () => {
  const makeStats = (localType: string, remoteType: string) => new Map<string, Record<string, unknown>>([
    ['tp', { type: 'transport', selectedCandidatePairId: 'pair-1' }],
    ['pair-1', {
      type: 'candidate-pair',
      state: 'succeeded',
      nominated: true,
      localCandidateId: 'loc-1',
      remoteCandidateId: 'rem-1',
      currentRoundTripTime: 0.014,
    }],
    ['loc-1', { type: 'local-candidate', candidateType: localType }],
    ['rem-1', { type: 'remote-candidate', candidateType: remoteType }],
  ])

  const direct = verifyNonRelayCandidatePair(makeStats('host', 'srflx') as unknown as RTCStatsReport)
  assert.deepEqual(direct, { localType: 'host', remoteType: 'srflx', rttMs: 14 })

  const inspected = makeStats('host', 'prflx')
  inspected.get('loc-1')!.address = 'private.local'
  inspected.get('rem-1')!.address = '192.168.1.4'
  assert.equal(verifyNonRelayCandidatePair(inspected as unknown as RTCStatsReport, 'lan').testedPath, 'lan')
  delete inspected.get('loc-1')!.address
  assert.equal(verifyNonRelayCandidatePair(inspected as unknown as RTCStatsReport, 'lan').testedPath, 'lan')
  assert.equal(verifyNonRelayCandidatePair(inspected as unknown as RTCStatsReport, 'ipv4-punch').testedPath, 'unknown')
  inspected.get('rem-1')!.address = '203.0.113.10'
  assert.equal(verifyNonRelayCandidatePair(inspected as unknown as RTCStatsReport, 'ipv4-punch').testedPath, 'ipv4-punch')

  assert.throws(
    () => verifyNonRelayCandidatePair(makeStats('host', 'relay') as unknown as RTCStatsReport),
    /relay/i,
  )
  assert.throws(
    () => verifyNonRelayCandidatePair(makeStats('relay', 'srflx') as unknown as RTCStatsReport),
    /relay/i,
  )
})

test('WebRtcTransportClient bridges streaming fetch, binary upload, abort, and WebSocket over DataChannel', async () => {
  const channel = new MockDataChannel()
  const transport = new WebRtcTransportClient(channel)
  let downloadStreamId: string | undefined

  channel.onSend = (item) => {
    if (typeof item !== 'string') {
      const decoded = decodeBinaryFrame(item)
      if (decoded.kind === WebRtcBinaryKind.httpRequestBody && decoded.final) {
        queueMicrotask(() => {
          channel.emitMessage(JSON.stringify({
            stream_id: decoded.streamId,
            type: 'http.response',
            payload: { phase: 'start', status: 200, headers: [['content-type', 'application/json']] },
          }))
          const reply = new TextEncoder().encode(JSON.stringify({ uploadedBytes: decoded.payload.byteLength }))
          channel.emitMessage(encodeBinaryFrame(WebRtcBinaryKind.httpResponseBody, decoded.streamId, reply, true))
          channel.emitMessage(JSON.stringify({
            stream_id: decoded.streamId,
            type: 'http.response',
            payload: { phase: 'end' },
          }))
        })
      }
      if (decoded.kind === WebRtcBinaryKind.websocketDataText) {
        const msg = new TextDecoder().decode(decoded.payload)
        queueMicrotask(() => {
          channel.emitMessage(encodeBinaryFrame(
            WebRtcBinaryKind.websocketDataText,
            decoded.streamId,
            new TextEncoder().encode(`pong:${msg}`),
            true,
          ))
        })
      }
      return
    }

    const msg = JSON.parse(item)
    if (msg.type === 'p2p.auth') {
      assert.equal(msg.pair_key, 'local-secret-1234567890-abcdef')
      assert.equal(msg.ticket, 'ticket-abc')
      channel.emitMessage(JSON.stringify({
        type: 'p2p.ready',
        version: 1,
        device_id: 'dev-1',
        candidate_info: { local_type: 'host', remote_type: 'srflx' },
      }))
      return
    }
    if (msg.type === 'http.request' && msg.payload.phase === 'start' && msg.payload.path === '/api/stream') {
      downloadStreamId = msg.stream_id
      queueMicrotask(() => {
        channel.emitMessage(JSON.stringify({
          stream_id: msg.stream_id,
          type: 'http.response',
          payload: { phase: 'start', status: 200, headers: [['content-type', 'application/octet-stream']] },
        }))
        const c1 = new Uint8Array([1, 2, 3, 4])
        const c2 = new Uint8Array([5, 6, 7, 8])
        channel.emitMessage(encodeBinaryFrame(WebRtcBinaryKind.httpResponseBody, msg.stream_id, c1, false))
        channel.emitMessage(encodeBinaryFrame(WebRtcBinaryKind.httpResponseBody, msg.stream_id, c2, true))
      })
      return
    }
    if (msg.type === 'window.update' && msg.stream_id === downloadStreamId) {
      assert.equal(msg.payload.credits, 2)
      channel.emitMessage(JSON.stringify({
        stream_id: msg.stream_id, type: 'http.response', payload: { phase: 'end' },
      }))
    }
    if (msg.type === 'websocket.open') {
      queueMicrotask(() => {
        channel.emitMessage(JSON.stringify({
          stream_id: msg.stream_id,
          type: 'websocket.open',
          payload: { accepted: true },
        }))
      })
    }
  }

  const ready = await transport.authenticate('ticket-abc', 'local-secret-1234567890-abcdef')
  assert.equal(ready.device_id, 'dev-1')

  // 1) Streaming response + window.update credit ack
  const dlRes = await transport.fetch('https://signal.example.com/api/stream')
  assert.equal(dlRes.status, 200)
  assert.equal(channel.sentTexts.some((t) => JSON.parse(t).type === 'window.update'), false)
  const dlBytes = new Uint8Array(await dlRes.arrayBuffer())
  assert.deepEqual(Array.from(dlBytes), [1, 2, 3, 4, 5, 6, 7, 8])
  assert.ok(channel.sentTexts.some((t) => JSON.parse(t).type === 'window.update'))

  // 2) Binary upload
  const upBody = new Uint8Array(1024).fill(7)
  const upRes = await transport.fetch('https://signal.example.com/api/upload', {
    method: 'POST',
    body: upBody,
  })
  assert.deepEqual(await upRes.json(), { uploadedBytes: 1024 })

  // 3) Aborted request sends cancel frame
  const controller = new AbortController()
  const abortPromise = transport.fetch('https://signal.example.com/api/hang', { signal: controller.signal })
  controller.abort()
  await assert.rejects(abortPromise, { name: 'AbortError' })
  assert.ok(channel.sentTexts.some((t) => JSON.parse(t).type === 'cancel'))

  // 4) Multiplexed WebSocket over DataChannel
  const ws = transport.createWebSocket('wss://signal.example.com/ws')
  const received: string[] = []
  await new Promise<void>((resolve) => {
    ws.onopen = () => { ws.send('hello') }
    ws.onmessage = (ev) => {
      received.push(String(ev.data))
      ws.close()
    }
    ws.onclose = () => resolve()
  })
  assert.deepEqual(received, ['pong:hello'])

  // 5) Arbitrary custom daemon path under /p2p/<device_id>/ normalizes cleanly
  await installWindowLocation('https://signal.example.com/p2p/dev-1/chat', async () => {
    let seenPath = ''
    channel.onSend = (item) => {
      if (typeof item !== 'string') return
      const msg = JSON.parse(item)
      if (msg.type === 'http.request' && msg.payload.phase === 'start') {
        seenPath = msg.payload.path
        queueMicrotask(() => {
          channel.emitMessage(JSON.stringify({
            stream_id: msg.stream_id,
            type: 'http.response',
            payload: { phase: 'start', status: 200, headers: [['content-type', 'application/json']] },
          }))
          channel.emitMessage(encodeBinaryFrame(
            WebRtcBinaryKind.httpResponseBody,
            msg.stream_id,
            new TextEncoder().encode(JSON.stringify({ ok: true })),
            true,
          ))
          channel.emitMessage(JSON.stringify({
            stream_id: msg.stream_id,
            type: 'http.response',
            payload: { phase: 'end' },
          }))
        })
      }
    }
    const customRes = await transport.fetch('/p2p/dev-1/custom-feature/v2')
    assert.deepEqual(await customRes.json(), { ok: true })
    assert.equal(seenPath, '/custom-feature/v2')
  })

  transport.close()
})

test('shouldProxyWebRtcHttp defaults to proxying arbitrary same-origin paths while keeping signaling and assets local', async () => {
  await installWindowLocation('https://signal.example.com/p2p/dev-123/chat', () => {
    assert.equal(normalizeDaemonPath('/p2p/dev-123/mcp/tools'), '/mcp/tools')
    assert.equal(normalizeDaemonPath('/p2p/dev-123'), '/')
    assert.equal(shouldProxyWebRtcHttp('/api/project/list'), true)
    assert.equal(shouldProxyWebRtcHttp('/mcp/tools'), true)
    assert.equal(shouldProxyWebRtcHttp('/custom/v2/export'), true)
    assert.equal(shouldProxyWebRtcHttp('relative-feature'), true)
    assert.equal(shouldProxyWebRtcHttp('/api/webrtc/pair'), false)
    assert.equal(shouldProxyWebRtcHttp('/p2p/dev-123/api/webrtc/config'), false)
    assert.equal(shouldProxyWebRtcHttp('/assets/web-abc.js'), false)
    assert.equal(shouldProxyWebRtcHttp('/p2p/dev-123/assets/chunk.js'), false)
    assert.equal(shouldProxyWebRtcHttp('/workspace-assets/initial-abc.js'), false)
    assert.equal(shouldProxyWebRtcHttp('/p2p/dev-123/workspace-assets/chunk.css'), false)
    assert.equal(shouldProxyWebRtcHttp('/favicon.svg'), false)
    assert.equal(shouldProxyWebRtcHttp('blob:https://signal.example.com/123'), false)
    assert.equal(shouldProxyWebRtcHttp('data:image/png;base64,AAA'), false)
    assert.equal(shouldProxyWebRtcHttp('https://other.example.com/api/project/list'), false)
  })
})

test('WebRtcTransportClient.ping measures latency on matching p2p.pong, ignores wrong nonce, and rejects on timeout or close', async () => {
  const channel = new MockDataChannel()
  const transport = new WebRtcTransportClient(channel)

  let ignorePong = false
  channel.onSend = (raw) => {
    if (typeof raw !== 'string') return
    const frame = JSON.parse(raw) as Record<string, unknown>
    if (frame.type !== 'p2p.ping' || ignorePong) return
    queueMicrotask(() => {
      // Mismatched nonce must be ignored.
      channel.emitMessage(JSON.stringify({ type: 'p2p.pong', nonce: 'wrong-nonce' }))
      channel.emitMessage(JSON.stringify({ type: 'p2p.pong', nonce: frame.nonce }))
    })
  }

  const rttMs = await transport.ping(500)
  assert.equal(typeof rttMs, 'number')
  assert.equal(rttMs >= 0, true)

  // Missing pong rejects when timeout expires.
  ignorePong = true
  await assert.rejects(() => transport.ping(25), /timed out/i)

  // Pending ping rejects immediately when DataChannel closes.
  const pendingOnClose = transport.ping(5000)
  transport.close()
  await assert.rejects(() => pendingOnClose, /closed/i)

  // Subsequent ping on closed transport rejects immediately.
  await assert.rejects(() => transport.ping(100), /not open/i)
})

test('verifyNonRelayCandidatePair detects LAN path in auto mode when testPath is omitted', () => {
  const stats = new Map<string, Record<string, unknown>>([
    ['t1', { type: 'transport', selectedCandidatePairId: 'cp1' }],
    ['cp1', { type: 'candidate-pair', state: 'succeeded', localCandidateId: 'l1', remoteCandidateId: 'r1', currentRoundTripTime: 0.004 }],
    ['l1', { type: 'local-candidate', candidateType: 'host', address: '192.168.1.20' }],
    ['r1', { type: 'remote-candidate', candidateType: 'host', address: '192.168.1.5' }],
  ]) as unknown as RTCStatsReport
  const info = verifyNonRelayCandidatePair(stats)
  assert.equal(info.testedPath, 'lan')
  assert.equal(info.rttMs, 4)
})

test('WebRtcTransportClient pipelines window.update mid-stream while reading large responses', async () => {
  const channel = new MockDataChannel()
  const transport = new WebRtcTransportClient(channel)
  let streamId = ''
  const creditUpdates: number[] = []
  channel.onSend = (raw) => {
    if (typeof raw !== 'string') return
    const msg = JSON.parse(raw) as { stream_id: string; type: string; payload: Record<string, unknown> }
    if (msg.type === 'http.request' && msg.payload.phase === 'start') {
      streamId = msg.stream_id
      queueMicrotask(() => {
        channel.emitMessage(JSON.stringify({
          stream_id: streamId,
          type: 'http.response',
          payload: { phase: 'start', status: 200, headers: [['content-type', 'application/octet-stream']] },
        }))
        // Enqueue 16 chunks immediately (simulating a full burst arriving before reader drains all of them)
        for (let i = 0; i < 16; i++) {
          channel.emitMessage(encodeBinaryFrame(WebRtcBinaryKind.httpResponseBody, streamId, new Uint8Array([i]), false))
        }
      })
      return
    }
    if (msg.type === 'window.update' && msg.stream_id === streamId) {
      creditUpdates.push(Number(msg.payload.credits))
    }
  }

  const res = await transport.fetch('https://signal.example.com/api/big')
  // Backpressure: no credits granted before consumer starts reading
  assert.deepEqual(creditUpdates, [])
  const reader = res.body!.getReader()
  // Read only 10 of 16 chunks (6 chunks still buffered): must ALREADY have pipelined a window.update!
  for (let i = 0; i < 10; i++) {
    const { done, value } = await reader.read()
    assert.equal(done, false)
    assert.equal(value![0], i)
  }
  assert.ok(creditUpdates.length >= 1, `expected proactive mid-stream window.update, got ${JSON.stringify(creditUpdates)}`)
  assert.ok(creditUpdates.reduce((a, b) => a + b, 0) >= 8)
  channel.emitMessage(JSON.stringify({ stream_id: streamId, type: 'http.response', payload: { phase: 'end' } }))
  for (let i = 10; i < 16; i++) {
    const { value } = await reader.read()
    assert.equal(value![0], i)
  }
  assert.equal((await reader.read()).done, true)
  transport.close()
})

test('installGlobalWebRtcTransport transparently retries idempotent GET on mid-flight DataChannel close without duplicating POST', async () => {
  const { installDomEnvironment } = await import('./helpers/domEnv')
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-shield/')
  const { installGlobalWebRtcTransport } = await import('../src/webrtc/transportAdapter')
  type TransportLike = Parameters<typeof installGlobalWebRtcTransport>[0]

  let getAttempts = 0
  let postAttempts = 0
  const zombieTransport = {
    isOpen: true,
    async fetch(_input: RequestInfo | URL, init?: RequestInit) {
      const method = (init?.method || 'GET').toUpperCase()
      if (method === 'POST') {
        postAttempts += 1
        zombieTransport.isOpen = false
        throw new TypeError('WebRTC DataChannel closed')
      }
      getAttempts += 1
      zombieTransport.isOpen = false
      throw new TypeError('WebRTC DataChannel closed')
    },
    createWebSocket() { throw new Error('unused') },
  } as unknown as TransportLike

  let freshGets = 0
  let freshPosts = 0
  const freshTransport = {
    isOpen: true,
    async fetch(_input: RequestInfo | URL, init?: RequestInit) {
      const method = (init?.method || 'GET').toUpperCase()
      if (method === 'POST') {
        freshPosts += 1
      } else {
        freshGets += 1
      }
      return new Response(JSON.stringify({ ok: true, method }), { status: 200 })
    },
    createWebSocket() { throw new Error('unused') },
  } as unknown as TransportLike

  let waitReadyCalls = 0
  const restore = installGlobalWebRtcTransport(zombieTransport, async () => {
    waitReadyCalls += 1
    return freshTransport
  })
  try {
    // 1. Safe GET hitting zombie channel mid-flight transparently retries once on fresh transport.
    const res = await globalThis.fetch('/api/sessions')
    assert.equal(res.status, 200)
    assert.deepEqual(await res.json(), { ok: true, method: 'GET' })
    assert.equal(getAttempts, 1)
    assert.equal(freshGets, 1)
    assert.equal(waitReadyCalls, 1)

    // 2. Non-idempotent POST that was ALREADY transmitted on an open channel must NOT be blindly re-sent.
    zombieTransport.isOpen = true
    await assert.rejects(
      () => globalThis.fetch('/api/messages', { method: 'POST', body: '{}' }),
      /WebRTC DataChannel closed/,
    )
    assert.equal(postAttempts, 1)
    assert.equal(freshPosts, 0)
  } finally {
    restore()
    await window.happyDOM.close()
  }
})

test('installGlobalWebRtcTransport awaits active resume gate and routes to reconnected transport', async () => {
  const { installDomEnvironment } = await import('./helpers/domEnv')
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-gate/')
  const { installGlobalWebRtcTransport } = await import('../src/webrtc/transportAdapter')
  type TransportLike = Parameters<typeof installGlobalWebRtcTransport>[0]

  let zombieCalls = 0
  const zombieTransport = {
    isOpen: true,
    async fetch() {
      zombieCalls += 1
      throw new TypeError('WebRTC DataChannel closed')
    },
    createWebSocket() { throw new Error('unused') },
  } as unknown as TransportLike

  const freshTransport = {
    isOpen: true,
    async fetch() {
      return new Response(JSON.stringify({ shielded: true }), { status: 200 })
    },
    createWebSocket() { throw new Error('unused') },
  } as unknown as TransportLike

  let releaseGate!: () => void
  let gate: Promise<void> | null = new Promise<void>(resolve => {
    releaseGate = resolve
  })

  const restore = installGlobalWebRtcTransport(
    zombieTransport,
    async () => freshTransport,
    () => gate,
  )
  try {
    const req = globalThis.fetch('/api/sessions', { method: 'POST', body: '{}' })
    // While gate is pending, zombie transport has not been touched yet.
    await Promise.resolve()
    assert.equal(zombieCalls, 0)
    // Gate finishes after fast resume probe detects dead channel and marks it closed.
    zombieTransport.isOpen = false
    gate = null
    releaseGate()

    const res = await req
    assert.equal(res.status, 200)
    assert.deepEqual(await res.json(), { shielded: true })
    assert.equal(zombieCalls, 0)
  } finally {
    restore()
    await window.happyDOM.close()
  }
})

test('WebRtcTransportClient negotiates and transparently decompresses gzipped GET responses', async () => {
  const channel = new MockDataChannel()
  const transport = new WebRtcTransportClient(channel)
  const originalText = 'export const bundle = "' + 'workstep-fast-load-'.repeat(400) + '";\n'
  const compressed = new Uint8Array(gzipSync(Buffer.from(originalText, 'utf8')))
  assert.ok(compressed.byteLength < originalText.length / 4)

  const seenRequests: Array<{ method: string; path: string; headers: [string, string][] }> = []
  channel.onSend = (raw) => {
    if (typeof raw !== 'string') return
    const msg = JSON.parse(raw) as { stream_id: string; type: string; payload: Record<string, unknown> }
    if (msg.type !== 'http.request' || msg.payload.phase !== 'start') return
    const reqHeaders = (msg.payload.headers as [string, string][]) ?? []
    seenRequests.push({
      method: String(msg.payload.method),
      path: String(msg.payload.path),
      headers: reqHeaders,
    })

    queueMicrotask(() => {
      if (msg.payload.path === '/assets/web-bundle.js') {
        const acceptsGzip = reqHeaders.some(
          ([k, v]) => k.toLowerCase() === 'accept-encoding' && v.toLowerCase().includes('gzip'),
        )
        const payloadBytes = acceptsGzip ? compressed : new TextEncoder().encode(originalText)
        const responseHeaders: [string, string][] = [
          ['content-type', 'application/javascript'],
          ['content-length', String(payloadBytes.byteLength)],
        ]
        if (acceptsGzip) responseHeaders.push(['content-encoding', 'gzip'])
        channel.emitMessage(JSON.stringify({
          stream_id: msg.stream_id,
          type: 'http.response',
          payload: {
            phase: 'start',
            status: 200,
            headers: responseHeaders,
          },
        }))
        const mid = Math.floor(payloadBytes.byteLength / 2)
        channel.emitMessage(encodeBinaryFrame(WebRtcBinaryKind.httpResponseBody, msg.stream_id, payloadBytes.subarray(0, mid), false))
        channel.emitMessage(encodeBinaryFrame(WebRtcBinaryKind.httpResponseBody, msg.stream_id, payloadBytes.subarray(mid), true))
        channel.emitMessage(JSON.stringify({
          stream_id: msg.stream_id,
          type: 'http.response',
          payload: { phase: 'end' },
        }))
        return
      }

      if (msg.payload.method === 'HEAD') {
        channel.emitMessage(JSON.stringify({
          stream_id: msg.stream_id,
          type: 'http.response',
          payload: {
            phase: 'start',
            status: 200,
            headers: [
              ['content-type', 'application/javascript'],
              ['content-encoding', 'gzip'],
              ['content-length', String(compressed.byteLength)],
            ],
          },
        }))
        channel.emitMessage(JSON.stringify({
          stream_id: msg.stream_id,
          type: 'http.response',
          payload: { phase: 'end' },
        }))
        return
      }

      channel.emitMessage(JSON.stringify({
        stream_id: msg.stream_id,
        type: 'http.response',
        payload: { phase: 'start', status: 200, headers: [['content-type', 'text/plain']] },
      }))
      channel.emitMessage(encodeBinaryFrame(
        WebRtcBinaryKind.httpResponseBody,
        msg.stream_id,
        new TextEncoder().encode('plain-ok'),
        true,
      ))
      channel.emitMessage(JSON.stringify({
        stream_id: msg.stream_id,
        type: 'http.response',
        payload: { phase: 'end' },
      }))
    })
  }

  // 1) Plain GET advertises gzip, transparently gunzips streamed chunks, and strips content-encoding/content-length.
  const bundleRes = await transport.fetch('https://signal.example.com/assets/web-bundle.js')
  const bundleReq = seenRequests.find(r => r.path === '/assets/web-bundle.js')!
  assert.equal(
    bundleReq.headers.some(([k, v]) => k.toLowerCase() === 'accept-encoding' && v.toLowerCase().includes('gzip')),
    true,
  )
  assert.equal(bundleRes.status, 200)
  assert.equal(bundleRes.headers.get('content-encoding'), null)
  assert.equal(bundleRes.headers.get('content-length'), null)
  assert.equal(bundleRes.headers.get('content-type'), 'application/javascript')
  assert.equal(await bundleRes.text(), originalText)

  // 2) Range GET does not inject Accept-Encoding: gzip.
  const rangeRes = await transport.fetch('https://signal.example.com/api/video.mp4', {
    headers: { Range: 'bytes=0-100' },
  })
  assert.equal(await rangeRes.text(), 'plain-ok')
  const rangeReq = seenRequests.find(r => r.path === '/api/video.mp4')!
  assert.equal(rangeReq.headers.some(([k]) => k.toLowerCase() === 'accept-encoding'), false)

  // 3) POST does not inject Accept-Encoding: gzip.
  const postRes = await transport.fetch('https://signal.example.com/api/submit', {
    method: 'POST',
    body: '{}',
  })
  assert.equal(await postRes.text(), 'plain-ok')
  const postReq = seenRequests.find(r => r.path === '/api/submit')!
  assert.equal(postReq.headers.some(([k]) => k.toLowerCase() === 'accept-encoding'), false)

  // 4) HEAD does not inject Accept-Encoding: gzip and tolerates content-encoding: gzip with empty body.
  const headRes = await transport.fetch('https://signal.example.com/assets/head-check.js', {
    method: 'HEAD',
  })
  assert.equal(headRes.status, 200)
  assert.equal(await headRes.text(), '')
  const headReq = seenRequests.find(r => r.path === '/assets/head-check.js')!
  assert.equal(headReq.headers.some(([k]) => k.toLowerCase() === 'accept-encoding'), false)

  transport.close()
})
