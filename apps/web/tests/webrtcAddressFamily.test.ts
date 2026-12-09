import test from 'node:test'
import assert from 'node:assert/strict'
import { installDomEnvironment } from './helpers/domEnv'
import { candidateMatchesFamily, filterSdpFamily } from '../src/webrtc/addressFamily'
import { connectWebRtcDirect } from '../src/webrtc/peerClient'

test('family isolation filters numeric candidates but preserves mDNS resolution and SDP credentials', () => {
  const v4 = 'candidate:1 1 udp 123 192.0.2.1 5000 typ host'
  const v6 = 'candidate:2 1 udp 123 2001:db8::1 5000 typ host'
  const mdns = 'candidate:3 1 udp 123 hidden.local 5000 typ host'
  assert.equal(candidateMatchesFamily(v4, 'ipv6'), false)
  assert.equal(candidateMatchesFamily(v6, 'ipv6'), true)
  assert.equal(candidateMatchesFamily(v6, 'ipv4'), false)
  assert.equal(candidateMatchesFamily(mdns, 'ipv6'), true)
  assert.equal(candidateMatchesFamily(v4, 'auto'), true)
  const sdp = `v=0\r\na=ice-ufrag:secret\r\na=${v4}\r\na=${v6}\r\n`
  const filtered = filterSdpFamily(sdp, 'ipv6')
  assert.equal(filtered.includes(v4), false)
  assert.equal(filtered.includes(v6), true)
  assert.equal(filtered.includes('a=ice-ufrag:secret'), true)
})

test('LAN and IPv4 punch offer different UDP candidate types', () => {
  const lines = [
    'a=candidate:1 1 UDP 9 192.168.1.10 4000 typ host',
    'a=candidate:2 1 UDP 9 203.0.113.7 4001 typ srflx',
    'a=candidate:3 1 TCP 9 192.168.1.10 4002 typ host',
    'a=ice-ufrag:abcd',
  ]
  assert.equal(filterSdpFamily(lines.join('\r\n'), 'ipv4', 'lan'), [lines[0], lines[3]].join('\r\n'))
  assert.equal(filterSdpFamily(lines.join('\r\n'), 'ipv4', 'ipv4-punch'), [lines[1], lines[3]].join('\r\n'))
})

