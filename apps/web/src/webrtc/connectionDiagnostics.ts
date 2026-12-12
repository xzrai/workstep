/** Observable connection evidence shared by the tiny entry page and workbench. */
export const WEBRTC_CONNECTION_STAGES = ['configuration', 'pairing', 'signaling', 'exchange', 'ice', 'dtls', 'channel', 'authentication'] as const
export type WebRtcConnectionStage = typeof WEBRTC_CONNECTION_STAGES[number]
export type WebRtcStageTiming = { stage: WebRtcConnectionStage; durationMs: number }
type Counts = { host: number; srflx: number; prflx: number }
export type IceTraffic = { requestsSent: number; requestsReceived: number; responsesSent: number; responsesReceived: number }
export interface ConnectionSnapshot {
  stage: WebRtcConnectionStage
  transportMode?: 'webrtc' | 'udp-multi'
  signalingUrl: string
  socketOpen: boolean
  socketState: string
  local: Counts
  remote: Counts
  gatheringState: string
  iceState: string
  dtlsState: string
  channelState: string
  probes: { sent: number; received: number; pairs: number }
  traffic?: Partial<IceTraffic>
  remoteTraffic?: IceTraffic
  attempts?: Record<'webrtc' | 'udp-multi', { error: string; stage?: WebRtcConnectionStage }>
  stunErrors: { server: string; code: number }[]
  /** True once the desktop's trickle stream ended (candidate:null marker): no further srflx can arrive. */
  remoteCandidatesDone?: boolean
  families?: { local: { ipv4: number; ipv6: number; mdns: number }; remote: { ipv4: number; ipv6: number; mdns: number } }
}
export type ConnectionFailure = 'configuration' | 'pairing' | 'signal_connect' | 'signal_ready' | 'signal_lost' | 'answer' | 'local_candidates' | 'remote_candidates' | 'ice_path' | 'udp_blocked' | 'no_public_candidate' | 'dtls' | 'datachannel' | 'authentication'

export function classifyConnectionFailure(snapshot: ConnectionSnapshot): ConnectionFailure {
  const { stage } = snapshot
  if (stage === 'configuration' || stage === 'pairing' || stage === 'authentication') return stage
  if (stage === 'signaling') return snapshot.socketOpen ? 'signal_ready' : 'signal_connect'
  if (stage === 'exchange') return snapshot.socketState === 'closed' ? 'signal_lost' : 'answer'
  if (!Object.values(snapshot.local).some(Boolean)) return 'local_candidates'
  if (!Object.values(snapshot.remote).some(Boolean)) return 'remote_candidates'
  if (detectUdpBlocked(snapshot)) {
    // Bidirectional silence alone cannot prove a local UDP block: when the desktop
    // published no public (srflx/prflx) candidate there was no hole-punch target at
    // all, and the same signature appears without any proxy on this device. Only
    // attribute to this device when a public candidate existed to punch through to.
    if (snapshot.remote.srflx + snapshot.remote.prflx > 0) return 'udp_blocked'
    return snapshot.remoteCandidatesDone ? 'no_public_candidate' : 'ice_path'
  }
  if (snapshot.iceState === 'failed') return 'ice_path'
  if (stage === 'dtls') return 'dtls'
  if (stage === 'channel') return 'datachannel'
  return 'ice_path'
}

/**
 * True when both ends have begun sending ICE probes yet neither side has received
 * anything: the UDP media path is dead in both directions. The usual cause is a local
 * proxy/VPN capturing UDP while TCP signaling (wss/443) keeps working, so pairing and
 * the offer/answer exchange succeed and only hole punching fails. Unlike a generic
 * `ice_path` failure (NAT/firewall that retrying may still beat), bidirectional 100%
 * packet loss cannot be repaired by retrying, so callers can fail over to a TCP
 * transport instead of burning the full ICE + Multi-Port budgets.
 *
 * `remoteTraffic.requestsSent > 0` requires the peer to have actually started checking,
 * so a merely lagging peer is not mistaken for a dead path.
 *
 * The signature is cause-agnostic: it also appears when the desktop published no
 * public (srflx/prflx) candidate and no pair can possibly work, with no proxy
 * involved. Attribute causes through `classifyConnectionFailure`, which combines
 * this predicate with the remote candidate composition; never treat this predicate
 * alone as evidence of a proxy/VPN.
 */
export function detectUdpBlocked(snapshot: ConnectionSnapshot): boolean {
  const { probes, remoteTraffic } = snapshot
  if (!remoteTraffic) return false
  return probes.sent >= 16 && probes.received === 0
    && remoteTraffic.requestsSent > 0 && remoteTraffic.requestsReceived === 0
}

export class WebRtcConnectionError extends Error {
  readonly diagnostics: ConnectionSnapshot
  constructor(message: string, diagnostics: ConnectionSnapshot) { super(message); this.name = 'WebRtcConnectionError'; this.diagnostics = diagnostics }
}

