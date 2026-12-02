/**
 * Encrypted reliable multi-socket UDP direct transport over the mobile WorkStepUdpDirect bridge.
 * Bridges directly into WebRtcTransportClient so workbench HTTP/WS/SW paths stay unchanged.
 */

import { ConnectionDiagnostics, WebRtcConnectionError, type ConnectionSnapshot, type WebRtcConnectionStage } from './connectionDiagnostics'
import { hasNativeUdpDirect } from './directMode'
import { validWebRtcPairKey } from './pairingLink'
import { fetchWebRtcDeviceConfig, type WebRtcConfigSummary, type WebRtcConnectionHandle } from './peerClient'
import { WebRtcTransportClient, type DataChannelLike } from './transportAdapter'

const PROBE_SDP = 'v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'

function bytesToBase64(bytes: Uint8Array): string {
  let bin = ''
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i])
  return btoa(bin)
}

function base64ToArrayBuffer(b64: string): ArrayBuffer {
  const bin = atob(b64)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
  return out.buffer
}

export async function deriveUdpDirectSecretHex(pairKey: string, ticket: string): Promise<string> {
  const enc = new TextEncoder()
  const key = await crypto.subtle.importKey(
    'raw',
    enc.encode(pairKey),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  )
  const mac = await crypto.subtle.sign('HMAC', key, enc.encode(`workstep-udp-direct-v1:${ticket}`))
  return Array.from(new Uint8Array(mac), b => b.toString(16).padStart(2, '0')).join('')
}

