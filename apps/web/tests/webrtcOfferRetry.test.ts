import test from 'node:test'
import assert from 'node:assert/strict'
import { installDomEnvironment } from './helpers/domEnv'
import { connectWebRtcDirect } from '../src/webrtc/peerClient'

const ANSWER_SDP = 'v=0\r\na=candidate:1 1 udp 1 192.0.2.2 40000 typ host\r\n'
const LOCAL_CANDIDATE = 'candidate:2 1 udp 2113937151 192.0.2.8 3478 typ host'

type RetryHarnessOptions = {
  /** Number of offers to ignore before answering; 99 means "never answer". */
  ignoredOffers: number
  /** Close the signaling socket after this many offers; Infinity means never. */
  closeAfterOffers?: number
}

function installRetryHarness(deviceId: string, options: RetryHarnessOptions) {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL(`https://gateway.example.com/p2p/${deviceId}/`)
  const sentOffers: string[] = []
  const sentCandidateStrings: string[] = []
  let setRemoteDescriptionCalls = 0
  let socket: FakeSocket | undefined
  const closeAfterOffers = options.closeAfterOffers ?? Number.POSITIVE_INFINITY

  class FakeSocket {
    static OPEN = 1
    readyState = 1
    onmessage: ((ev: MessageEvent) => unknown) | null = null
    onerror: (() => unknown) | null = null
    onclose: (() => unknown) | null = null
    constructor() {
      socket = this
      queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ type: 'client_ready' }) } as MessageEvent))
    }
    send(raw: string): void {
      const msg = JSON.parse(raw) as Record<string, unknown>
      if (msg.type === 'offer') {
        sentOffers.push(String(msg.sdp))
        if (sentOffers.length >= closeAfterOffers) {
          queueMicrotask(() => {
            this.readyState = 3
            this.onclose?.()
          })
          return
        }
        if (sentOffers.length > options.ignoredOffers) {
          queueMicrotask(() => this.onmessage?.({
            data: JSON.stringify({ type: 'answer', address_family: 'auto', sdp: ANSWER_SDP }),
          } as MessageEvent))
        }
        return
      }
      if (msg.type === 'ice_candidate') sentCandidateStrings.push(String(msg.candidate))
    }
    close(): void { this.readyState = 3 }
  }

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
          data: JSON.stringify({ type: 'p2p.ready', candidate_info: { address_family: 'auto' } }),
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
    constructor(_config?: RTCConfiguration) {}
    addEventListener(): void {}
    removeEventListener(): void {}
    createDataChannel(): RTCDataChannel {
      this.channel = new FakeChannel()
      return this.channel as unknown as RTCDataChannel
    }
    async createOffer(): Promise<RTCSessionDescriptionInit> {
      return { type: 'offer', sdp: 'v=0\r\na=candidate:2 1 udp 1 192.0.2.8 3478 typ host\r\n' }
    }
    async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
      this.localDescription = desc as RTCSessionDescription
      queueMicrotask(() => this.onicecandidate?.({
        candidate: { candidate: LOCAL_CANDIDATE, sdpMid: '0', sdpMLineIndex: 0 } as unknown as RTCIceCandidate,
      } as RTCPeerConnectionIceEvent))
    }
    async setRemoteDescription(): Promise<void> {
      setRemoteDescriptionCalls += 1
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
        ['l1', { type: 'local-candidate', candidateType: 'host', address: '192.0.2.8' }],
        ['r1', { type: 'remote-candidate', candidateType: 'host', address: '192.0.2.2' }],
      ]) as unknown as RTCStatsReport
    }
    close(): void { this.iceConnectionState = 'closed' }
  }

  globalThis.RTCPeerConnection = FakePeerConnection as unknown as typeof RTCPeerConnection
  globalThis.WebSocket = FakeSocket as unknown as typeof WebSocket
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    if (url.startsWith('/api/webrtc/config?')) {
      return new Response(JSON.stringify({
        online: true, device_id: deviceId, device_name: 'Retry desktop',
        stun_urls: [], direct_only: true, pair_key_salt: `${deviceId}-salt`,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response(JSON.stringify({
      session_id: `sess-${deviceId}`, session_token: `tok-${deviceId}`, p2p_ticket: `ticket-${deviceId}`,
      device_name: 'Retry desktop', stun_urls: [],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }) as typeof fetch

  return {
    window,
    sentOffers,
    sentCandidateStrings,
    get setRemoteDescriptionCalls() { return setRemoteDescriptionCalls },
    socket: () => socket,
  }
}

// Each test restores the globals it replaced; the harness only closes its DOM.
function restoreGlobals(originals: { fetch: typeof fetch; rtc: typeof RTCPeerConnection; ws: typeof WebSocket }) {
  globalThis.fetch = originals.fetch
  globalThis.RTCPeerConnection = originals.rtc
  globalThis.WebSocket = originals.ws
}

test('offer retry re-sends the identical offer and replays gathered candidates when the first offer is lost', async () => {
  const originals = { fetch: globalThis.fetch, rtc: globalThis.RTCPeerConnection, ws: globalThis.WebSocket }
  const env = installRetryHarness('dev-offer-retry-resend', { ignoredOffers: 1 })
  try {
    // Budget 80ms => retries at 20ms / 44ms / 64ms; the second offer is answered.
    const handle = await connectWebRtcDirect({
      deviceId: 'dev-offer-retry-resend',
      pairKey: 'local-secret-1234567890-abcdef',
      iceTimeoutMs: 80,
    })
    assert.equal(env.sentOffers.length, 2, 'exactly one retry should have been sent before the answer')
    assert.equal(env.sentOffers[1], env.sentOffers[0], 'the retry must resend the identical offer payload')
    // One candidate from the initial flush, one replayed with the retry offer.
    assert.deepEqual(
      env.sentCandidateStrings.filter(candidate => candidate === LOCAL_CANDIDATE).length,
      2,
      'the retry must replay the already-gathered candidates',
    )
    assert.equal(env.setRemoteDescriptionCalls, 1)
    handle.close()
  } finally {
    await env.window.happyDOM.close()
    restoreGlobals(originals)
  }
})

test('offer retry stops once an answer arrives', async () => {
  const originals = { fetch: globalThis.fetch, rtc: globalThis.RTCPeerConnection, ws: globalThis.WebSocket }
  const env = installRetryHarness('dev-offer-retry-stop', { ignoredOffers: 0 })
  try {
    const handle = await connectWebRtcDirect({
      deviceId: 'dev-offer-retry-stop',
      pairKey: 'local-secret-1234567890-abcdef',
      iceTimeoutMs: 80,
    })
    // Wait past every scheduled retry time (20ms / 44ms / 64ms).
    await new Promise(resolve => setTimeout(resolve, 100))
    assert.equal(env.sentOffers.length, 1, 'no retry may be sent after an answer arrived')
    handle.close()
  } finally {
    await env.window.happyDOM.close()
    restoreGlobals(originals)
  }
})

test('a duplicate answer arriving after the channel opened is ignored', async () => {
  const originals = { fetch: globalThis.fetch, rtc: globalThis.RTCPeerConnection, ws: globalThis.WebSocket }
  const env = installRetryHarness('dev-offer-retry-dup', { ignoredOffers: 0 })
  try {
    const handle = await connectWebRtcDirect({
      deviceId: 'dev-offer-retry-dup',
      pairKey: 'local-secret-1234567890-abcdef',
      iceTimeoutMs: 80,
    })
    assert.equal(env.setRemoteDescriptionCalls, 1)
    const socket = env.socket()
    assert.ok(socket, 'signaling socket should be captured')
    socket?.onmessage?.({
      data: JSON.stringify({ type: 'answer', address_family: 'auto', sdp: ANSWER_SDP }),
    } as MessageEvent)
    await new Promise(resolve => setTimeout(resolve, 10))
    assert.equal(env.setRemoteDescriptionCalls, 1, 'a late duplicate answer must not reset the open connection')
    handle.close()
  } finally {
    await env.window.happyDOM.close()
    restoreGlobals(originals)
  }
})

test('a closed signaling socket fails the attempt and suppresses further retries', async () => {
  const originals = { fetch: globalThis.fetch, rtc: globalThis.RTCPeerConnection, ws: globalThis.WebSocket }
  const env = installRetryHarness('dev-offer-retry-close', { ignoredOffers: 99, closeAfterOffers: 1 })
  try {
    await assert.rejects(
      connectWebRtcDirect({
        deviceId: 'dev-offer-retry-close',
        pairKey: 'local-secret-1234567890-abcdef',
        iceTimeoutMs: 80,
      }),
      /Signaling WebSocket closed/,
    )
    await new Promise(resolve => setTimeout(resolve, 100))
    assert.equal(env.sentOffers.length, 1, 'no retry may be sent after the signaling socket closed')
  } finally {
    await env.window.happyDOM.close()
    restoreGlobals(originals)
  }
})