export class ConnectionDiagnostics {
  private pc?: RTCPeerConnection
  private channel?: RTCDataChannel
  private sampling = false
  private stopped = false
  private emittedStage = false
  private seen = { local: new Set<string>(), remote: new Set<string>() }
  private value: ConnectionSnapshot
  private change?: (snapshot: ConnectionSnapshot) => void
  private stageChange?: (stage: WebRtcConnectionStage) => void
  constructor(signalingUrl: string, change?: (snapshot: ConnectionSnapshot) => void, stageChange?: (stage: WebRtcConnectionStage) => void) {
    this.change = change; this.stageChange = stageChange
    const endpoint = new URL(signalingUrl); endpoint.search = ''; endpoint.hash = ''; endpoint.username = ''; endpoint.password = ''
    this.value = { stage: 'configuration', signalingUrl: endpoint.href, socketOpen: false, socketState: 'new',
      local: { host: 0, srflx: 0, prflx: 0 }, remote: { host: 0, srflx: 0, prflx: 0 },
      gatheringState: 'new', iceState: 'new', dtlsState: 'new', channelState: 'connecting',
      probes: { sent: 0, received: 0, pairs: 0 }, stunErrors: [], families: { local: { ipv4: 0, ipv6: 0, mdns: 0 }, remote: { ipv4: 0, ipv6: 0, mdns: 0 } } }
  }
  snapshot(): ConnectionSnapshot { return { ...this.value, traffic: this.value.traffic && { ...this.value.traffic }, remoteTraffic: this.value.remoteTraffic && { ...this.value.remoteTraffic }, families: this.value.families && { local: { ...this.value.families.local }, remote: { ...this.value.families.remote } }, local: { ...this.value.local }, remote: { ...this.value.remote }, probes: { ...this.value.probes }, stunErrors: this.value.stunErrors.map(item => ({ ...item })) } }
  private publish() { if (!this.stopped) this.change?.(this.snapshot()) }
  advance(stage: WebRtcConnectionStage) {
    if (this.stopped) return
    const before = WEBRTC_CONNECTION_STAGES.indexOf(this.value.stage), next = WEBRTC_CONNECTION_STAGES.indexOf(stage)
    if (next < before || (next === before && this.emittedStage)) return
    this.emittedStage = true
    this.value.stage = stage
    if (stage === 'signaling') this.value.socketState = 'connecting'
    this.stageChange?.(stage)
    this.publish()
  }
  attach(pc: RTCPeerConnection, channel: RTCDataChannel) { this.pc = pc; this.channel = channel; this.observe() }
  socketOpened() { this.value.socketOpen = true; this.value.socketState = 'open'; this.publish() }
  socketClosed() { this.value.socketOpen = false; this.value.socketState = 'closed'; this.publish() }
  candidate(side: 'local' | 'remote', candidate: string) {
    const type = candidate.match(/\btyp\s+(host|srflx|prflx)\b/)?.[1] as keyof Counts | undefined
    if (!type || this.seen[side].has(candidate)) return
    const address = candidate.trim().split(/\s+/)[4] || ''
    const family = address.endsWith('.local') ? 'mdns' : address.includes(':') ? 'ipv6' : 'ipv4'
    if (this.value.families) this.value.families[side][family]++
    this.seen[side].add(candidate); this.value[side][type]++; this.publish()
  }
  remoteSdp(sdp: string) { for (const line of sdp.split(/\r?\n/)) if (line.startsWith('a=candidate:')) this.candidate('remote', line.slice(2)) }
  stunError(url: string, code: number) {
    if (!url) return
    const server = url.split('?')[0].replace(/^(stuns?:).*@/, '$1').slice(0, 160)
    if (this.value.stunErrors.some(item => item.server === server && item.code === code)) return
    if (this.value.stunErrors.length < 8) this.value.stunErrors.push({ server, code })
    this.publish()
  }
  remoteTraffic(value: unknown) {
    const keys = ['requestsSent', 'requestsReceived', 'responsesSent', 'responsesReceived'] as const
    if (!value || typeof value !== 'object') return
    const traffic = value as Record<string, unknown>
    if (!keys.every(key => Number.isInteger(traffic[key]) && Number(traffic[key]) >= 0 && Number(traffic[key]) <= 1e9)) return
    this.value.remoteTraffic = Object.fromEntries(keys.map(key => [key, traffic[key]])) as IceTraffic
    this.publish()
  }
  remoteCandidatesEnded() {
    if (this.value.remoteCandidatesDone) return
    this.value.remoteCandidatesDone = true
    this.publish()
  }
  observe() {
    if (!this.pc || this.stopped) return
    this.value.gatheringState = this.pc.iceGatheringState
    this.value.iceState = this.pc.iceConnectionState
    const dtls = this.pc.sctp?.transport.state
    if (dtls && dtls !== 'new') this.value.dtlsState = dtls
    this.value.channelState = this.channel?.readyState || 'connecting'
    // ICE establishes reachability; DTLS and then SCTP/DCEP can still fail later.
    if (this.value.stage !== 'authentication' && ['connected', 'completed'].includes(this.value.iceState)) {
      if (this.value.dtlsState === 'connected' || this.pc.connectionState === 'connected') this.advance('channel')
      else this.advance('dtls')
    }
    this.publish()
  }
  async sample() {
    if (!this.pc || this.sampling || this.stopped) return
    this.sampling = true
    try {
      const stats = await this.pc.getStats()
      if (this.stopped) return
      const probes = { sent: 0, received: 0, pairs: 0 }
      const traffic: Partial<IceTraffic> = {}
      stats.forEach(item => {
        if (item.type === 'candidate-pair') {
          probes.pairs++; probes.sent += item.requestsSent || 0; probes.received += item.responsesReceived || 0
          for (const key of ['requestsSent', 'requestsReceived', 'responsesSent', 'responsesReceived'] as const) {
            if (typeof item[key] === 'number' && Number.isFinite(item[key]) && item[key] >= 0) traffic[key] = (traffic[key] || 0) + item[key]
          }
        }
        if (item.type === 'transport' && item.dtlsState) this.value.dtlsState = item.dtlsState
      })
      if (probes.pairs) this.value.probes = probes
      if (Object.keys(traffic).length) this.value.traffic = traffic
      this.observe()
    } catch { /* Some WebViews do not expose handshake stats. Keep observed events. */ }
    finally { this.sampling = false }
  }
  stop() { this.stopped = true; this.seen.local.clear(); this.seen.remote.clear() }
}
