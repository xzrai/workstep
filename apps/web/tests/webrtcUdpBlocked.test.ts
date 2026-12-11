import { test } from 'node:test'
import assert from 'node:assert/strict'
import { installDomEnvironment } from './helpers/domEnv'
import {
  classifyConnectionFailure,
  detectUdpBlocked,
  WebRtcConnectionError,
  type ConnectionSnapshot,
} from '../src/webrtc/connectionDiagnostics'
import { connectionFailureMessage, translatedDiagnosticLabels } from '../src/webrtc/diagnosticPresentation'
import { connectP2pDirect } from '../src/webrtc/directConnector'

const { window } = installDomEnvironment()

/**
 * Dead-UDP evidence from the 2026-12-11 incident: a phone proxy captured UDP, so
 * signaling over TCP/443 kept working and both ends exchanged candidates, yet neither
 * side received a single ICE probe from the other (phone: 45 sent / 0 received over 5
 * pairs; desktop: requests sent but requestsReceived 0). Retrying cannot fix this; the
 * flow must fail over to a TCP transport instead of burning the full ICE + Multi-Port
 * budgets (~39s).
 */
function deadUdpSnapshot(overrides: Partial<ConnectionSnapshot> = {}): ConnectionSnapshot {
  return {
    stage: 'ice',
    signalingUrl: 'wss://gateway.example/ws/webrtc/client',
    socketOpen: true,
    socketState: 'open',
    local: { host: 1, srflx: 0, prflx: 0 },
    remote: { host: 5, srflx: 0, prflx: 0 },
    gatheringState: 'gathering',
    iceState: 'checking',
    dtlsState: 'new',
    channelState: 'connecting',
    probes: { sent: 45, received: 0, pairs: 5 },
    remoteTraffic: { requestsSent: 2, requestsReceived: 0, responsesSent: 0, responsesReceived: 0 },
    stunErrors: [{ server: 'stun:gateway.example:3478', code: 701 }],
    ...overrides,
  }
}

test('detectUdpBlocked recognises bidirectional dead UDP', () => {
  assert.equal(detectUdpBlocked(deadUdpSnapshot()), true)
})

test('detectUdpBlocked stays quiet on healthy or inconclusive evidence', () => {
  // Responses arriving -> the path is alive.
  assert.equal(detectUdpBlocked(deadUdpSnapshot({ probes: { sent: 45, received: 3, pairs: 5 } })), false)
  // The peer received our probes -> one direction works.
  assert.equal(detectUdpBlocked(deadUdpSnapshot({
    remoteTraffic: { requestsSent: 2, requestsReceived: 4, responsesSent: 0, responsesReceived: 0 },
  })), false)
  // The peer has not started checking yet -> too early to judge.
  assert.equal(detectUdpBlocked(deadUdpSnapshot({
    remoteTraffic: { requestsSent: 0, requestsReceived: 0, responsesSent: 0, responsesReceived: 0 },
  })), false)
  // No peer diagnostics yet -> cannot judge.
  assert.equal(detectUdpBlocked(deadUdpSnapshot({ remoteTraffic: undefined })), false)
  // Too few probes sent -> not enough evidence.
  assert.equal(detectUdpBlocked(deadUdpSnapshot({ probes: { sent: 8, received: 0, pairs: 5 } })), false)
})

test('classifyConnectionFailure reports udp_blocked only for the dead-UDP signature', () => {
  assert.equal(classifyConnectionFailure(deadUdpSnapshot()), 'udp_blocked')
  // Without the signature it stays the generic ice_path.
  assert.equal(classifyConnectionFailure(deadUdpSnapshot({ probes: { sent: 45, received: 2, pairs: 5 } })), 'ice_path')
})

test('the udp_blocked failure reaches a localized message', () => {
  const labels = translatedDiagnosticLabels(key =>
    key === 'webrtcP2p.diagnostics.failures.udp_blocked' ? 'UDP is blocked by a proxy/VPN.' : `T:${key}`)
  assert.equal(labels.failures.udp_blocked, 'UDP is blocked by a proxy/VPN.')
  const message = connectionFailureMessage(
    deadUdpSnapshot(),
    'ICE direct hole-punching failed: no bidirectional UDP response',
    labels,
  )
  assert.equal(message, 'UDP is blocked by a proxy/VPN.')
})

test('connectP2pDirect fast-fails after two consecutive dead-UDP evidence frames', async () => {
  window.WorkStepUdpDirect = { postMessage() {}, onmessage: null }
  let webRtcOpts: { onDiagnostics?: (snap: ConnectionSnapshot) => void } | undefined
  const rejection = assert.rejects(
    connectP2pDirect({
      deviceId: 'dev-udp-blocked',
      pairKey: 'K'.repeat(32),
      mode: 'auto',
      cellularOverride: false,
      staggerMs: 0,
      connectWebRtc: ((opts: { onDiagnostics?: (snap: ConnectionSnapshot) => void }) => {
        webRtcOpts = opts
        return new Promise<never>(() => {})
      }) as never,
      connectUdpMulti: (async () => new Promise<never>(() => {})) as never,
    }),
    err => {
      assert.ok(err instanceof WebRtcConnectionError)
      assert.equal(err.diagnostics.probes.received, 0)
      return true
    },
  )
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.ok(webRtcOpts?.onDiagnostics, 'WebRTC runner forwards diagnostics')
  webRtcOpts.onDiagnostics!(deadUdpSnapshot())
  webRtcOpts.onDiagnostics!(deadUdpSnapshot())
  await rejection
  delete window.WorkStepUdpDirect
})

test('connectP2pDirect debounces dead-UDP evidence before fast-failing', async () => {
  window.WorkStepUdpDirect = { postMessage() {}, onmessage: null }
  let webRtcOpts: { onDiagnostics?: (snap: ConnectionSnapshot) => void } | undefined
  let settled = false
  const done = connectP2pDirect({
    deviceId: 'dev-udp-debounce',
    pairKey: 'K'.repeat(32),
    mode: 'auto',
    cellularOverride: false,
    staggerMs: 0,
    connectWebRtc: ((opts: { onDiagnostics?: (snap: ConnectionSnapshot) => void }) => {
      webRtcOpts = opts
      return new Promise<never>(() => {})
    }) as never,
    connectUdpMulti: (async () => new Promise<never>(() => {})) as never,
  }).then(() => { settled = true }, () => { settled = true })
  await new Promise(resolve => setTimeout(resolve, 0))
  // A single evidence frame must not abort a connection that may still be forming.
  webRtcOpts!.onDiagnostics!(deadUdpSnapshot())
  await new Promise(resolve => setTimeout(resolve, 25))
  assert.equal(settled, false)
  // A healthy frame clears the streak, so one more dead frame alone is not enough.
  webRtcOpts!.onDiagnostics!(deadUdpSnapshot({ probes: { sent: 45, received: 9, pairs: 5 } }))
  webRtcOpts!.onDiagnostics!(deadUdpSnapshot())
  await new Promise(resolve => setTimeout(resolve, 25))
  assert.equal(settled, false)
  // The second consecutive dead frame fast-fails.
  webRtcOpts!.onDiagnostics!(deadUdpSnapshot())
  await done
  assert.equal(settled, true)
  delete window.WorkStepUdpDirect
})