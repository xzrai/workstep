import type { ConnectionSnapshot, WebRtcConnectionStage } from './connectionDiagnostics'
import { hasNativeUdpDirect, type DirectConnectionMode } from './directMode'
import { connectWebRtcDirect, type WebRtcConfigSummary, type WebRtcConnectionHandle } from './peerClient'
import { connectUdpMultiDirect } from './udpDirectClient'

const AUTO_WEBRTC_ICE_TIMEOUT_MS = 12000
const AUTO_WIFI_UDP_STAGGER_MS = 1200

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
  // - On cellular: launch UDP Multi-Port FIRST, racing in parallel with standard WebRTC (IPv6+IPv4).
  // - On Wi-Fi/unknown: launch standard WebRTC FIRST (LAN+IPv6), then launch UDP Multi-Port in parallel after staggerMs.
  const cellular = options.cellularOverride ?? await detectCellularNetwork()
  const staggerMs = cellular ? 0 : (options.staggerMs ?? AUTO_WIFI_UDP_STAGGER_MS)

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

    const maybeSettleAllFailed = () => {
      if (settled) return
      if (webRtcStarted && webRtcDone && udpStarted && udpDone) {
        finishError(cellular ? (udpError ?? webRtcError) : (webRtcError ?? udpError))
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
        onDiagnostics: snap => { if (!settled) options.onDiagnostics?.(snap) },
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

    if (cellular) {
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
