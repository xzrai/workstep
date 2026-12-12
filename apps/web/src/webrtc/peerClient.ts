/**
 * Browser WebRTC peer lifecycle: pairs via signaling + STUN, enforces direct-only
 * non-relay candidate pairs, and establishes the multiplexed DataChannel.
 */

import { isWebRtcRemoteBrowser } from './webrtcLocation'
import { validWebRtcPairKey } from './pairingLink'
import { candidateMatchesFamily, candidateMatchesPath, filterSdpFamily, type AddressFamily, type DirectTestPath } from './addressFamily'
import {
  WEBRTC_PROXY_CHANNEL_LABEL,
  WebRtcTransportClient,
  verifyNonRelayCandidatePair,
  type DirectCandidateInfo,
} from './transportAdapter'

export const ICE_DISCONNECT_GRACE_MS = 8000
export const ICE_RESUME_GRACE_MS = 4000
import { ConnectionDiagnostics, WebRtcConnectionError, type ConnectionSnapshot, type WebRtcConnectionStage } from './connectionDiagnostics'
export { WEBRTC_CONNECTION_STAGES, type WebRtcConnectionStage, type WebRtcStageTiming } from './connectionDiagnostics'

export interface WebRtcConfigSummary {
  online: boolean
  device_id: string
  device_name: string
  stun_urls: string[]
  direct_only: boolean
  session_authorized?: boolean
  pair_key_salt: string
}

export interface WebRtcConnectionHandle {
  addressFamily?: string
  transportMode?: 'webrtc' | 'udp-multi'
  deviceId: string
  deviceName: string
  candidateInfo: DirectCandidateInfo
  transport: WebRtcTransportClient
  peerConnection: RTCPeerConnection | null
  close: () => void
  waitClosed: Promise<string>
}

export interface WebRtcPairResponse {
  session_id: string
  session_token: string
  p2p_ticket: string
  device_name: string
  stun_urls: string[]
}

const WEBRTC_CONFIG_CACHE_TTL_MS = 24 * 60 * 60 * 1000
const WEBRTC_CONFIG_STORAGE_PREFIX = 'workstep-p2p-config:'
const webrtcConfigCache = new Map<string, { config: WebRtcConfigSummary; cachedAt: number }>()

function configStorage(): Storage | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null
  } catch {
    return null
  }
}

function isUsableCachedConfig(value: unknown, deviceId: string): value is WebRtcConfigSummary {
  if (!value || typeof value !== 'object') return false
  const cfg = value as Partial<WebRtcConfigSummary>
  return cfg.online === true
    && typeof cfg.pair_key_salt === 'string'
    && cfg.pair_key_salt.length > 0
    && Array.isArray(cfg.stun_urls)
    && (!cfg.device_id || cfg.device_id === deviceId)
}

function saveWebRtcDeviceConfig(deviceId: string, config: WebRtcConfigSummary): void {
  const entry = {
    cachedAt: Date.now(),
    config: {
      online: true,
      device_id: config.device_id || deviceId,
      device_name: config.device_name || '',
      stun_urls: Array.isArray(config.stun_urls) ? [...config.stun_urls] : [],
      direct_only: Boolean(config.direct_only),
      pair_key_salt: config.pair_key_salt,
    },
  }
  webrtcConfigCache.set(deviceId, entry)
  try {
    configStorage()?.setItem(`${WEBRTC_CONFIG_STORAGE_PREFIX}${deviceId}`, JSON.stringify(entry))
  } catch {
    /* ignore storage quota or private-mode restrictions */
  }
}

function getCachedWebRtcDeviceConfig(deviceId: string): WebRtcConfigSummary | null {
  const now = Date.now()
  const entry = webrtcConfigCache.get(deviceId)
  if (entry) {
    if (now - entry.cachedAt < WEBRTC_CONFIG_CACHE_TTL_MS && isUsableCachedConfig(entry.config, deviceId)) {
      return entry.config
    }
    invalidateWebRtcDeviceConfigCache(deviceId)
    return null
  }
  try {
    const raw = configStorage()?.getItem(`${WEBRTC_CONFIG_STORAGE_PREFIX}${deviceId}`)
    if (!raw) return null
    const parsed = JSON.parse(raw) as { cachedAt?: unknown; config?: unknown }
    if (
      typeof parsed?.cachedAt === 'number'
      && now - parsed.cachedAt < WEBRTC_CONFIG_CACHE_TTL_MS
      && isUsableCachedConfig(parsed.config, deviceId)
    ) {
      webrtcConfigCache.set(deviceId, { config: parsed.config, cachedAt: parsed.cachedAt })
      return parsed.config
    }
    configStorage()?.removeItem(`${WEBRTC_CONFIG_STORAGE_PREFIX}${deviceId}`)
  } catch {
    /* ignore corrupt or restricted storage */
  }
  return null
}

