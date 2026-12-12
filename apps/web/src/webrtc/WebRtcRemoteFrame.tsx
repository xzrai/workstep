import { copyText } from '../utils/clipboard'
import { WebRtcDiagnostics } from './WebRtcDiagnostics'
import { WebRtcConnectionError, type ConnectionSnapshot } from './connectionDiagnostics'
import { connectionDiagnosticReport, connectionFailureMessage, translatedDiagnosticLabels } from './diagnosticPresentation'
import type { TKey } from '../i18n'
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { useI18n } from '../i18n'
import Button from '../components/Button'
import Spinner from '../components/Spinner'
import Field from '../components/Field'
import Icon from '../components/Icon'
import Input from '../components/Input'
import StatusBadge from '../components/StatusBadge'
import { useCompactLayout } from '../hooks/useCompactLayout'
import { useOverlay } from '../hooks/useOverlay'
import { useVisualViewport } from '../hooks/useVisualViewport'
import { connectP2pDirect } from './directConnector'
import { hasNativeUdpDirect, isDirectConnectionMode, loadDirectMode, saveDirectMode, type DirectConnectionMode } from './directMode'
import { fetchWebRtcDeviceConfig, type WebRtcConnectionHandle, type WebRtcStageTiming } from './peerClient'
import { WebRtcConnectionTimings } from './WebRtcConnectionTimings'
import { WebRtcReconnectDialog } from './WebRtcReconnectDialog'
import { installGlobalWebRtcTransport, shouldProxyWebRtcHttp, type WebRtcTransportClient } from './transportAdapter'
import { directConnectionLabelKey, formatLatencyDisplay, useWebRtcConnectionStore } from './webrtcConnectionStore'
import { isWebRtcRemoteBrowser, webrtcDeviceIdFromPath, webrtcWorkspacePath } from './webrtcLocation'
import { consumeWebRtcPairingLink, loadSessionPairKey, saveSessionPairKey, validWebRtcPairKey, PAIR_KEY_MIN_LENGTH, PAIR_KEY_MAX_LENGTH } from './pairingLink'
import '../components/GatewayConnectionStatus.css'
import './WebRtcRemoteFrame.css'
import { initializeAppearancePreferences } from '../utils/appearancePreferences'
import { clearDirectResourceCache, directMediaResourceUrl } from './useDirectResource'
import { takeBootstrapConnection, publishDirectConnection } from './bootstrapConnection'

const AUTO_RECONNECT_DELAYS_MS = [1000, 2000, 4000, 8000] as const
export const WEBRTC_HEARTBEAT_INTERVAL_MS = 10000
export const WEBRTC_HEARTBEAT_TIMEOUT_MS = 5000
export const WEBRTC_HEARTBEAT_MISS_LIMIT = 3
export const WEBRTC_NET_CHANGE_PROBE_TIMEOUT_MS = 1500
export const WEBRTC_RESUME_PROBE_TIMEOUT_MS = 800
export const WEBRTC_RESUME_PROBE_RETRY_TIMEOUT_MS = 2000
const RECONNECT_STATUS_MS = 3000
const RECONNECT_DIALOG_MS = 10000

function reportDirectState(handle: WebRtcConnectionHandle, detail: { reason: string } | { elapsedMs: number }) {
  try {
    window.WorkStepAndroid?.postMessage(JSON.stringify({
      type: 'p2p-state', mode: handle.transportMode || 'webrtc', connected: 'elapsedMs' in detail, ...detail,
    }))
  } catch { /* A detached native bridge must not interrupt recovery. */ }
}

type NetworkConnectionEventTarget = Navigator & {
  connection?: EventTarget & { type?: string }
}

