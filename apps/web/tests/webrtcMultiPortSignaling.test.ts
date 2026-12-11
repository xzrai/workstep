import './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import { installDomEnvironment } from './helpers/domEnv'
import { connectWebRtcDirect } from '../src/webrtc/peerClient'

test('multi-port offer requires desktop acknowledgement and explicitly releases its signaling session', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example/p2p/device/')
  const saved = { fetch: globalThis.fetch, ws: globalThis.WebSocket, pc: globalThis.RTCPeerConnection }
  const sent: Record<string, unknown>[] = []
  class Socket {
    static OPEN = 1
    readyState = 1
    onmessage?: (event: { data: string }) => void
    constructor() { queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ type: 'client_ready' }) })) }
    send(raw: string) {
      const message = JSON.parse(raw)
      sent.push(message)
      if (message.type === 'offer') queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({ type: 'answer', sdp: 'v=0', address_family: 'ipv4' }) }))
    }
    close() { this.readyState = 3 }
  }
  class Peer {
    iceConnectionState = 'new'
    iceGatheringState = 'new'
    connectionState = 'new'
    localDescription?: { sdp: string }
    createDataChannel() { return { readyState: 'connecting', close() {} } }
    async createOffer() { return { sdp: 'v=0' } }
    async setLocalDescription(value: { sdp: string }) { this.localDescription = value }
    close() {}
  }
  globalThis.WebSocket = Socket as unknown as typeof WebSocket
  globalThis.RTCPeerConnection = Peer as unknown as typeof RTCPeerConnection
  globalThis.fetch = async input => String(input).includes('/config')
    ? Response.json({ pair_key_salt: 'salt', stun_urls: [] })
    : Response.json({ session_token: 'token', p2p_ticket: 'ticket', stun_urls: [] })
  try {
    await assert.rejects(connectWebRtcDirect({ deviceId: 'device', pairKey: 'a'.repeat(24), addressFamily: 'ipv4',
      multiPortProbe: true, iceTimeoutMs: 20,
    }), /webrtc_multi_desktop_update_required/)
    assert.equal(sent.find(message => message.type === 'offer')?.ice_port_probe, 1)
    assert.equal(sent.filter(message => message.type === 'bye').length, 1)
  } finally {
    globalThis.fetch = saved.fetch; globalThis.WebSocket = saved.ws; globalThis.RTCPeerConnection = saved.pc
    await window.happyDOM.close()
  }
})