export async function connectUdpMultiDirect(options: {
  deviceId: string
  pairKey: string
  signal?: AbortSignal
  onStage?: (stage: WebRtcConnectionStage) => void
  onDiagnostics?: (snapshot: ConnectionSnapshot) => void
  onDeviceConfig?: (config: WebRtcConfigSummary) => void
}): Promise<WebRtcConnectionHandle> {
  const { deviceId, pairKey, signal, onStage, onDeviceConfig } = options
  if (!hasNativeUdpDirect() || !window.WorkStepUdpDirect) {
    throw new Error('udp_multi_native_required')
  }
  if (!validWebRtcPairKey(pairKey)) {
    throw new Error('Invalid device pairing key length or format')
  }
  const native = window.WorkStepUdpDirect
  const snapshot = new ConnectionDiagnostics(`${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}/ws/webrtc/client`).snapshot()
  snapshot.transportMode = 'udp-multi'
  const publish = () => options.onDiagnostics?.({ ...snapshot, local: { ...snapshot.local }, remote: { ...snapshot.remote } })
  const advance = (stage: WebRtcConnectionStage) => { snapshot.stage = stage; onStage?.(stage); publish() }

  let sigWs: WebSocket | null = null
  let closed = false
  let notifyClosed!: (reason: string) => void
  const waitClosed = new Promise<string>(resolve => {
    notifyClosed = resolve
  })

  // Bridge DataChannelLike wrapper exposed to WebRtcTransportClient.
  const channel: DataChannelLike = {
    readyState: 'connecting',
    binaryType: 'arraybuffer',
    onopen: null,
    onclose: null,
    onerror: null,
    onmessage: null,
    send(data: string | ArrayBuffer | ArrayBufferView) {
      if (closed || channel.readyState !== 'open') {
        throw new Error('UDP direct channel closed')
      }
      if (typeof data === 'string') {
        native.postMessage('T' + data)
        return
      }
      const bytes = data instanceof ArrayBuffer
        ? new Uint8Array(data)
        : new Uint8Array(data.buffer, data.byteOffset, data.byteLength)
      const buf = bytes.byteOffset === 0 && bytes.byteLength === bytes.buffer.byteLength
        ? bytes.buffer as ArrayBuffer
        : bytes.slice().buffer
      try {
        native.postMessage(buf)
      } catch {
        native.postMessage('B' + bytesToBase64(bytes))
      }
    },
    close() {
      cleanup('closed')
    },
  }

  let onControl: ((ev: Record<string, unknown>) => void) | null = null

  const cleanup = (reason = 'closed') => {
    if (closed) return
    closed = true
    channel.readyState = 'closed'
    snapshot.socketOpen = false
    snapshot.socketState = 'closed'
    if (snapshot.dtlsState === 'connected') snapshot.dtlsState = 'closed'
    snapshot.channelState = 'closed'
    snapshot.iceState = 'closed'
    publish()
    onControl = null
    if (native.onmessage === handleNativeMessage) {
      native.onmessage = null
    }
    try { native.postMessage(JSON.stringify({ cmd: 'close' })) } catch { /* ignore */ }
    try { sigWs?.close() } catch { /* ignore */ }
    channel.onclose?.(new Event('close'))
    notifyClosed(reason)
  }

  const handleNativeMessage = (event: { data: string | ArrayBuffer }) => {
    if (closed) return
    const data = event.data
    if (data instanceof ArrayBuffer) {
      channel.onmessage?.({ data } as MessageEvent)
      return
    }
    if (typeof data !== 'string' || !data.length) return
    const tag = data[0]
    if (tag === 'T') {
      channel.onmessage?.({ data: data.slice(1) } as MessageEvent)
      return
    }
    if (tag === 'B') {
      channel.onmessage?.({ data: base64ToArrayBuffer(data.slice(1)) } as MessageEvent)
      return
    }
    if (tag === 'C') {
      let ev: Record<string, unknown>
      try {
        ev = JSON.parse(data.slice(1)) as Record<string, unknown>
      } catch {
        return
      }
      if (onControl) {
        onControl(ev)
      }
      if (ev.event === 'closed' || ev.event === 'error') {
        cleanup(String(ev.reason || ev.code || 'closed'))
      }
    }
  }

  native.onmessage = handleNativeMessage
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

  const waitControl = (expectedEvent: string, timeoutMs: number) =>
    abortable(new Promise<Record<string, unknown>>((resolve, reject) => {
      const timer = window.setTimeout(() => {
        onControl = null
        reject(new Error('UDP direct connection timed out'))
      }, timeoutMs)
      onControl = (ev) => {
        if (ev.event === expectedEvent) {
          window.clearTimeout(timer)
          onControl = null
          resolve(ev)
        } else if (ev.event === 'error') {
          window.clearTimeout(timer)
          onControl = null
          reject(new Error(String(ev.code || 'udp_direct_failed')))
        } else if (ev.event === 'closed') {
          window.clearTimeout(timer)
          onControl = null
          reject(new Error(String(ev.reason || 'UDP direct closed')))
        }
      }
    }))

  try {
    advance('configuration')
    const config = await fetchWebRtcDeviceConfig(deviceId, signal)
    onDeviceConfig?.(config)
    if (!config.pair_key_salt) throw new Error('Device pairing configuration unavailable')

    advance('pairing')
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(`${config.pair_key_salt}:${pairKey}`))
    const proof = Array.from(new Uint8Array(digest), v => v.toString(16).padStart(2, '0')).join('')
    const pairResponse = await fetch('/api/webrtc/pair', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ device_id: deviceId, pair_proof: proof }),
      signal,
    })
    if (!pairResponse.ok) {
      const errBody = await pairResponse.json().catch(() => ({}))
      throw new Error(String((errBody as { detail?: string }).detail || `Pairing failed (${pairResponse.status})`))
    }
    const pairData = await pairResponse.json() as {
      session_id: string
      session_token: string
      p2p_ticket: string
      device_name: string
    }

    advance('signaling')
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const wsUrl = `${protocol}//${window.location.host}/ws/webrtc/client?device_id=${encodeURIComponent(deviceId)}&token=${encodeURIComponent(pairData.session_token)}`
    const ws = new WebSocket(wsUrl)
    sigWs = ws
    snapshot.socketState = 'connecting'
    ws.onopen = () => { snapshot.socketOpen = true; snapshot.socketState = 'open'; publish() }

    const wsReadyPromise = abortable(new Promise<void>((resolve, reject) => {
      const timer = window.setTimeout(() => reject(new Error('Signaling connection timed out')), 10000)
      ws.onmessage = (event) => {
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
      ws.onerror = () => { window.clearTimeout(timer); reject(new Error('Signaling WebSocket error')) }
      ws.onclose = () => { window.clearTimeout(timer); reject(new Error('Signaling WebSocket closed')) }
    }))

    // Derive deterministic per-ticket master key and run STUN mapping in parallel with signaling ready.
    const secretHex = await deriveUdpDirectSecretHex(pairKey, pairData.p2p_ticket)
    const preparedPromise = waitControl('prepared', 12000)
    native.postMessage(JSON.stringify({ cmd: 'prepare', secret: secretHex }))
    const [, prepared] = await Promise.all([wsReadyPromise, preparedPromise])

    const localHost = String(prepared.host || '')
    const localPort = Number(prepared.port || 0)
    const candidatePorts = Array.isArray(prepared.candidatePorts)
      ? prepared.candidatePorts.map(Number).filter(p => Number.isInteger(p) && p > 0 && p < 65536)
      : (localPort > 0 ? [localPort] : [])
    snapshot.local.srflx = candidatePorts.length
    publish()
    if (!localHost || !localPort) throw new Error('udp_mapping_failed')

    advance('exchange')
    const answerPromise = abortable(new Promise<{ host: string; port: number }>((resolve, reject) => {
      const timer = window.setTimeout(() => reject(new Error('Desktop answer timed out')), 15000)
      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(String(event.data)) as Record<string, unknown>
          if (msg.type === 'answer') {
            window.clearTimeout(timer)
            const remote = msg.udp_direct as Record<string, unknown> | undefined
            if (msg.udp_direct_version !== 1 || !remote || typeof remote.host !== 'string' || !Number.isInteger(remote.port)) {
              reject(new Error('udp_direct_desktop_update_required'))
              return
            }
            resolve({ host: remote.host, port: Number(remote.port) })
          } else if (msg.type === 'error') {
            window.clearTimeout(timer)
            reject(new Error(String(msg.message || msg.code || 'Desktop rejected UDP direct')))
          }
        } catch {
          /* ignore */
        }
      }
      ws.onerror = () => { window.clearTimeout(timer); reject(new Error('Signaling WebSocket error')) }
      ws.onclose = () => { window.clearTimeout(timer); reject(new Error('Signaling WebSocket closed')) }
    }))

    ws.send(JSON.stringify({
      type: 'offer',
      sdp: PROBE_SDP,
      udp_direct: { version: 1, host: localHost, port: localPort, candidatePorts },
    }))
    const remote = await answerPromise
    snapshot.remote.srflx = 1
    snapshot.iceState = 'checking'

    advance('ice')
    const openedPromise = waitControl('open', 36000)
    native.postMessage(JSON.stringify({ cmd: 'connect', host: remote.host, port: remote.port }))
    const opened = await openedPromise

    channel.readyState = 'open'
    snapshot.channelState = 'open'
    snapshot.iceState = 'connected'
    snapshot.dtlsState = 'connected'
    advance('channel')
    advance('authentication')
    const transport = new WebRtcTransportClient(channel)
    await transport.authenticate(pairData.p2p_ticket, pairKey)

    snapshot.socketOpen = false
    snapshot.socketState = 'closed'
    publish()
    try { ws.close() } catch { /* ignore */ }
    const initialRtt = typeof opened.rttMs === 'number' && Number.isFinite(opened.rttMs)
      ? Math.max(0, Math.round(opened.rttMs))
      : null

    return {
      addressFamily: 'ipv4',
      transportMode: 'udp-multi',
      deviceId,
      deviceName: pairData.device_name || deviceId,
      candidateInfo: {
        localType: 'udp-multi',
        remoteType: 'udp-multi',
        rttMs: initialRtt,
        testedPath: 'ipv4-punch',
      },
      transport,
      peerConnection: null,
      close: () => {
        cleanup('user_closed')
        transport.close()
      },
      waitClosed,
    }
  } catch (error) {
    cleanup('error')
    if (signal?.aborted) throw error
    throw new WebRtcConnectionError(error instanceof Error ? error.message : String(error), { ...snapshot })
  }
}