export default function WebRtcRemoteFrame({ children }: { children: ReactNode }) {
  const { t } = useI18n()
  const translate = useRef(t)
  useEffect(()=>{translate.current=t},[t])
  const active = isWebRtcRemoteBrowser()
  const deviceId = active ? webrtcDeviceIdFromPath() : ''
  const compact = useCompactLayout(active)
  const compactRef = useRef(compact)
  useEffect(() => { compactRef.current = compact }, [compact])

  const [deviceName, setDeviceName] = useState(deviceId)
  const [deviceOnline, setDeviceOnline] = useState<boolean | null>(null)
  const [pairKey, setPairKey] = useState(() => { consumeWebRtcPairingLink(); return loadSessionPairKey(deviceId) })
  const [directMode, setDirectMode] = useState<DirectConnectionMode>(() => loadDirectMode(deviceId))
  const directModeRef = useRef<DirectConnectionMode>(directMode)
  useEffect(() => { directModeRef.current = directMode }, [directMode])
  const [showKey, setShowKey] = useState(false)
  const [phase, setPhase] = useState<'idle' | 'connecting' | 'connected' | 'reconnecting' | 'reconnectFailed' | 'error'>('idle')
  const [errorText, setErrorText] = useState('')
  const [copyStatus, setCopyStatus] = useState('')
  const [originalError, setOriginalError] = useState('')
  const [diagnostics, setDiagnostics] = useState<ConnectionSnapshot | null>(null)
  const [progress, setProgress] = useState<{ timings: WebRtcStageTiming[]; startedAt: number } | null>(null)
  const [reconnectTiming, setReconnectTiming] = useState<{ startedAt: number; endedAt?: number } | null>(null)
  const [handle, setHandle] = useState<WebRtcConnectionHandle | null>(null)
  const [softReloadNonce, setSoftReloadNonce] = useState(0)
  const [feedback, setFeedback] = useState<'silent' | 'status' | 'dialog'>('silent')
  const latencyMs = useWebRtcConnectionStore((state) => state.latencyMs)
  const reconnectActive = compact && (phase === 'reconnecting' || phase === 'reconnectFailed')
  const showReconnectDialog = reconnectActive && (phase === 'reconnectFailed' || feedback === 'dialog')
  const showWorkspace = reconnectActive || (handle !== null && (phase === 'connected' || phase === 'reconnecting'))
  const pairing = active && !showWorkspace
  const pairingBusy = phase === 'connecting' || phase === 'reconnecting'
  const failed = phase === 'error' || phase === 'reconnectFailed'
  const pairingDialogRef = useRef<HTMLDivElement>(null)

  const handleRef = useRef<WebRtcConnectionHandle | null>(null)
  const connectAbortRef = useRef<AbortController | null>(null)
  const restoreTransportRef = useRef<(() => void) | null>(null)
  const blobCacheRef = useRef(new Map<string, string>())
  const connectAttemptRef = useRef(0)
  const manualDisconnectedRef = useRef(false)
  const hasConnectedRef = useRef(false)
  const autoRetryCountRef = useRef(0)
  const reconnectTimerRef = useRef<number | null>(null)
  const reconnectStoppedRef = useRef(false)
  const isConnectingRef = useRef(false)
  const periodicProbeInFlightRef = useRef(false)
  const netProbeInFlightRef = useRef(false)
  const resumeProbeInFlightRef = useRef(false)
  const resumeGateRef = useRef<Promise<void> | null>(null)
  const missedPingsRef = useRef(0)
  const recoveryStarted = useRef<number | null>(null)
  const connectedAtRef = useRef(0)
  const mountedRef = useRef(true)
  const pendingBackgroundReconnectRef = useRef(false)

  // Count visible recovery time across automatic attempts, including backoff.
  useLayoutEffect(() => {
    if (phase !== 'reconnecting') {
      setFeedback(phase === 'reconnectFailed' ? 'dialog' : 'silent')
      return
    }
    let status: number | undefined
    let dialog: number | undefined
    const clear = () => {
      window.clearTimeout(status)
      window.clearTimeout(dialog)
    }
    const update = () => {
      clear()
      if (document.visibilityState === 'hidden') {
        setFeedback('silent')
        return
      }
      status = window.setTimeout(() => setFeedback(current => current === 'dialog' ? current : 'status'), RECONNECT_STATUS_MS)
      dialog = window.setTimeout(() => setFeedback('dialog'), RECONNECT_DIALOG_MS)
    }
    update()
    document.addEventListener('visibilitychange', update)
    return () => {
      clear()
      document.removeEventListener('visibilitychange', update)
    }
  }, [phase])

  const clearReconnectTimer = useCallback(() => {
    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current)
      reconnectTimerRef.current = null
    }
  }, [])

  const releaseConnection = useCallback(() => {
    handleRef.current?.close()
    handleRef.current = null
  }, [])

  const teardownTransport = useCallback((keepWorkspace = false) => {
    clearReconnectTimer()
    pendingBackgroundReconnectRef.current = false
    releaseConnection()
    reconnectStoppedRef.current = keepWorkspace
    // A mounted workbench must keep routing background requests through the direct transport.
    if (!keepWorkspace) {
      recoveryStarted.current = null
      setReconnectTiming(null)
      restoreTransportRef.current?.()
      restoreTransportRef.current = null
      for (const blobUrl of blobCacheRef.current.values()) URL.revokeObjectURL(blobUrl)
      blobCacheRef.current.clear()
      clearDirectResourceCache()
    }
    missedPingsRef.current = 0
    periodicProbeInFlightRef.current = false
    netProbeInFlightRef.current = false
    resumeProbeInFlightRef.current = false
    resumeGateRef.current = null
    setHandle(null)
    useWebRtcConnectionStore.setState({
      connected: false,
      reconnecting: false,
      latencyMs: null,
      deviceName: '',
      transportMode: undefined,
      addressFamily: '',
      testedPath: undefined,
    })
  }, [clearReconnectTimer, releaseConnection])

  const cancelPairing = () => {
    manualDisconnectedRef.current = true
    hasConnectedRef.current = false
    connectAttemptRef.current += 1
    connectAbortRef.current?.abort()
    isConnectingRef.current = false
    setShowKey(false)
    setErrorText('')
    setCopyStatus('')
    setOriginalError('')
    setPhase('idle')
    setProgress(null)
    if (!pairingBusy) window.WorkStepP2p?.postMessage('settings')
  }
  useOverlay(pairing, cancelPairing, pairingDialogRef, false, true, pairingDialogRef)
  useVisualViewport(pairing)

  const startConnect = useCallback(async function startConnect(
    secret: string,
    options?: { isAutoReconnect?: boolean },
  ) {
    const trimmed = secret.trim()
    const isAutoReconnect = Boolean(options?.isAutoReconnect)
    if (!deviceId || !validWebRtcPairKey(trimmed)) return

    manualDisconnectedRef.current = false
    reconnectStoppedRef.current = false
    pendingBackgroundReconnectRef.current = false
    clearReconnectTimer()
    if (!isAutoReconnect) {
      autoRetryCountRef.current = 0
    }
    const attempt = ++connectAttemptRef.current
    connectAbortRef.current?.abort()
    const connectionAbort = new AbortController()
    connectAbortRef.current = connectionAbort
    isConnectingRef.current = true
    if (isAutoReconnect || hasConnectedRef.current) {
      releaseConnection()
    } else {
      teardownTransport()
    }
    if (hasConnectedRef.current) {
      recoveryStarted.current ??= performance.now()
      setReconnectTiming({ startedAt: performance.now() })
      setPhase('reconnecting')
    } else setPhase('connecting')
    useWebRtcConnectionStore.setState((prev) => ({
      connected: false,
      reconnecting: hasConnectedRef.current,
      latencyMs: null,
      deviceName: prev.deviceName,
    }))
    setErrorText('')
    setCopyStatus('')
    setOriginalError('')
    setDiagnostics(null)
    setProgress(null)
    let timings: WebRtcStageTiming[] = []
    let stageStartedAt = performance.now()
    const finishStage = (now: number) => {
      const last = timings.at(-1)
      if (last) timings = [...timings.slice(0, -1), { ...last, durationMs: now - stageStartedAt }]
    }
    const failConnection = (message: string, requiresPairing = false) => {
      const keepWorkspace = !requiresPairing && compactRef.current && hasConnectedRef.current && Boolean(loadSessionPairKey(deviceId))
      hasConnectedRef.current = keepWorkspace
      teardownTransport(keepWorkspace)
      if (keepWorkspace) {
        const endedAt = performance.now()
        setReconnectTiming(current => current && { ...current, endedAt })
      }
      setPhase(keepWorkspace ? 'reconnectFailed' : 'error')
      setErrorText(message)
    }

    const scheduleReconnect = () => {
      if (!mountedRef.current || manualDisconnectedRef.current || connectAttemptRef.current !== attempt) return
      const saved = loadSessionPairKey(deviceId)
      const retryIdx = autoRetryCountRef.current
      if (!saved || retryIdx >= AUTO_RECONNECT_DELAYS_MS.length) {
        failConnection(translate.current('webrtcP2p.disconnected'))
        return
      }
      autoRetryCountRef.current = retryIdx + 1
      const startedAt = performance.now()
      recoveryStarted.current ??= startedAt
      setReconnectTiming(current => current && current.endedAt === undefined ? current : { startedAt })
      setPhase('reconnecting')
      setProgress(null)
      useWebRtcConnectionStore.setState((prev) => ({
        connected: false,
        reconnecting: true,
        latencyMs: null,
        deviceName: prev.deviceName,
      }))
      reconnectTimerRef.current = window.setTimeout(() => {
        reconnectTimerRef.current = null
        if (!mountedRef.current || manualDisconnectedRef.current || connectAttemptRef.current !== attempt) return
        if (document.visibilityState === 'hidden') {
          pendingBackgroundReconnectRef.current = true
          return
        }
        void startConnect(saved, { isAutoReconnect: true })
      }, AUTO_RECONNECT_DELAYS_MS[retryIdx])
    }

    try {
      const nextHandle = takeBootstrapConnection(deviceId) ?? await connectP2pDirect({
        mode: directModeRef.current,
        deviceId, pairKey: trimmed, signal: connectionAbort.signal,
        onDiagnostics: snapshot => { if (mountedRef.current && attempt === connectAttemptRef.current) setDiagnostics(snapshot) },
        onDeviceConfig: (config) => {
          if (!mountedRef.current || attempt !== connectAttemptRef.current) return
          setDeviceOnline(config.online)
          if (config.device_name) setDeviceName(config.device_name)
        },
        onStage: (stage) => {
          if (!mountedRef.current || attempt !== connectAttemptRef.current || timings.some(item => item.stage === stage)) return
          const now = performance.now()
          finishStage(now)
          stageStartedAt = now
          timings = [...timings, { stage, durationMs: 0 }]
          setProgress({ timings, startedAt: stageStartedAt })
        },
      })
      if (!mountedRef.current || attempt !== connectAttemptRef.current) {
        nextHandle.close()
        return
      }
      isConnectingRef.current = false
      autoRetryCountRef.current = 0
      hasConnectedRef.current = true
      missedPingsRef.current = 0
      periodicProbeInFlightRef.current = false
      netProbeInFlightRef.current = false
      resumeProbeInFlightRef.current = false
      resumeGateRef.current = null
      connectedAtRef.current = Date.now()
      if (trimmed) {
        saveSessionPairKey(deviceId, trimmed)
      }
      const initialLatency = nextHandle.candidateInfo.rttMs !== null && Number.isFinite(nextHandle.candidateInfo.rttMs)
        ? Math.max(0, Math.round(nextHandle.candidateInfo.rttMs))
        : null
      const waitForReconnectTransport = (signal?: AbortSignal): Promise<WebRtcTransportClient | null> => {
        if (handleRef.current?.transport.isOpen) return Promise.resolve(handleRef.current.transport)
        if (!mountedRef.current || manualDisconnectedRef.current || reconnectStoppedRef.current) return Promise.resolve(null)
        const saved = loadSessionPairKey(deviceId)
        if (!saved) return Promise.resolve(null)
        if (!isConnectingRef.current && reconnectTimerRef.current === null) {
          if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
            pendingBackgroundReconnectRef.current = true
          } else {
            void startConnect(saved, { isAutoReconnect: true })
          }
        }
        return new Promise((resolve, reject) => {
          let unsubscribe = () => {}
          const finish = (transport: WebRtcTransportClient | null, error?: Error) => {
            window.clearTimeout(timer)
            unsubscribe()
            signal?.removeEventListener('abort', onAbort)
            if (error) reject(error)
            else resolve(transport)
          }
          const onAbort = () => finish(null, new DOMException('The operation was aborted.', 'AbortError'))
          const timer = window.setTimeout(() => finish(null), 15000)
          const check = () => {
            if (!mountedRef.current || manualDisconnectedRef.current) { finish(null); return }
            const state = useWebRtcConnectionStore.getState()
            if (state.connected && !state.reconnecting && handleRef.current?.transport.isOpen) {
              finish(handleRef.current.transport)
              return
            }
            if (!state.connected && !state.reconnecting && !isConnectingRef.current && reconnectTimerRef.current === null) {
              finish(null)
            }
          }
          unsubscribe = useWebRtcConnectionStore.subscribe(check)
          signal?.addEventListener('abort', onAbort, { once: true })
          if (signal?.aborted) onAbort()
          else check()
        })
      }
      restoreTransportRef.current?.()
      restoreTransportRef.current = installGlobalWebRtcTransport(
        nextHandle.transport,
        waitForReconnectTransport,
        () => resumeGateRef.current,
      )
      handleRef.current = nextHandle
      publishDirectConnection(nextHandle)
      reportDirectState(nextHandle, {
        elapsedMs: recoveryStarted.current === null ? 0 : Math.round(performance.now() - recoveryStarted.current),
      })
      recoveryStarted.current = null
      setDeviceName(nextHandle.deviceName)
      setDeviceOnline(true)
      setHandle(nextHandle)
      setPhase('connected')
      setReconnectTiming(null)
      setProgress(null)
      useWebRtcConnectionStore.setState({
        connected: true,
        reconnecting: false,
        latencyMs: initialLatency,
        deviceName: nextHandle.deviceName,
        transportMode: nextHandle.transportMode,
        addressFamily: nextHandle.addressFamily || '',
        testedPath: nextHandle.candidateInfo.testedPath,
      })
      if(!isAutoReconnect)void initializeAppearancePreferences()
      if (isAutoReconnect) {
        window.dispatchEvent(new Event('workstep:resume'))
      }

      void nextHandle.waitClosed.then((reason) => {
        if (!mountedRef.current || attempt !== connectAttemptRef.current || manualDisconnectedRef.current) return
        if (reason === 'user_closed') return
        reportDirectState(nextHandle, { reason })
        console.warn('[P2P] direct connection closed:', reason, { mode: nextHandle.transportMode || 'webrtc' })
        if (reason === 'relay_not_allowed') {
          failConnection(translate.current('webrtcP2p.relayRejected'))
          return
        }
        releaseConnection()
        // When the page is hidden in Android/iOS background, defer reconnecting until
        // the user returns so we do not burn retry attempts against suspended sockets.
        if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
          pendingBackgroundReconnectRef.current = true
          useWebRtcConnectionStore.setState((prev) => ({
            ...prev,
            connected: false,
            reconnecting: false,
            latencyMs: null,
          }))
          return
        }
        scheduleReconnect()
      })
    } catch (err) {
      if (!mountedRef.current || attempt !== connectAttemptRef.current) return
      isConnectingRef.current = false
      const original = err instanceof Error ? err.message : String(err)
      setOriginalError(original)
      const mapped = original === 'udp_multi_native_required'
        ? translate.current('webrtcP2p.udpDirectNativeRequired')
        : original === 'udp_direct_desktop_update_required'
          ? translate.current('webrtcP2p.udpDirectDesktopUpdateRequired')
          : original
      const msg = err instanceof WebRtcConnectionError ? connectionFailureMessage(err.diagnostics, mapped, translatedDiagnosticLabels(key => translate.current(key as TKey))) : mapped
      if (err instanceof WebRtcConnectionError) setDiagnostics(err.diagnostics)
      const requiresPairing = /^invalid (?:device )?pairing key$/i.test(original)
      if (isAutoReconnect && !requiresPairing && !/relay/i.test(msg) && loadSessionPairKey(deviceId)
        && autoRetryCountRef.current < AUTO_RECONNECT_DELAYS_MS.length) {
        releaseConnection()
        scheduleReconnect()
        return
      }
      finishStage(performance.now())
      if (timings.length) setProgress({ timings, startedAt: stageStartedAt })
      if (requiresPairing && loadSessionPairKey(deviceId) === trimmed) saveSessionPairKey(deviceId, '')
      failConnection(/relay/i.test(msg) ? translate.current('webrtcP2p.relayRejected') : msg, requiresPairing)
    }
  }, [clearReconnectTimer, deviceId, releaseConnection, teardownTransport])

  // Adopt a connection from the bootstrap page before the first pairing UI can paint.
  useLayoutEffect(() => {
    mountedRef.current = true
    if (!active || !deviceId) return
    let mounted = true
    manualDisconnectedRef.current = false
    hasConnectedRef.current = false
    autoRetryCountRef.current = 0
    const configAbort = new AbortController()
    const savedKey = loadSessionPairKey(deviceId)
    if (savedKey) {
      void startConnect(savedKey)
    } else void fetchWebRtcDeviceConfig(deviceId, configAbort.signal).then((cfg) => {
      if (!mounted) return
      setDeviceOnline(cfg.online)
      if (cfg.device_name) setDeviceName(cfg.device_name)
    }).catch(() => undefined)

    return () => {
      mounted = false
      configAbort.abort()
      mountedRef.current = false
      isConnectingRef.current = false
      connectAttemptRef.current += 1
      connectAbortRef.current?.abort()
      teardownTransport()
    }
  }, [active, deviceId, startConnect, teardownTransport])

  const runPingProbe = useCallback(async (timeoutMs: number, trigger: 'periodic' | 'network' | 'resume' | 'soft-reload') => {
    const current = handleRef.current
    if (!current || !current.transport.isOpen || isConnectingRef.current || manualDisconnectedRef.current) {
      return
    }
    const networkChange = trigger === 'network'
    const fastReconnect = trigger === 'resume' || trigger === 'soft-reload'
    if (netProbeInFlightRef.current || resumeProbeInFlightRef.current) return
    const lockRef = networkChange
      ? netProbeInFlightRef
      : fastReconnect
        ? resumeProbeInFlightRef
        : periodicProbeInFlightRef
    if (lockRef.current) return
    lockRef.current = true
    try {
      const retryTimeoutMs = trigger === 'resume' ? WEBRTC_RESUME_PROBE_RETRY_TIMEOUT_MS : timeoutMs
      const measuredMs = await current.transport.ping(timeoutMs).catch((error: unknown) => {
        if ((!networkChange && trigger !== 'resume') || handleRef.current !== current || !current.transport.isOpen) {
          throw error
        }
        return current.transport.ping(retryTimeoutMs)
      })
      if (!mountedRef.current || handleRef.current !== current) return
      missedPingsRef.current = 0
      useWebRtcConnectionStore.setState((prev) => (prev.connected ? { latencyMs: measuredMs } : prev))
    } catch {
      if (!mountedRef.current || handleRef.current !== current || manualDisconnectedRef.current) return
      if (document.visibilityState === 'hidden') return
      if (!networkChange && !fastReconnect && (netProbeInFlightRef.current || resumeProbeInFlightRef.current)) return
      missedPingsRef.current += 1
      if (networkChange || fastReconnect || missedPingsRef.current >= WEBRTC_HEARTBEAT_MISS_LIMIT) {
        reportDirectState(current, { reason: 'ping_timeout' })
        console.warn('[P2P] ping probe triggered reconnect', {
          networkChange,
          fastReconnect,
          missed: missedPingsRef.current,
          mode: current.transportMode || 'webrtc',
        })
        missedPingsRef.current = 0
        const saved = loadSessionPairKey(deviceId)
        if (saved) {
          void startConnect(saved, { isAutoReconnect: true })
        }
      }
    } finally {
      if (handleRef.current === current) lockRef.current = false
    }
  }, [deviceId, startConnect])

  // Measure live RTT immediately upon connect and every 10s while the tab stays visible.
  useEffect(() => {
    if (!active || phase !== 'connected' || !handle) return
    void runPingProbe(WEBRTC_HEARTBEAT_TIMEOUT_MS, 'periodic')
    const timerId = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      void runPingProbe(WEBRTC_HEARTBEAT_TIMEOUT_MS, 'periodic')
    }, WEBRTC_HEARTBEAT_INTERVAL_MS)
    return () => window.clearInterval(timerId)
  }, [active, handle, phase, runPingProbe])

  // Auto-reconnect when mobile network switches or browser returns to foreground.
  useEffect(() => {
    if (!active || !deviceId) return
    const triggerRecover = (isNetworkEvent: boolean) => {
      if (manualDisconnectedRef.current) return
      if (document.visibilityState === 'hidden') return
      const saved = loadSessionPairKey(deviceId)
      if (!saved) return
      if (pendingBackgroundReconnectRef.current || (!isNetworkEvent && reconnectTimerRef.current !== null)) {
        pendingBackgroundReconnectRef.current = false
        clearReconnectTimer()
        autoRetryCountRef.current = 0
        void startConnect(saved, { isAutoReconnect: hasConnectedRef.current })
        return
      }
      if (isConnectingRef.current || reconnectTimerRef.current !== null) return
      const current = handleRef.current
      if (
        !current
        || !current.transport.isOpen
        || current.peerConnection?.iceConnectionState === 'failed'
        || current.peerConnection?.iceConnectionState === 'closed'
      ) {
        void startConnect(saved, { isAutoReconnect: hasConnectedRef.current })
        return
      }
      if (!isNetworkEvent && Date.now() - connectedAtRef.current < 500) {
        return
      }
      if (!resumeGateRef.current) {
        const probe = isNetworkEvent
          ? runPingProbe(WEBRTC_NET_CHANGE_PROBE_TIMEOUT_MS, 'network')
          : runPingProbe(WEBRTC_RESUME_PROBE_TIMEOUT_MS, 'resume')
        const gate = probe.finally(() => {
          if (resumeGateRef.current === gate) resumeGateRef.current = null
        })
        resumeGateRef.current = gate
      }
    }
    const onNetworkChange = () => triggerRecover(true)
    const onTransferDisconnect = () => {
      if (manualDisconnectedRef.current || isConnectingRef.current || reconnectTimerRef.current !== null) return
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        pendingBackgroundReconnectRef.current = true
        return
      }
      const saved = loadSessionPairKey(deviceId)
      if (saved) void startConnect(saved, { isAutoReconnect: true })
    }
    const onResume = () => triggerRecover(false)
    const onSoftReload = (event: Event) => {
      if (manualDisconnectedRef.current || !hasConnectedRef.current || !handleRef.current) return
      const detail = (event as CustomEvent<{ handled?: boolean }>).detail
      if (detail && typeof detail === 'object') detail.handled = true
      for (const blobUrl of blobCacheRef.current.values()) {
        URL.revokeObjectURL(blobUrl)
      }
      blobCacheRef.current.clear()
      clearDirectResourceCache()
      const current = handleRef.current
      if (!current.transport.isOpen) {
        const saved = loadSessionPairKey(deviceId)
        if (saved && !isConnectingRef.current) {
          void startConnect(saved, { isAutoReconnect: true })
        }
      } else if (!resumeGateRef.current) {
        const gate = runPingProbe(WEBRTC_RESUME_PROBE_TIMEOUT_MS, 'soft-reload').finally(() => {
          if (resumeGateRef.current === gate) resumeGateRef.current = null
        })
        resumeGateRef.current = gate
      }
      setSoftReloadNonce(n => n + 1)
    }
    const onVisible = () => {
      if (document.visibilityState === 'visible') onResume()
    }
    const connection = (navigator as NetworkConnectionEventTarget).connection
    const normalizeConnectionType = (raw: unknown): string => {
      if (typeof raw !== 'string') return ''
      const value = raw.trim().toLowerCase()
      return value === 'unknown' ? '' : value
    }
    let lastConnectionType = normalizeConnectionType(connection?.type)
    const onConnectionChange = () => {
      if (connection && 'type' in connection) {
        const nextType = normalizeConnectionType(connection.type)
        // Android WebView fires connection 'change' whenever downlink/rtt estimates fluctuate
        // without changing the actual network interface; ignore missing/unknown/none/same-type jitter.
        if (!nextType) return
        if (nextType === 'none') {
          lastConnectionType = nextType
          return
        }
        if (lastConnectionType && nextType === lastConnectionType) return
        lastConnectionType = nextType
      }
      onNetworkChange()
    }
    window.addEventListener('online', onNetworkChange)
    window.addEventListener('workstep:webrtc-reconnect', onTransferDisconnect)
    window.addEventListener('workstep:resume', onResume)
    window.addEventListener('workstep:soft-reload', onSoftReload)
    document.addEventListener('visibilitychange', onVisible)
    connection?.addEventListener?.('change', onConnectionChange)
    return () => {
      window.removeEventListener('online', onNetworkChange)
      window.removeEventListener('workstep:webrtc-reconnect', onTransferDisconnect)
      window.removeEventListener('workstep:resume', onResume)
      window.removeEventListener('workstep:soft-reload', onSoftReload)
      document.removeEventListener('visibilitychange', onVisible)
      connection?.removeEventListener?.('change', onConnectionChange)
    }
  }, [active, clearReconnectTimer, deviceId, runPingProbe, startConnect])

  // Keep audio/video seekable through the worker; images retain authenticated Blob loading.
  useEffect(() => {
    if (!active || phase !== 'connected' || !handle || typeof MutationObserver === 'undefined') return
    const MEDIA_SELECTOR = 'img[src], audio[src], video[src], source[src]'
    const pending = new Map<string, Promise<string | undefined>>()
    const abort = new AbortController()
    const rewriteMedia = (el: HTMLElement) => {
      if (!(el instanceof HTMLImageElement || el instanceof HTMLAudioElement || el instanceof HTMLVideoElement || el instanceof HTMLSourceElement)) {
        return
      }
      const rawSrc = (el.getAttribute('src') || '').trim()
      if (!rawSrc || rawSrc.startsWith('blob:') || rawSrc.startsWith('data:') || !shouldProxyWebRtcHttp(rawSrc)) {
        return
      }
      const requestUrl = new URL(rawSrc, window.location.href).href
      if (new URL(requestUrl).pathname.startsWith(`${webrtcWorkspacePath()}/__host/`)) return
      if (el instanceof HTMLAudioElement || el instanceof HTMLVideoElement
        || (el instanceof HTMLSourceElement && el.parentElement?.matches('audio,video'))) {
        const streaming = directMediaResourceUrl(requestUrl)
        if (streaming) {
          el.src = streaming
          if (el instanceof HTMLSourceElement) (el.parentElement as HTMLMediaElement).load()
          return
        }
      }
      const cached = blobCacheRef.current.get(requestUrl)
      if (cached) {
        el.src = cached
        return
      }
      let load = pending.get(requestUrl)
      if (!load) {
        load = handle.transport.fetch(requestUrl, { signal: abort.signal }).then(async (res) => {
          if (!res.ok) return
          const blob = await res.blob()
          if (abort.signal.aborted) return
          const url = URL.createObjectURL(blob)
          blobCacheRef.current.set(requestUrl, url)
          return url
        }).catch(() => undefined).finally(() => pending.delete(requestUrl))
        pending.set(requestUrl, load)
      }
      void load.then(url => {
        if (url && !abort.signal.aborted && (el.getAttribute('src') || '').trim() === rawSrc) {
          el.src = url
        }
      })
    }
    document.querySelectorAll(MEDIA_SELECTOR).forEach((node) => rewriteMedia(node as HTMLElement))
    const observer = new MutationObserver((mutations) => {
      for (const mutation of mutations) {
        if (mutation.type === 'attributes' && mutation.target instanceof HTMLElement) {
          rewriteMedia(mutation.target)
          continue
        }
        for (const node of mutation.addedNodes) {
          if (!(node instanceof Element)) continue
          if (node.matches(MEDIA_SELECTOR)) rewriteMedia(node as HTMLElement)
          node.querySelectorAll(MEDIA_SELECTOR).forEach((media) => rewriteMedia(media as HTMLElement))
        }
      }
    })
    observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['src'] })
    return () => {
      observer.disconnect()
      abort.abort()
    }
  }, [active, handle, phase])

  if (!active) return <>{children}</>

  if (showWorkspace) {
    const info = handle?.candidateInfo
    const latencyDisplay = formatLatencyDisplay(latencyMs)
    return (
      <div className="webrtc-remote-frame" data-webrtc-connected={phase === 'connected' ? 'true' : undefined}>
        <div className="webrtc-remote-banner">
          <div className="webrtc-remote-meta">
            <span className="webrtc-remote-device">{deviceName}</span>
            {phase === 'connected' && info ? (
              <>
                <StatusBadge
                  status="completed"
                  label={t(directConnectionLabelKey({
                    transportMode: handle?.transportMode,
                    addressFamily: handle?.addressFamily,
                    testedPath: info.testedPath,
                  }))}
                />
                <span className="webrtc-remote-path" data-testid="webrtc-candidate-path">
                  {info.localType === 'udp-multi' ? t('webrtcP2p.modes.udpMulti') : `${info.localType} ↔ ${info.remoteType}`}
                </span>
                {latencyDisplay.valid && (
                  <span
                    className={`webrtc-remote-latency gateway-connection-latency${latencyDisplay.modifierClass}`}
                    data-testid="webrtc-latency"
                  >
                    · {latencyDisplay.value} ms
                  </span>
                )}
              </>
            ) : (
              <StatusBadge status="running" loading label={t('webrtcP2p.connecting')} />
            )}
          </div>
          <div className="webrtc-remote-actions">
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => void startConnect(loadSessionPairKey(deviceId) || pairKey, {})}
            >
              <Icon name="refresh" size={14} />
              {t('webrtcP2p.reconnect')}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => {
                manualDisconnectedRef.current = true
                hasConnectedRef.current = false
                autoRetryCountRef.current = 0
                saveSessionPairKey(deviceId, '')
                connectAttemptRef.current += 1
                teardownTransport()
                setPhase('idle')
              }}
            >
              {t('webrtcP2p.disconnect')}
            </Button>
          </div>
        </div>
        <div className="webrtc-remote-content" key={softReloadNonce}>{children}</div>
        {reconnectActive && !showReconnectDialog && feedback === 'status' && (
          <div className="webrtc-reconnect-status" role="status">
            <Spinner size={14} />{t('webrtcP2p.reconnecting')}
          </div>
        )}
        {showReconnectDialog && (
          <WebRtcReconnectDialog
            stage={progress?.timings.at(-1)}
            stageStartedAt={progress?.startedAt}
            timing={reconnectTiming}
            failure={phase === 'reconnectFailed' ? errorText : undefined}
            onRetry={() => {
              autoRetryCountRef.current = 0
              void startConnect(loadSessionPairKey(deviceId) || pairKey, { isAutoReconnect: true })
            }}
          />
        )}
      </div>
    )
  }

  return (
    <div className="modal-overlay webrtc-pair-overlay">
      <div ref={pairingDialogRef} tabIndex={-1} className="modal webrtc-pair-card" role="dialog" aria-modal="true" aria-label={t('webrtcP2p.connectTitle')}>
        <div className="modal-header">
          <span className="modal-title">{deviceName || t('webrtcP2p.connectTitle')}</span>
          {deviceOnline === false && <StatusBadge status="failed" label={t('webrtcP2p.deviceOffline')} />}
        </div>
        <div className="modal-body">
          <form
            className="webrtc-pair-form"
            onSubmit={(event) => {
              event.preventDefault()
              if (validWebRtcPairKey(pairKey.trim()) && !pairingBusy) {
                void startConnect(pairKey, {})
              }
            }}
          >
            <Field label={t('webrtcP2p.pairKey')} htmlFor="webrtc-remote-pair-key"
              error={pairKey && !validWebRtcPairKey(pairKey.trim()) ? t('webrtcP2p.pairKeyLength') : undefined}>
              <div className="webrtc-secret-group">
                <Input
                  id="webrtc-remote-pair-key"
                  type={showKey ? 'text' : 'password'}
                  value={pairKey}
                  disabled={pairingBusy}
                  autoComplete="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  minLength={PAIR_KEY_MIN_LENGTH}
                  maxLength={PAIR_KEY_MAX_LENGTH}
                  pattern="[A-Za-z0-9_\-]{24,128}"
                  placeholder={t('webrtcP2p.pairKeyPlaceholder')}
                  onChange={(event) => {
                    setPairKey(event.target.value)
                    setErrorText('')
    setCopyStatus('')
    setOriginalError('')
                  }}
                />
                <Button
                  type="button"
                  variant="ghost"
                  className="webrtc-secret-toggle"
                  aria-label={t(showKey ? 'webrtcP2p.hideKey' : 'webrtcP2p.showKey')}
                  onClick={() => setShowKey((prev) => !prev)}
                >
                  <Icon name={showKey ? 'eye-off' : 'eye'} size={16} />
                </Button>
              </div>
            </Field>
            <Field label={t('webrtcP2p.directMode')} htmlFor="webrtc-direct-mode">
              <select
                id="webrtc-direct-mode"
                className="ws-input webrtc-mode-select"
                value={directMode}
                onChange={(event) => {
                  if (!isDirectConnectionMode(event.target.value)) return
                  const nextMode = event.target.value
                  directModeRef.current = nextMode
                  setDirectMode(nextMode)
                  saveDirectMode(deviceId, nextMode)
                  setErrorText('')
    setCopyStatus('')
    setOriginalError('')
                  if (pairingBusy && validWebRtcPairKey(pairKey.trim())) {
                    void startConnect(pairKey, {})
                  }
                }}
              >
                <option value="auto">{t('webrtcP2p.modes.auto')}</option>
                <option value="webrtc">{t('webrtcP2p.modes.webrtc')}</option>
                <option value="udp-multi" disabled={!hasNativeUdpDirect()}>
                  {t(hasNativeUdpDirect() ? 'webrtcP2p.modes.udpMulti' : 'webrtcP2p.modes.udpMultiAppOnly')}
                </option>
                <option value="ipv6">{t('webrtcP2p.modes.ipv6')}</option>
                <option value="lan">{t('webrtcP2p.modes.lan')}</option>
              </select>
            </Field>
            {progress && <WebRtcConnectionTimings timings={progress.timings} startedAt={progress.startedAt} failed={failed} />}
            {diagnostics && <WebRtcDiagnostics snapshot={diagnostics} failed={failed} />}
            {errorText && (
              <div className="webrtc-error-details">
                <p className="webrtc-pair-error" role="alert">{errorText}</p>
                <Button type="button" variant="ghost" onClick={async () => {
                  const copied = await copyText(connectionDiagnosticReport({ deviceId, mode: directMode, error: originalError || errorText, snapshot: diagnostics, timings: progress?.timings || [], pairKey }))
                  setCopyStatus(t(copied ? 'webrtcP2p.diagnosticsCopied' : 'webrtcP2p.diagnosticsCopyFailed'))
                }}>{t('webrtcP2p.copyDiagnostics')}</Button>
                <span role="status">{copyStatus}</span>
              </div>
            )}
            <div className="webrtc-pair-footer">
              {(window.WorkStepP2p || pairingBusy) && (
                <Button type="button" variant="ghost" onClick={cancelPairing}>{t('common.cancel')}</Button>
              )}
              <Button
                type="submit"
                variant="primary"
                loading={pairingBusy}
                disabled={!validWebRtcPairKey(pairKey.trim()) || pairingBusy}
              >
                {pairingBusy ? <span role="status">{t('webrtcP2p.connecting')}</span>
                  : failed ? t('webrtcP2p.retry') : t('webrtcP2p.connect')}
              </Button>
            </div>
          </form>
        </div>
      </div>
    </div>
  )
}