test('connectWebRtcDirect skips STUN servers in ipv6 mode while keeping them for auto mode', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-v6-stun/')
  const originalFetch = globalThis.fetch
  const originalRtc = globalThis.RTCPeerConnection
  const originalWs = globalThis.WebSocket
  const capturedIceServers: unknown[] = []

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
        queueMicrotask(() => this.onmessage?.({
          data: JSON.stringify({ type: 'p2p.ready', candidate_info: { address_family: currentFamily } }),
        } as MessageEvent))
      }
    }
    close(): void { this.readyState = 'closed' }
  }

  let currentFamily: 'ipv6' | 'auto' = 'ipv6'
  class FakePeerConnection {
    iceGatheringState: RTCIceGatheringState = 'complete'
    iceConnectionState: RTCIceConnectionState = 'new'
    localDescription: RTCSessionDescription | null = null
    onicecandidate: ((ev: RTCPeerConnectionIceEvent) => unknown) | null = null
    oniceconnectionstatechange: (() => unknown) | null = null
    private channel: FakeChannel | null = null
    constructor(config?: RTCConfiguration) {
      capturedIceServers.push(config?.iceServers ?? [])
    }
    addEventListener(): void {}
    removeEventListener(): void {}
    createDataChannel(): RTCDataChannel {
      this.channel = new FakeChannel()
      return this.channel as unknown as RTCDataChannel
    }
    async createOffer(): Promise<RTCSessionDescriptionInit> {
      return { type: 'offer', sdp: 'v=0\r\na=candidate:1 1 udp 1 240e:3bc:50::1 50000 typ host\r\n' }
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
        ['pair-1', { type: 'candidate-pair', state: 'succeeded', nominated: true, localCandidateId: 'l1', remoteCandidateId: 'r1', currentRoundTripTime: 0.01 }],
        ['l1', { type: 'local-candidate', candidateType: 'host', address: '240e:3bc:50::1' }],
        ['r1', { type: 'remote-candidate', candidateType: 'host', address: '240e:3bc:50::2' }],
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
          data: JSON.stringify({
            type: 'answer',
            address_family: currentFamily,
            sdp: 'v=0\r\na=candidate:1 1 udp 1 240e:3bc:50::2 40000 typ host\r\n',
          }),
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
        online: true, device_id: 'dev-v6-stun', device_name: 'Office Mac',
        stun_urls: ['stun:stun.miwifi.com:3478', 'stun:stun.cloudflare.com:3478'],
        direct_only: true, pair_key_salt: 'test-salt',
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response(JSON.stringify({
      session_id: 'sess-1', session_token: 'tok-1', p2p_ticket: 'ticket-1',
      device_name: 'Office Mac',
      stun_urls: ['stun:stun.miwifi.com:3478', 'stun:stun.cloudflare.com:3478'],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }) as typeof fetch

  try {
    currentFamily = 'ipv6'
    const v6 = await connectWebRtcDirect({
      deviceId: 'dev-v6-stun',
      pairKey: 'local-secret-1234567890-abcdef',
      addressFamily: 'ipv6',
    })
    v6.close()

    currentFamily = 'auto'
    const auto = await connectWebRtcDirect({
      deviceId: 'dev-v6-stun',
      pairKey: 'local-secret-1234567890-abcdef',
      addressFamily: 'auto',
    })
    auto.close()

    assert.deepEqual(capturedIceServers[0], [], 'ipv6 mode should not block on public IPv4 STUN servers')
    assert.deepEqual(capturedIceServers[1], [
      { urls: 'stun:stun.miwifi.com:3478' },
      { urls: 'stun:stun.cloudflare.com:3478' },
    ])
  } finally {
    globalThis.fetch = originalFetch
    globalThis.RTCPeerConnection = originalRtc
    globalThis.WebSocket = originalWs
    await window.happyDOM.close()
  }
})

test('connectWebRtcDirect starts offer creation and local ICE gathering before signaling client_ready arrives', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example.com/p2p/dev-parallel-offer/')
  const originalFetch = globalThis.fetch
  const originalRtc = globalThis.RTCPeerConnection
  const originalWs = globalThis.WebSocket

  const events: string[] = []
  const sentMessages: Array<Record<string, unknown>> = []
  let emitClientReady!: () => void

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
        queueMicrotask(() => this.onmessage?.({
          data: JSON.stringify({ type: 'p2p.ready', candidate_info: { address_family: 'ipv6' } }),
        } as MessageEvent))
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
      this.channel = new FakeChannel()
      return this.channel as unknown as RTCDataChannel
    }
    async createOffer(): Promise<RTCSessionDescriptionInit> {
      events.push('createOffer')
      return { type: 'offer', sdp: 'v=0\r\na=candidate:1 1 udp 1 240e:3bc:50::1 50000 typ host\r\n' }
    }
    async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
      events.push('setLocalDescription')
      this.localDescription = desc as RTCSessionDescription
      this.onicecandidate?.({
        candidate: {
          candidate: 'candidate:early 1 udp 1 240e:3bc:50::1 50000 typ host',
          sdpMid: '0',
          sdpMLineIndex: 0,
        },
      } as unknown as RTCPeerConnectionIceEvent)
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
        ['pair-1', { type: 'candidate-pair', state: 'succeeded', nominated: true, localCandidateId: 'l1', remoteCandidateId: 'r1', currentRoundTripTime: 0.01 }],
        ['l1', { type: 'local-candidate', candidateType: 'host', address: '240e:3bc:50::1' }],
        ['r1', { type: 'remote-candidate', candidateType: 'host', address: '240e:3bc:50::2' }],
      ]) as unknown as RTCStatsReport
    }
    close(): void { this.iceConnectionState = 'closed' }
  }

  class FakeWebSocket {
    static OPEN = 1
    readyState = 1
    onopen: (() => unknown) | null = null
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    onerror: (() => unknown) | null = null
    onclose: (() => unknown) | null = null
    constructor() {
      emitClientReady = () => {
        events.push('client_ready')
        this.onopen?.()
        this.onmessage?.({ data: JSON.stringify({ type: 'client_ready' }) } as MessageEvent)
      }
    }
    send(raw: string): void {
      const msg = JSON.parse(raw) as Record<string, unknown>
      sentMessages.push(msg)
      if (msg.type === 'offer') {
        queueMicrotask(() => this.onmessage?.({
          data: JSON.stringify({
            type: 'answer',
            address_family: 'auto',
            sdp: 'v=0\r\na=candidate:1 1 udp 1 240e:3bc:50::2 40000 typ host\r\n',
          }),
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
        online: true, device_id: 'dev-parallel-offer', device_name: 'Office Mac',
        stun_urls: [], direct_only: true, pair_key_salt: 'salt-1',
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response(JSON.stringify({
      session_id: 'sess-p1', session_token: 'tok-p1', p2p_ticket: 'ticket-p1',
      device_name: 'Office Mac', stun_urls: [],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }) as typeof fetch

  try {
    const pending = connectWebRtcDirect({
      deviceId: 'dev-parallel-offer',
      pairKey: 'local-secret-1234567890-abcdef',
      addressFamily: 'auto',
    })
    // Wait a few ticks while signaling WS has NOT yet delivered client_ready.
    for (let i = 0; i < 10 && !emitClientReady; i += 1) {
      await new Promise(resolve => setTimeout(resolve, 2))
    }
    await new Promise(resolve => setTimeout(resolve, 10))
    assert.ok(events.includes('createOffer'), `expected createOffer before client_ready, got ${JSON.stringify(events)}`)
    assert.ok(events.includes('setLocalDescription'), `expected setLocalDescription before client_ready, got ${JSON.stringify(events)}`)
    assert.equal(sentMessages.length, 0, 'must buffer early local candidates until offer is sent')

    emitClientReady()
    const handle = await pending
    handle.close()

    assert.equal(sentMessages[0]?.type, 'offer')
    assert.equal(sentMessages[1]?.type, 'ice_candidate')
    assert.match(String(sentMessages[1]?.candidate), /candidate:early/)
  } finally {
    globalThis.fetch = originalFetch
    globalThis.RTCPeerConnection = originalRtc
    globalThis.WebSocket = originalWs
    await window.happyDOM.close()
  }
})
