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
 * Dead-UDP evidence from the 2026-12-11 field report: signaling over TCP/443 kept
 * working and both ends exchanged candidates, yet neither side received a single ICE
 * probe from the other (phone: 45 sent / 0 received over 5 pairs; desktop: requests
 * sent but requestsReceived 0). The signature alone cannot prove a local proxy/VPN:
 * the 2026-12-12 report from a device without any proxy showed the same shape while
 * the desktop side had published no public (srflx/prflx) candidate at all, leaving
 * no hole-punch target. Attribution therefore needs the desktop's candidate
 * composition, and fast-fail must not race the desktop's still-pending trickle
 * answer. A confirmed dead path cannot be repaired by retrying, so callers can fail
 * over to a TCP transport instead of burning the full ICE + Multi-Port budgets (~39s).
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
    remoteCandidatesDone: true,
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

test('classifyConnectionFailure reports udp_blocked only when the desktop had a public candidate', () => {
  // A public desktop candidate existed, so the silent path is anomalous: this is the
  // case where a local proxy/VPN intercepting UDP is the common cause.
  assert.equal(classifyConnectionFailure(deadUdpSnapshot({ remote: { host: 5, srflx: 1, prflx: 0 } })), 'udp_blocked')
})

test('classifyConnectionFailure does not blame a proxy when the desktop published no public candidate', () => {
  // Desktop candidate stream finished without any srflx/prflx: there was no
  // hole-punch target, with or without a local proxy.
  assert.equal(classifyConnectionFailure(deadUdpSnapshot()), 'no_public_candidate')
  // While the desktop trickle answer may still deliver srflx, stay generic.
  assert.equal(classifyConnectionFailure(deadUdpSnapshot({ remoteCandidatesDone: false })), 'ice_path')
  // Without the dead-UDP signature the classification is unchanged.
  assert.equal(classifyConnectionFailure(deadUdpSnapshot({ probes: { sent: 45, received: 2, pairs: 5 } })), 'ice_path')
})

test('the dead-UDP failures reach localized messages', () => {
  const labels = translatedDiagnosticLabels(key => {
    if (key === 'webrtcP2p.diagnostics.failures.udp_blocked') return 'UDP is blocked by a proxy/VPN.'
    if (key === 'webrtcP2p.diagnostics.failures.no_public_candidate') return 'The desktop has no public address.'
    return `T:${key}`
  })
  assert.equal(labels.failures.udp_blocked, 'UDP is blocked by a proxy/VPN.')
  assert.equal(labels.failures.no_public_candidate, 'The desktop has no public address.')
  assert.equal(
    connectionFailureMessage(
      deadUdpSnapshot({ remote: { host: 5, srflx: 1, prflx: 0 } }),
      'ICE direct hole-punching failed: no bidirectional UDP response',
      labels,
    ),
    'UDP is blocked by a proxy/VPN.',
  )
  assert.equal(
    connectionFailureMessage(
      deadUdpSnapshot(),
      'ICE direct hole-punching failed: no bidirectional UDP response',
      labels,
    ),
    'The desktop has no public address.',
  )
})

test('connectP2pDirect fast-fails after two consecutive dead-UDP evidence frames', async () => {
  // Base fixture: the desktop candidate stream ended without a public candidate,
  // so no hole-punch target can arrive and the path is provably dead.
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

test('connectP2pDirect does not fast-fail while the desktop trickle answer is still pending', async () => {
  window.WorkStepUdpDirect = { postMessage() {}, onmessage: null }
  let webRtcOpts: { onDiagnostics?: (snap: ConnectionSnapshot) => void } | undefined
  let settled = false
  const done = connectP2pDirect({
    deviceId: 'dev-udp-pending',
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
  assert.ok(webRtcOpts?.onDiagnostics, 'WebRTC runner forwards diagnostics')
  const pending = deadUdpSnapshot({ remoteCandidatesDone: false })
  // Dead frames must not settle the race while srflx candidates could still arrive.
  webRtcOpts.onDiagnostics!(pending)
  webRtcOpts.onDiagnostics!(pending)
  webRtcOpts.onDiagnostics!(pending)
  await new Promise(resolve => setTimeout(resolve, 25))
  assert.equal(settled, false)
  // Once the desktop publishes a public candidate the silent path is provable even
  // mid-trickle, and two consecutive frames fast-fail.
  const publicCandidate = deadUdpSnapshot({ remote: { host: 5, srflx: 1, prflx: 0 }, remoteCandidatesDone: false })
  webRtcOpts.onDiagnostics!(publicCandidate)
  webRtcOpts.onDiagnostics!(publicCandidate)
  await done
  assert.equal(settled, true)
  delete window.WorkStepUdpDirect
})
