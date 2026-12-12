import { detectUdpBlocked, WebRtcConnectionError, type ConnectionSnapshot, type WebRtcConnectionStage } from './connectionDiagnostics'
import { hasNativeUdpDirect, type DirectConnectionMode } from './directMode'
import { connectWebRtcDirect, type WebRtcConfigSummary, type WebRtcConnectionHandle } from './peerClient'
import { connectUdpMultiDirect } from './udpDirectClient'

const AUTO_WEBRTC_ICE_TIMEOUT_MS = 12000
const AUTO_WIFI_UDP_STAGGER_MS = 1200
const WINNER_STORAGE_PREFIX = 'workstep-p2p-winner:'

export type DirectTransportWinner = 'webrtc' | 'udp-multi'

const directWinnerMemory = new Map<string, DirectTransportWinner>()

function directWinnerKey(deviceId: string, cellular: boolean): string {
  return `${deviceId}:${cellular ? 'cellular' : 'wifi'}`
}

export function loadDirectWinner(deviceId: string, cellular: boolean): DirectTransportWinner | null {
  if (!deviceId) return null
  const key = directWinnerKey(deviceId, cellular)
  const inMem = directWinnerMemory.get(key)
  if (inMem) return inMem
  try {
    const raw = typeof sessionStorage !== 'undefined' ? sessionStorage.getItem(`${WINNER_STORAGE_PREFIX}${key}`) : null
    if (raw === 'webrtc' || raw === 'udp-multi') {
      directWinnerMemory.set(key, raw)
      return raw
    }
  } catch {
    /* ignore storage restrictions */
  }
  return null
}

export function rememberDirectWinner(deviceId: string, cellular: boolean, winner: DirectTransportWinner): void {
  if (!deviceId) return
  const key = directWinnerKey(deviceId, cellular)
  directWinnerMemory.set(key, winner)
  try {
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.setItem(`${WINNER_STORAGE_PREFIX}${key}`, winner)
    }
  } catch {
    /* ignore storage restrictions */
  }
}

export function clearDirectWinner(deviceId?: string): void {
  if (deviceId) {
    for (const net of ['cellular', 'wifi'] as const) {
      const key = `${deviceId}:${net}`
      directWinnerMemory.delete(key)
      try {
        if (typeof sessionStorage !== 'undefined') sessionStorage.removeItem(`${WINNER_STORAGE_PREFIX}${key}`)
      } catch { /* ignore */ }
    }
    return
  }
  directWinnerMemory.clear()
  try {
    if (typeof sessionStorage !== 'undefined') {
      const keys: string[] = []
      for (let i = 0; i < sessionStorage.length; i++) {
        const k = sessionStorage.key(i)
        if (k && k.startsWith(WINNER_STORAGE_PREFIX)) keys.push(k)
      }
      for (const k of keys) sessionStorage.removeItem(k)
    }
  } catch { /* ignore */ }
}

interface NavigatorWithConnection extends Navigator {
  connection?: { type?: string }
}

export function isCellularNetwork(): boolean {
  if (typeof navigator === 'undefined') return false
  const type = (navigator as NavigatorWithConnection).connection?.type
  return type === 'cellular'
}

export async function detectCellularNetwork(): Promise<boolean> {
  if (typeof navigator !== 'undefined') {
    const type = (navigator as NavigatorWithConnection).connection?.type
    if (type === 'cellular') return true
    if (type === 'wifi' || type === 'ethernet') return false
  }
  const native = typeof window !== 'undefined' ? window.WorkStepUdpDirect : undefined
  if (!native) return false
  return await new Promise<boolean>(resolve => {
    const prev = native.onmessage
    let done = false
    const finish = (value: boolean) => {
      if (done) return
      done = true
      clearTimeout(timer)
      if (native.onmessage === handler) native.onmessage = prev
      resolve(value)
    }
    const timer = setTimeout(() => finish(false), 150)
    const handler = (event: { data: string | ArrayBuffer }) => {
      if (typeof event.data === 'string' && event.data.startsWith('C')) {
        try {
          const ev = JSON.parse(event.data.slice(1)) as Record<string, unknown>
          if (ev.event === 'network') {
            finish(ev.transport === 'cellular')
            return
          }
        } catch {
          /* ignore */
        }
      }
      prev?.(event)
    }
    native.onmessage = handler
    try {
      native.postMessage(JSON.stringify({ cmd: 'network' }))
    } catch {
      finish(false)
    }
  })
}