export function invalidateWebRtcDeviceConfigCache(deviceId?: string): void {
  const storage = configStorage()
  if (deviceId) {
    webrtcConfigCache.delete(deviceId)
    try { storage?.removeItem(`${WEBRTC_CONFIG_STORAGE_PREFIX}${deviceId}`) } catch { /* ignore */ }
    return
  }
  webrtcConfigCache.clear()
  if (!storage) return
  try {
    const keys: string[] = []
    for (let i = 0; i < storage.length; i += 1) {
      const key = storage.key(i)
      if (key && key.startsWith(WEBRTC_CONFIG_STORAGE_PREFIX)) keys.push(key)
    }
    for (const key of keys) storage.removeItem(key)
  } catch {
    /* ignore storage restrictions */
  }
}

export async function fetchWebRtcDeviceConfig(
  deviceId: string,
  signal?: AbortSignal,
  options?: { useCache?: boolean },
): Promise<WebRtcConfigSummary> {
  if (options?.useCache) {
    const cached = getCachedWebRtcDeviceConfig(deviceId)
    if (cached) return cached
  }
  const response = await fetch(`/api/webrtc/config?device_id=${encodeURIComponent(deviceId)}`, {
    credentials: 'same-origin',
    signal,
  })
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}`)
  }
  const config = await response.json() as WebRtcConfigSummary
  if (config.online && config.pair_key_salt) {
    saveWebRtcDeviceConfig(deviceId, config)
  } else {
    invalidateWebRtcDeviceConfigCache(deviceId)
  }
  return config
}

async function computePairProof(salt: string, pairKey: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(`${salt}:${pairKey}`))
  return Array.from(new Uint8Array(digest), (value) => value.toString(16).padStart(2, '0')).join('')
}

export async function pairWebRtcDevice(options: {
  deviceId: string
  pairKey: string
  signal?: AbortSignal
  onDeviceConfig?: (config: WebRtcConfigSummary) => void
  onPairingStart?: () => void
}): Promise<WebRtcPairResponse> {
  const { deviceId, pairKey, signal, onDeviceConfig, onPairingStart } = options
  const cachedBefore = getCachedWebRtcDeviceConfig(deviceId)
  let config = cachedBefore ?? await fetchWebRtcDeviceConfig(deviceId, signal)
  let usedCachedConfig = cachedBefore !== null
  onDeviceConfig?.(config)
  if (!config.pair_key_salt) throw new Error('Device pairing configuration unavailable')

  onPairingStart?.()
  const submitPair = async (salt: string) => {
    const proof = await computePairProof(salt, pairKey)
    return await fetch('/api/webrtc/pair', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ device_id: deviceId, pair_proof: proof }),
      signal,
    })
  }

  let pairResponse = await submitPair(config.pair_key_salt)
  if (!pairResponse.ok) {
    invalidateWebRtcDeviceConfigCache(deviceId)
    if (usedCachedConfig && pairResponse.status === 403) {
      usedCachedConfig = false
      config = await fetchWebRtcDeviceConfig(deviceId, signal)
      onDeviceConfig?.(config)
      if (!config.pair_key_salt) throw new Error('Device pairing configuration unavailable')
      pairResponse = await submitPair(config.pair_key_salt)
    }
  }
  if (!pairResponse.ok) {
    const errBody = await pairResponse.json().catch(() => ({}))
    throw new Error(String((errBody as { detail?: string }).detail || `Pairing failed (${pairResponse.status})`))
  }
  return await pairResponse.json() as WebRtcPairResponse
}

export async function connectWebRtcDirect(options: {
  deviceId: string
  pairKey: string
  signal?: AbortSignal
  onStage?: (stage: WebRtcConnectionStage) => void
  onDiagnostics?: (snapshot: ConnectionSnapshot) => void
  onDeviceConfig?: (config: WebRtcConfigSummary) => void
  addressFamily?: AddressFamily
  testPath?: DirectTestPath
  iceTimeoutMs?: number
  multiPortProbe?: boolean
  onPortProbe?: (value: { sent: number; phase: string }) => void
}): Promise<WebRtcConnectionHandle> {
  const { deviceId, pairKey, signal, onStage, onDeviceConfig } = options
  const addressFamily = options.addressFamily || 'auto'
  const { testPath } = options
  const remotePath = testPath === 'lan' ? testPath : undefined
  if (!validWebRtcPairKey(pairKey)) throw new Error('Invalid device pairing key length or format')
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const signalingUrl = `${protocol}//${window.location.host}/ws/webrtc/client`
  const diagnostics = new ConnectionDiagnostics(signalingUrl, options.onDiagnostics, onStage)
  diagnostics.advance('configuration')
  const earlyFailure = (error: unknown): never => { const snapshot = diagnostics.snapshot(); diagnostics.stop(); throw new WebRtcConnectionError(error instanceof Error ? error.message : String(error), snapshot) }
  const pairData = await pairWebRtcDevice({
    deviceId,
    pairKey,
    signal,
    onDeviceConfig,
    onPairingStart: () => diagnostics.advance('pairing'),
  }).catch(earlyFailure)

  // Strictly forbid TURN servers; pure STUN + host direct candidates only.
  // LAN and IPv6-only modes rely on local/global host candidates directly and skip public IPv4 STUN timeouts.
  const stunUrls = (testPath === 'lan' || addressFamily === 'ipv6')
    ? []
    : (pairData.stun_urls || []).filter((url) => url.toLowerCase().startsWith('stun:'))
  const pc = new RTCPeerConnection({
    iceServers: stunUrls.length ? stunUrls.map((urls) => ({ urls })) : [],
    iceTransportPolicy: 'all',
  })
  const channel = pc.createDataChannel(WEBRTC_PROXY_CHANNEL_LABEL, { ordered: true })

  const wsUrl = `${protocol}//${window.location.host}/ws/webrtc/client?device_id=${encodeURIComponent(deviceId)}&token=${encodeURIComponent(pairData.session_token)}`
  diagnostics.attach(pc, channel)
  diagnostics.advance('signaling')
  const sigWs = new WebSocket(wsUrl)
  const diagnosticTimer = window.setInterval(() => { void diagnostics.sample() }, 500)
  const observeDiagnostics = () => diagnostics.observe()
  pc.onicegatheringstatechange = observeDiagnostics
  pc.onconnectionstatechange = observeDiagnostics
  pc.onicecandidateerror = event => diagnostics.stunError(event.url || '', event.errorCode || 0)
  const stopDiagnostics = () => { window.clearInterval(diagnosticTimer); diagnostics.stop(); pc.onicegatheringstatechange = null; pc.onconnectionstatechange = null; pc.onicecandidateerror = null; pc.sctp?.transport.removeEventListener('statechange', observeDiagnostics) }

  let closed = false
  let activeTransport: WebRtcTransportClient | null = null
  let disconnectTimer: number | null = null
  let deferredDisconnect = false
  let lastVisibleAt = Date.now()
  const clearDisconnectTimer = () => {
    if (disconnectTimer !== null) {
      window.clearTimeout(disconnectTimer)
      disconnectTimer = null
    }
  }
  let offerRetryTimers: number[] = []
  const clearOfferRetries = () => {
    for (const timer of offerRetryTimers) window.clearTimeout(timer)
    offerRetryTimers = []
  }
  const armDisconnectTimer = (delayMs: number) => {
    clearDisconnectTimer()
    disconnectTimer = window.setTimeout(() => {
      disconnectTimer = null
      if (closed || pc.iceConnectionState !== 'disconnected') return
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        deferredDisconnect = true
        return
      }
      const sinceVisible = Date.now() - lastVisibleAt
      if (sinceVisible < ICE_RESUME_GRACE_MS) {
        armDisconnectTimer(Math.max(100, ICE_RESUME_GRACE_MS - sinceVisible))
        return
      }
      activeTransport?.close()
      cleanup('disconnected')
    }, delayMs)
  }
  const onVisibilityOrResume = () => {
    if (closed) return
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
    lastVisibleAt = Date.now()
    if (deferredDisconnect || (pc.iceConnectionState === 'disconnected' && disconnectTimer === null)) {
      deferredDisconnect = false
      if (pc.iceConnectionState === 'disconnected') {
        armDisconnectTimer(ICE_RESUME_GRACE_MS)
      }
    }
  }
  let visibilityAttached = false
  const detachVisibility = () => {
    if (!visibilityAttached) return
    visibilityAttached = false
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', onVisibilityOrResume)
    }
    window.removeEventListener('workstep:resume', onVisibilityOrResume)
  }
  let notifyClosed!: (reason: string) => void
  const waitClosed = new Promise<string>((resolve) => {
    notifyClosed = resolve
  })

  const cleanup = (reason = 'closed') => {
    clearDisconnectTimer()
    clearOfferRetries()
    deferredDisconnect = false
    detachVisibility()
    if (closed) return
    closed = true
    stopDiagnostics()
    if (options.multiPortProbe && sigWs.readyState === WebSocket.OPEN) {
      try { sigWs.send(JSON.stringify({ type: 'bye' })) } catch { /* ignore */ }
    }
    try { sigWs.close() } catch { /* ignore */ }
    try { channel.close() } catch { /* ignore */ }
    try { pc.close() } catch { /* ignore */ }
    notifyClosed(reason)
  }

  signal?.addEventListener('abort', () => cleanup('aborted'), { once: true })

  async function abortable<T>(work: Promise<T>): Promise<T> {
    let abort: (() => void) | undefined
    try {
      return await Promise.race([work, new Promise<never>((_resolve, reject) => {
        abort = () => reject(new DOMException('Connection cancelled', 'AbortError'))
        if (signal?.aborted) abort()
        else signal?.addEventListener('abort', abort, { once: true })
      })])
    } finally {
      if (abort) signal?.removeEventListener('abort', abort)
    }
  }

  try {
    let sentOffer = false
    let remoteAnswerSeen = false
    let channelOpened = false
    const pendingCandidates: (RTCIceCandidate | null)[] = []
    // Candidates actually sent, in order. Replayed after an offer retry so the
    // daemon's replacement session receives the complete remote candidate set.
    const sentCandidates: RTCIceCandidate[] = []
    const emitCandidate = (candidate: RTCIceCandidate | null): boolean => {
      if (sigWs.readyState !== WebSocket.OPEN) return false
      if (candidate?.candidate && (!candidateMatchesFamily(candidate.candidate, addressFamily) || !candidateMatchesPath(candidate.candidate, testPath))) return false
      sigWs.send(JSON.stringify({
        type: 'ice_candidate',
        candidate: candidate?.candidate || null,
        sdpMid: candidate?.sdpMid ?? '0',
        sdpMLineIndex: candidate?.sdpMLineIndex ?? 0,
      }))
      return true
    }
    const sendCandidate = (candidate: RTCIceCandidate | null) => {
      if (emitCandidate(candidate) && candidate?.candidate) sentCandidates.push(candidate)
    }
    pc.onicecandidate = (event) => {
      if (event.candidate?.candidate) diagnostics.candidate('local', event.candidate.candidate)
      diagnostics.observe()
      if (event.candidate?.candidate && /\btyp\s+relay\b/i.test(event.candidate.candidate)) {
        cleanup('relay_not_allowed')
        return
      }
      if (!sentOffer) {
        pendingCandidates.push(event.candidate)
        return
      }
      sendCandidate(event.candidate)
    }

    // Overlap SDP offer generation and local host/STUN ICE gathering with signaling WebSocket setup.
    const offerReady = (async () => {
      const offer = await pc.createOffer()
      if (closed) return offer
      await pc.setLocalDescription(offer)
      pc.sctp?.transport.addEventListener('statechange', observeDiagnostics)
      return offer
    })()
    void offerReady.catch(() => undefined)

    await abortable(new Promise<void>((resolve, reject) => {
      sigWs.onopen = () => diagnostics.socketOpened()
      const timer = window.setTimeout(() => reject(new Error('Signaling connection timed out')), 10000)
      sigWs.onmessage = (event) => {
        try {
          const msg = JSON.parse(String(event.data)) as Record<string, unknown>
          if (msg.type === 'client_ready') {
            window.clearTimeout(timer)
            resolve()
          } else if (msg.type === 'error') {
            window.clearTimeout(timer)
            reject(new Error(String(msg.message || msg.code || 'Signaling error')))
          }
        } catch {
          /* ignore */
        }
      }
      sigWs.onerror = () => {
        window.clearTimeout(timer)
        reject(new Error('Signaling WebSocket error'))
      }
      sigWs.onclose = () => {
        diagnostics.socketClosed()
        window.clearTimeout(timer)
        reject(new Error('Signaling WebSocket closed'))
      }
    }))

    diagnostics.advance('exchange')
    const signalFailurePromise = new Promise<never>((_resolve, reject) => {
      sigWs.onerror = () => { if (diagnostics.snapshot().stage === 'exchange') reject(new Error('Signaling WebSocket error')) }
      sigWs.onclose = () => { diagnostics.socketClosed(); if (diagnostics.snapshot().stage === 'exchange') reject(new Error('Signaling WebSocket closed')) }
      let remoteDescriptionReady = Promise.resolve()
      sigWs.onmessage = (event) => {
        let msg: Record<string, unknown>
        try {
          msg = JSON.parse(String(event.data)) as Record<string, unknown>
        } catch {
          return
        }
        if (msg.type === 'answer' && typeof msg.sdp === 'string') {
          // A late duplicate answer (an offer retry supersedes the earlier session)
          // must never reset an already-open connection.
          if (channelOpened) return
          if (options.multiPortProbe && msg.ice_port_probe !== 1) {
            reject(new Error('webrtc_multi_desktop_update_required'))
            return
          }
          if (addressFamily !== 'auto' && msg.address_family !== addressFamily) {
            reject(new Error('Desktop does not support address-family tests; update desktop'))
            return
          }
          remoteAnswerSeen = true
          clearOfferRetries()
          diagnostics.remoteSdp(msg.sdp)
          remoteDescriptionReady = pc.setRemoteDescription({ type: 'answer', sdp: filterSdpFamily(msg.sdp, addressFamily, remotePath) })
            .then(() => { if (!closed) { diagnostics.advance('ice'); diagnostics.observe() } }, reject)
        } else if (msg.type === 'ice_diagnostics') {
          diagnostics.remoteTraffic(msg.traffic)
          const probe = msg.port_probe as { sent?: unknown; phase?: unknown } | undefined
          if (typeof probe?.sent === 'number' && typeof probe.phase === 'string') {
            options.onPortProbe?.({ sent: probe.sent, phase: probe.phase })
          }
        } else if (msg.type === 'ice_candidate') {
          const cand = typeof msg.candidate === 'string' ? msg.candidate : ''
          diagnostics.candidate('remote', cand)
          if (msg.candidate === null) diagnostics.remoteCandidatesEnded()
          if (/\btyp\s+relay\b/i.test(cand)) {
            reject(new Error('Relay candidate rejected in direct-only mode'))
            return
          }
          if (cand && (!candidateMatchesFamily(cand, addressFamily) || !candidateMatchesPath(cand, remotePath))) return
          remoteDescriptionReady = remoteDescriptionReady.then(() => pc.addIceCandidate(cand ? {
            candidate: cand,
            sdpMid: typeof msg.sdpMid === 'string' ? msg.sdpMid : undefined,
            sdpMLineIndex: typeof msg.sdpMLineIndex === 'number' ? msg.sdpMLineIndex : 0,
          } : undefined)).catch(() => undefined)
        } else if (msg.type === 'error') {
          reject(new Error(String(msg.message || msg.code || 'WebRTC signaling rejected')))
        }
      }
    })

    const channelOpenPromise = new Promise<void>((resolve, reject) => {
      const timeout = window.setTimeout(() => reject(new Error('WebRTC direct connection timed out')), options.iceTimeoutMs ?? 20000)
      channel.onopen = () => {
        channelOpened = true
        diagnostics.observe()
        diagnostics.advance('channel')
        window.clearTimeout(timeout)
        resolve()
      }
      channel.onerror = () => {
        window.clearTimeout(timeout)
        reject(new Error('WebRTC DataChannel failed'))
      }
      pc.oniceconnectionstatechange = () => {
        diagnostics.observe()
        if (pc.iceConnectionState === 'failed') {
          window.clearTimeout(timeout)
          reject(new Error('ICE direct hole-punching failed (no non-relay path available)'))
        }
      }
    })

    const offer = await abortable(offerReady)
    const localSdp = pc.localDescription?.sdp || offer.sdp || ''
    if (/\btyp\s+relay\b/i.test(localSdp)) {
      throw new Error('Relay candidate detected in local SDP')
    }
    sentOffer = true
    const offerPayload = JSON.stringify({ type: 'offer', sdp: filterSdpFamily(localSdp, addressFamily, testPath), trickle_answer: true, address_family: addressFamily,
      ...(options.multiPortProbe ? { ice_port_probe: 1 } : {}),
    })
    sigWs.send(offerPayload)
    for (const candidate of pendingCandidates) sendCandidate(candidate)

    // The offer can be silently swallowed while the desktop's signaling connection
    // is briefly dead (sleep, network switch, route flap): the gateway still holds
    // the stale registration and forwards into the void without error. Re-send the
    // identical offer on a fraction-of-budget schedule; the gateway re-attaches the
    // ticket and the daemon replaces the session for the same id, so replaying the
    // candidate history gives the replacement session the full remote state.
    const offerBudgetMs = options.iceTimeoutMs ?? 20000
    for (const fraction of [0.25, 0.55, 0.8]) {
      offerRetryTimers.push(window.setTimeout(() => {
        if (closed || remoteAnswerSeen || channelOpened) return
        if (sigWs.readyState !== WebSocket.OPEN) return
        try {
          sigWs.send(offerPayload)
          for (const candidate of sentCandidates) emitCandidate(candidate)
        } catch { /* the failure race reports a closed socket */ }
      }, Math.round(offerBudgetMs * fraction)))
    }

    await abortable(Promise.race([channelOpenPromise, signalFailurePromise]))

    // Enforce direct non-relay candidate pair check via browser getStats().
    let candidateInfo: DirectCandidateInfo | null = null
    for (let attempt = 0; attempt < 5; attempt++) {
      try {
        const stats = await pc.getStats()
        candidateInfo = verifyNonRelayCandidatePair(stats, testPath)
        break
      } catch (err) {
        if (err instanceof Error && /relay/i.test(err.message)) {
          throw err
        }
        await new Promise((r) => window.setTimeout(r, 80))
      }
    }
    if (!candidateInfo) {
      throw new Error('Unable to verify direct non-relay ICE candidate pair')
    }

    diagnostics.advance('authentication')
    const transport = new WebRtcTransportClient(channel)
    activeTransport = transport
    const ready = await transport.authenticate(pairData.p2p_ticket, pairKey)
    if (addressFamily !== 'auto' && ready.candidate_info?.address_family !== addressFamily) {
      transport.close()
      throw new Error('Unable to verify requested address family; update desktop')
    }

    stopDiagnostics()
    // Signaling can be closed once the direct peer connection is authenticated.
    if (!options.multiPortProbe) {
      try { sigWs.close() } catch { /* ignore */ }
    }

    if (!closed) {
      visibilityAttached = true
      if (typeof document !== 'undefined') {
        document.addEventListener('visibilitychange', onVisibilityOrResume)
      }
      window.addEventListener('workstep:resume', onVisibilityOrResume)
    }
    pc.oniceconnectionstatechange = () => {
      const state = pc.iceConnectionState
      if (state === 'connected' || state === 'completed') {
        deferredDisconnect = false
        clearDisconnectTimer()
        return
      }
      if (state === 'disconnected') {
        if (disconnectTimer === null && !closed) {
          armDisconnectTimer(ICE_DISCONNECT_GRACE_MS)
        }
        return
      }
      if (state === 'failed' || state === 'closed') {
        transport.close()
        cleanup(state)
      }
    }
    channel.onclose = () => {
      cleanup('channel_closed')
      transport.close()
    }
    channel.onerror = () => {
      cleanup('channel_error')
      transport.close()
    }

    return {
      addressFamily: String(ready.candidate_info?.address_family || ''),
      transportMode: 'webrtc',
      deviceId,
      deviceName: pairData.device_name || deviceId,
      candidateInfo,
      transport,
      peerConnection: pc,
      close: () => {
        transport.close()
        cleanup('user_closed')
      },
      waitClosed,
    }
  } catch (err) {
    await diagnostics.sample()
    diagnostics.observe()
    const snapshot = diagnostics.snapshot()
    cleanup('error')
    throw new WebRtcConnectionError(err instanceof Error ? err.message : String(err), snapshot)
  }
}

export function isWebRtcContextActive(): boolean {
  return isWebRtcRemoteBrowser()
}