function isFatalDirectError(error: unknown, signal?: AbortSignal): boolean {
  if (signal?.aborted) return true
  if (error instanceof DOMException && error.name === 'AbortError') return true
  const msg = error instanceof Error ? error.message : String(error)
  // Never mask authentication, pairing, offline device, or gateway signaling failures.
  return /Invalid device pairing key|Pairing failed|HTTP 40[134]|Device pairing configuration|offline|Signaling WebSocket|Signaling connection|Signaling error/i.test(msg)
}

function describeAttemptFailure(error: unknown) {
  return {
    error: error instanceof Error ? error.message : String(error),
    stage: error instanceof WebRtcConnectionError ? error.diagnostics.stage : undefined,
  }
}

export interface ConnectP2pDirectOptions {
  mode?: DirectConnectionMode
  deviceId: string
  pairKey: string
  signal?: AbortSignal
  onStage?: (stage: WebRtcConnectionStage) => void
  onDiagnostics?: (snapshot: ConnectionSnapshot) => void
  onDeviceConfig?: (config: WebRtcConfigSummary) => void
  connectWebRtc?: typeof connectWebRtcDirect
  connectUdpMulti?: typeof connectUdpMultiDirect
  cellularOverride?: boolean
  staggerMs?: number
}

export async function connectP2pDirect(options: ConnectP2pDirectOptions): Promise<WebRtcConnectionHandle> {
  const mode: DirectConnectionMode = options.mode || 'auto'
  const runWebRtc = options.connectWebRtc || connectWebRtcDirect
  const runUdpMulti = options.connectUdpMulti || connectUdpMultiDirect
  const base = {
    deviceId: options.deviceId,
    pairKey: options.pairKey,
    signal: options.signal,
    onStage: options.onStage,
    onDiagnostics: options.onDiagnostics,
    onDeviceConfig: options.onDeviceConfig,
  }

  if (mode === 'webrtc') {
    return await runWebRtc({ ...base, addressFamily: 'auto' })
  }
  if (mode === 'ipv6') {
    return await runWebRtc({ ...base, addressFamily: 'ipv6' })
  }
  if (mode === 'lan') {
    return await runWebRtc({ ...base, addressFamily: 'ipv4', testPath: 'lan' })
  }
  if (mode === 'udp-multi') {
    return await runUdpMulti(base)
  }

  // Browser without native Android UDP bridge: standard WebRTC only (parallel LAN + IPv6 + IPv4 ICE).
  if (!hasNativeUdpDirect()) {
    return await runWebRtc({ ...base, addressFamily: 'auto' })
  }

  // Android App Happy Eyeballs parallel race:
  // - On cellular (or when udp-multi won previously on this network): launch UDP Multi-Port + WebRTC immediately in parallel.
  // - On Wi-Fi/unknown otherwise: launch standard WebRTC FIRST (LAN+IPv6), then launch UDP Multi-Port after staggerMs.
  const cellular = options.cellularOverride ?? await detectCellularNetwork()
  const preferredWinner = options.staggerMs === undefined ? loadDirectWinner(options.deviceId, cellular) : null
  const startUdpFirst = cellular || preferredWinner === 'udp-multi'
  const staggerMs = startUdpFirst ? 0 : (options.staggerMs ?? AUTO_WIFI_UDP_STAGGER_MS)

  return await new Promise<WebRtcConnectionHandle>((resolve, reject) => {
    const webRtcAbort = new AbortController()
    const udpAbort = new AbortController()
    let settled = false
    let webRtcStarted = false
    let udpStarted = false
    let webRtcError: unknown = null
    let udpError: unknown = null
    let webRtcDone = false
    let udpDone = false
    let staggerTimer: ReturnType<typeof setTimeout> | null = null

    const clearStagger = () => {
      if (staggerTimer !== null) {
        clearTimeout(staggerTimer)
        staggerTimer = null
      }
    }

    const onExternalAbort = () => {
      if (settled) return
      settled = true
      clearStagger()
      webRtcAbort.abort()
      udpAbort.abort()
      reject(new DOMException('Connection cancelled', 'AbortError'))
    }

    if (options.signal?.aborted) {
      onExternalAbort()
      return
    }
    options.signal?.addEventListener('abort', onExternalAbort, { once: true })

    const finishSuccess = (winner: 'webrtc' | 'udp-multi', handle: WebRtcConnectionHandle) => {
      if (settled) {
        handle.close()
        return
      }
      settled = true
      clearStagger()
      options.signal?.removeEventListener('abort', onExternalAbort)
      if (winner === 'webrtc') udpAbort.abort()
      else webRtcAbort.abort()
      rememberDirectWinner(options.deviceId, cellular, winner)
      resolve(handle)
    }

    const finishError = (err: unknown) => {
      if (settled) return
      settled = true
      clearStagger()
      options.signal?.removeEventListener('abort', onExternalAbort)
      webRtcAbort.abort()
      udpAbort.abort()
      reject(err)
    }

    // Fast-fail when the UDP media path is provably dead in both directions. The
    // bidirectional-silence signature alone is not proof (it also appears when the
    // desktop published no public candidate), and while the desktop's trickle answer
    // may still deliver srflx candidates a path can still open. So fast-fail only
    // once the candidate set is final: the desktop already has a public candidate
    // (nothing left to wait for) or its candidate stream ended with no public
    // candidate (no hole-punch target can arrive). Two consecutive evidence frames
    // avoid acting on a transient in-flight state (the peer's ice_diagnostics
    // arrive ~1s apart, so a healthy path clears the signature well before this fires).
    let udpBlockedStreak = 0
    const DEAD_UDP_EVIDENCE_FRAMES = 2
    const watchDeadUdp = (snap: ConnectionSnapshot) => {
      if (settled) return
      if (!detectUdpBlocked(snap)) {
        udpBlockedStreak = 0
        return
      }
      const candidateSetFinal = snap.remote.srflx + snap.remote.prflx > 0 || snap.remoteCandidatesDone === true
      if (candidateSetFinal) {
        if (++udpBlockedStreak >= DEAD_UDP_EVIDENCE_FRAMES) {
          finishError(new WebRtcConnectionError('ICE direct hole-punching failed: no bidirectional UDP response', snap))
        }
      }
    }

    const maybeSettleAllFailed = () => {
      if (settled) return
      if (webRtcStarted && webRtcDone && udpStarted && udpDone) {
        const primary = cellular ? (udpError ?? webRtcError) : (webRtcError ?? udpError)
        const evidence = primary instanceof WebRtcConnectionError ? primary
          : [webRtcError, udpError].find(error => error instanceof WebRtcConnectionError)
        finishError(evidence instanceof WebRtcConnectionError
          ? new WebRtcConnectionError(describeAttemptFailure(primary).error, {
            ...evidence.diagnostics,
            attempts: { webrtc: describeAttemptFailure(webRtcError), 'udp-multi': describeAttemptFailure(udpError) },
          })
          : primary)
      }
    }

    const startUdp = () => {
      if (settled || udpStarted) return
      udpStarted = true
      clearStagger()
      void runUdpMulti({
        deviceId: options.deviceId,
        pairKey: options.pairKey,
        signal: udpAbort.signal,
        onStage: stage => { if (!settled) options.onStage?.(stage) },
        onDeviceConfig: cfg => { if (!settled) options.onDeviceConfig?.(cfg) },
      }).then(
        handle => finishSuccess('udp-multi', handle),
        err => {
          udpDone = true
          udpError = err
          if (settled) return
          if (isFatalDirectError(err, options.signal)) {
            finishError(err)
            return
          }
          maybeSettleAllFailed()
        },
      )
    }

    const startWebRtc = () => {
      if (settled || webRtcStarted) return
      webRtcStarted = true
      void runWebRtc({
        deviceId: options.deviceId,
        pairKey: options.pairKey,
        signal: webRtcAbort.signal,
        addressFamily: 'auto',
        iceTimeoutMs: AUTO_WEBRTC_ICE_TIMEOUT_MS,
        onStage: stage => { if (!settled) options.onStage?.(stage) },
        onDiagnostics: snap => { if (!settled) { options.onDiagnostics?.(snap); watchDeadUdp(snap) } },
        onDeviceConfig: cfg => { if (!settled) options.onDeviceConfig?.(cfg) },
      }).then(
        handle => finishSuccess('webrtc', handle),
        err => {
          webRtcDone = true
          webRtcError = err
          if (settled) return
          if (isFatalDirectError(err, options.signal)) {
            finishError(err)
            return
          }
          // WebRTC failed early (before stagger timer): start UDP Multi-Port immediately!
          if (!udpStarted) {
            startUdp()
          } else {
            maybeSettleAllFailed()
          }
        },
      )
    }

    if (startUdpFirst) {
      startUdp()
      startWebRtc()
    } else {
      startWebRtc()
      if (staggerMs <= 0) {
        startUdp()
      } else {
        staggerTimer = setTimeout(startUdp, staggerMs)
      }
    }
  })
}
