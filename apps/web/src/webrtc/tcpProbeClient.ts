import type { WebRtcConnectionStage } from './connectionDiagnostics'
import { validWebRtcPairKey } from './pairingLink'

interface NativeProbe {
  postMessage(message: string): void
  onmessage: ((event: { data: string }) => void) | null
}
declare global { interface Window { WorkStepTcpProbe?: NativeProbe } }
export interface TcpProbeDiagnostics {
  stage: TcpProbeStage; endpoint?: string; nativeStage?: string; errorType?: string
  localEndpoint?: string; remoteEndpoint?: string; attempts?: number; connected?: number; authenticated?: boolean
  listenWindows?: number; inboundAccepted?: number; listenErrorType?: string
  lastErrorType?: string; desktopStage?: string; desktopErrorType?: string
  desktopAttempts?: number; desktopAccepted?: number
  mode?: 'mapping' | 'connection' | 'udp' | 'compare'
  observations?: string[]
  candidateCount?: number; desktopCandidateCount?: number
  opened?: number; sent?: number; received?: number; validReceived?: number; peer?: string
  desktopSent?: number; desktopReceived?: number; desktopValidReceived?: number; desktopPeer?: string; desktopAuthenticated?: boolean
  error?: string
  tcpMappingStatus?: 'same' | 'changed' | 'unavailable'; udpMappingStatus?: 'same' | 'changed' | 'unavailable'
  tcpComparisonEndpoint?: string; udpFirstEndpoint?: string; udpSecondEndpoint?: string
  tcpLocalPort?: number; tcpComparisonLocalPort?: number; udpLocalPort?: number
  tcpMappingError?: string; tcpComparisonError?: string; udpFirstError?: string; udpSecondError?: string
  errorCounts?: Record<string,number>
}
export type TcpProbeStage = WebRtcConnectionStage | 'tcpMapping' | 'tcpPunch' | 'udpMapping' | 'udpPunch'

export async function runTcpProbe(options: { deviceId: string; pairKey: string; signal: AbortSignal; mappingOnly?: boolean; udpMode?: boolean; compareUdp?: boolean; onStage: (stage: TcpProbeStage) => void; onDiagnostics?: (value: TcpProbeDiagnostics) => void }): Promise<number> {
  const { deviceId, pairKey, signal, onStage } = options
  const isUdp = Boolean(options.udpMode || options.compareUdp)
  const signalFailed = options.udpMode ? 'udp_signal_failed' : 'tcp_signal_failed'
  const signalTimeout = options.udpMode ? 'udp_signal_timeout' : 'tcp_signal_timeout'
  const native = window.WorkStepTcpProbe
  if (!native) throw new Error(isUdp ? 'udp_native_required' : 'tcp_native_required')
  if (!options.compareUdp && !validWebRtcPairKey(pairKey)) throw new Error('Invalid pairing key')
  let socket: WebSocket | undefined
  let nextId = 0
  let outcome = 'failed', resultRtt: number | undefined
  const evidence: TcpProbeDiagnostics = {stage:'configuration',mode:options.compareUdp?'compare':options.udpMode?'udp':options.mappingOnly?'mapping':'connection'}
  const report = () => options.onDiagnostics?.({...evidence})
  const advance = (stage: TcpProbeStage) => { evidence.stage=stage; evidence.nativeStage=undefined; onStage(stage); report() }
  const cancel = () => { native.postMessage(JSON.stringify({ id: ++nextId, type: 'cancel' })); socket?.close() }
  signal.addEventListener('abort', cancel, { once: true })
  async function bounded<T>(operation: (resolve: (value: T) => void, reject: (error: Error) => void) => void, timeout: number, timeoutError = 'tcp_probe_timeout'): Promise<T> {
    let abort: () => void = () => {}
    let timer: ReturnType<typeof setTimeout> | undefined
    try {
      return await new Promise<T>((resolve, reject) => {
        abort = () => reject(new Error('cancelled'))
        if (signal.aborted) { abort(); return }
        signal.addEventListener('abort', abort, { once: true })
        timer = setTimeout(() => reject(new Error(timeoutError)), timeout)
        operation(resolve, reject)
      })
    } finally { clearTimeout(timer); signal.removeEventListener('abort', abort) }
  }
  async function nativeCall(type: string, payload: Record<string, unknown>) {
    const id = ++nextId
    const failure = type.startsWith('udp_') ? (type === 'udp_punch' ? 'udp_punch_failed' : 'udp_mapping_failed') : type === 'punch' ? 'tcp_punch_failed' : 'tcp_mapping_failed'
    return bounded<Record<string, unknown>>((resolve, reject) => {
      native!.onmessage = event => {
        try {
          const reply = JSON.parse(event.data)
          if (reply.id !== id) return
          if (type.startsWith('udp_')) {
            if (reply.udp_probe_version !== 1) { reject(new Error('udp_native_update_required')); return }
            if (typeof reply.stage==='string' && /^[a-z_]{1,32}$/.test(reply.stage)) evidence.nativeStage=reply.stage
            for (const field of ['opened','sent','received','validReceived'] as const) {
              if (Number.isInteger(reply[field]) && reply[field]>=0 && reply[field]<=100000) evidence[field]=reply[field]
            }
            if (typeof reply.peer === 'string' && /^[0-9.:]{0,32}$/.test(reply.peer)) evidence.peer=reply.peer
          }
          for (const key of ['attempts', 'connected', 'listenWindows', 'inboundAccepted'] as const) {
            if (Number.isInteger(reply[key]) && reply[key] >= 0 && reply[key] < 10000) evidence[key] = reply[key]
          }
          if (typeof reply.authenticated === 'boolean') evidence.authenticated = reply.authenticated
          if (typeof reply.listen_error_type === 'string' && /^[A-Za-z]{0,64}$/.test(reply.listen_error_type)) evidence.listenErrorType = reply.listen_error_type
          if (typeof reply.last_error_type === 'string' && /^[A-Za-z]{0,64}$/.test(reply.last_error_type)) evidence.lastErrorType = reply.last_error_type
          if (reply.error_counts && typeof reply.error_counts === 'object') evidence.errorCounts = Object.fromEntries(
            Object.entries(reply.error_counts).slice(0,16).filter(([key,value]) => /^[A-Za-z]{1,64}$/.test(key) && Number.isInteger(value) && Number(value)>=0 && Number(value)<10000)) as Record<string,number>
          if (type === 'mapping_check' && reply.type !== 'error') {
            if (reply.mapping_check_version !== 1) { reject(new Error('tcp_native_update_required')); return }
            const endpoint = (host: unknown, port: unknown) => typeof host === 'string' && /^\d{1,3}(\.\d{1,3}){3}$/.test(host)
              && Number.isInteger(port) && Number(port)>0 && Number(port)<=65535 ? `${host}:${port}` : undefined
            evidence.localEndpoint = endpoint(reply.host,reply.port)
            evidence.tcpComparisonEndpoint = endpoint(reply.comparison_host,reply.comparison_port)
            evidence.udpFirstEndpoint = endpoint(reply.udp_host,reply.udp_port)
            evidence.udpSecondEndpoint = endpoint(reply.udp_second_host,reply.udp_second_port)
            for (const [target,source] of [['tcpMappingStatus','tcp_mapping_status'],['udpMappingStatus','udp_mapping_status']] as const) {
              if (['same','changed','unavailable'].includes(reply[source])) evidence[target] = reply[source]
            }
            for (const [target,source] of [['tcpLocalPort','local_port'],['tcpComparisonLocalPort','comparison_local_port'],['udpLocalPort','udp_local_port']] as const) {
              if (Number.isInteger(reply[source]) && reply[source]>0 && reply[source]<=65535) evidence[target] = reply[source]
            }
            for (const [target,source] of [['tcpMappingError','mapping_error'],['tcpComparisonError','comparison_error'],['udpFirstError','udp_error'],['udpSecondError','udp_second_error']] as const) {
              if (typeof reply[source] === 'string' && /^[A-Za-z]{0,64}$/.test(reply[source])) evidence[target] = reply[source]
            }
            report()
          }
          if (reply.type === 'error') {
            evidence.nativeStage = typeof reply.stage === 'string' && /^[a-z_]{1,32}$/.test(reply.stage) ? reply.stage : undefined
            evidence.errorType = typeof reply.error_type === 'string' && /^[A-Za-z]{1,64}$/.test(reply.error_type) ? reply.error_type : undefined
            report(); reject(new Error(type.startsWith('udp_') ? failure : reply.error_type === 'MappingIPv4RequiredException' ? 'tcp_mapping_ipv4_required'
              : type !== 'punch' && !reply.stage ? 'tcp_native_update_required'
              : type === 'punch' && evidence.connected === 0 ? 'tcp_connect_failed' : failure))
          }
          else resolve(reply)
        } catch { reject(new Error(failure)) }
      }
      native!.postMessage(JSON.stringify({ id, type, ...payload }))
    }, type === 'udp_punch' ? 42000 : type === 'mapping_check' ? 20000 : type === 'prepare' ? 6000 : 20000, failure)
  }
  try {
    if (options.compareUdp) {
      advance('udpMapping')
      const reply = await nativeCall('udp_compare', {})
      if (!Array.isArray(reply.observations) || reply.observations.length !== 4
          || !reply.observations.every(item => typeof item === 'string' && /^[A-Za-z0-9.:]{1,64}$/.test(item))
          || !Number.isInteger(reply.local_port) || Number(reply.local_port) < 1 || Number(reply.local_port) > 65535) {
        throw new Error('udp_mapping_failed')
      }
      evidence.observations = reply.observations
      evidence.udpLocalPort = Number(reply.local_port)
      report()
      return 0
    }
    advance('configuration')
    const configResponse = await fetch(`/api/webrtc/config?device_id=${encodeURIComponent(deviceId)}`, { signal, credentials: 'same-origin' })
    if (!configResponse.ok) throw new Error(`HTTP ${configResponse.status}`)
    const config = await configResponse.json()
    if (!options.udpMode && !config.tcp_stun?.port) throw new Error('tcp_stun_unavailable')
    const observer = { host: 'stun.nextcloud.com', port: 443 }
    advance('pairing')
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(`${config.pair_key_salt}:${pairKey}`))
    const hex = (bytes: ArrayBuffer) => Array.from(new Uint8Array(bytes), value => value.toString(16).padStart(2, '0')).join('')
    const pairResponse = await fetch('/api/webrtc/pair', { method: 'POST', credentials: 'same-origin', signal,
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ device_id: deviceId, pair_proof: hex(digest) }) })
    if (!pairResponse.ok) throw new Error(`HTTP ${pairResponse.status}`)
    const pair = await pairResponse.json()
    const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(pairKey), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
    const secret = hex(await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(`workstep-tcp-probe-v1:${pair.p2p_ticket}`)))
    advance('signaling')
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    socket = new WebSocket(`${protocol}//${window.location.host}/ws/webrtc/client?device_id=${encodeURIComponent(deviceId)}&token=${encodeURIComponent(pair.session_token)}`)
    const ws = socket
    await bounded<void>((resolve, reject) => {
      ws.onmessage = event => {
        try {
          const msg = JSON.parse(String(event.data)) as Record<string, unknown>
          if (msg.type === 'client_ready') resolve()
          else if (msg.type === 'error') reject(new Error(String(msg.code || msg.message || signalFailed)))
        } catch { reject(new Error(signalFailed)) }
      }
      ws.onerror = () => reject(new Error(signalFailed))
      ws.onclose = () => reject(new Error(signalFailed))
    }, 10000, signalTimeout)
    if (options.udpMode) {
      advance('udpMapping')
      const mapped = await nativeCall('udp_prepare',{secret})
      const endpoint = (value: Record<string,unknown>) => typeof value.host === 'string' && /^\d{1,3}(\.\d{1,3}){3}$/.test(value.host)
        && Number.isInteger(value.port) && Number(value.port)>0 && Number(value.port)<=65535
      if (!endpoint(mapped)) throw new Error('udp_mapping_failed')
      const ports = mapped.candidatePorts ?? [mapped.port]
      if (!Array.isArray(ports) || ports.length < 1 || ports.length > 4 || ports[0] !== mapped.port
          || ports.some(p => !Number.isInteger(p) || p < 1 || p > 65535) || new Set(ports).size !== ports.length) {
        throw new Error('udp_mapping_failed')
      }
      evidence.candidateCount = ports.length
      evidence.localEndpoint=`${mapped.host}:${mapped.port}`; advance('exchange')
      let finish: (value: boolean) => void = () => {}
      const desktopDone = new Promise<boolean>(resolve => { finish=resolve })
      const sdp='v=0\r\no=- 0 0 IN IP4 0.0.0.0\r\ns=WorkStep\r\nt=0 0\r\nm=application 9 UDP workstep-probe\r\na=inactive\r\n'
      const peer = await bounded<Record<string,unknown>>((resolve,reject) => {
        ws.onclose=() => { finish(false); reject(new Error('udp_signal_failed')) }
        ws.onerror=() => { finish(false); reject(new Error('udp_signal_failed')) }
        ws.onmessage=event => {
          try {
            const msg=JSON.parse(String(event.data)), d=msg.udp_diagnostics
            if (msg.type!=='answer' && msg.type!=='error') return
            if (msg.udp_probe_version!==1) { finish(false); reject(new Error('udp_desktop_update_required')); return }
            if (d && typeof d==='object') {
              for (const [target,source] of [['desktopSent','sent'],['desktopReceived','received'],['desktopValidReceived','validReceived']] as const) {
                if (!msg.udp_probe && Number.isInteger(d[source]) && d[source]>=0 && d[source]<=100000) evidence[target]=d[source]
              }
              if (Number.isInteger(d.candidateCount) && d.candidateCount >= 0 && d.candidateCount <= 4) evidence.desktopCandidateCount=d.candidateCount
              if (typeof d.stage==='string' && /^[a-z_]{1,32}$/.test(d.stage)) evidence.desktopStage=d.stage
              if (typeof d.peer==='string' && /^[0-9.:]{0,32}$/.test(d.peer)) evidence.desktopPeer=d.peer
              if (typeof d.authenticated==='boolean') evidence.desktopAuthenticated=d.authenticated
              report()
            }
            if (msg.error || msg.type==='error') { finish(false); reject(new Error(msg.error || 'udp_punch_failed')) }
            else if (msg.udp_outcome==='success') finish(true)
            else if (msg.udp_probe && endpoint(msg.udp_probe)) {
              if (ports.length > 1 && evidence.desktopCandidateCount !== ports.length) {
                finish(false); reject(new Error('udp_desktop_update_required'))
              } else resolve(msg.udp_probe)
            }
          } catch { finish(false); reject(new Error('udp_signal_failed')) }
        }
        ws.send(JSON.stringify({type:'offer',sdp,udp_probe:{version:1,host:mapped.host,port:mapped.port,candidatePorts:ports}}))
      },22000,'udp_desktop_timeout')
      evidence.endpoint=evidence.remoteEndpoint=`${peer.host}:${peer.port}`; advance('udpPunch')
      const waitForDesktop = () => bounded<boolean>(resolve => { void desktopDone.then(resolve) },6000,'udp_desktop_timeout')
      const result=await nativeCall('udp_punch',{host:peer.host,port:peer.port}).catch(async error => {
        // Keep signaling open briefly for the desktop's final counters.
        if (!signal.aborted) await waitForDesktop().catch(() => false)
        throw error
      })
      const confirmed=await waitForDesktop()
      if (result.authenticated!==true || !confirmed) throw new Error('udp_punch_failed')
      outcome='success'; resultRtt=Number(result.rtt_ms); report(); return resultRtt
    }
    evidence.endpoint = `${observer.host}:${observer.port}`
    advance('tcpMapping')
    const mapped = await nativeCall('mapping_check', { ...observer, secret })
    if (options.mappingOnly) { outcome = 'mapping_checked'; report(); return 0 }
    if (!evidence.localEndpoint) throw new Error(evidence.tcpMappingError === 'MappingIPv4RequiredException' ? 'tcp_mapping_ipv4_required' : 'tcp_mapping_failed')
    advance('exchange')
    const peer = await bounded<{ host: string; port: number }>((resolve, reject) => {
      ws.onclose = () => reject(new Error('tcp_signal_failed'))
      ws.onerror = () => reject(new Error('tcp_signal_failed'))
      ws.onmessage = event => {
        try {
          const message = JSON.parse(String(event.data))
          const diagnostic = message.diagnostics
          if (diagnostic && typeof diagnostic.stage === 'string' && /^[a-z_]{1,32}$/.test(diagnostic.stage)) evidence.desktopStage = diagnostic.stage
          if (diagnostic && typeof diagnostic.errorType === 'string' && /^[A-Za-z]{1,64}$/.test(diagnostic.errorType)) evidence.desktopErrorType = diagnostic.errorType
          if (Number.isInteger(diagnostic?.attempts) && diagnostic.attempts >= 0 && diagnostic.attempts < 10000) evidence.desktopAttempts = diagnostic.attempts
          if (Number.isInteger(diagnostic?.accepted) && diagnostic.accepted >= 0 && diagnostic.accepted < 10000) evidence.desktopAccepted = diagnostic.accepted
          report()
          if (message.type === 'tcp_answer' && !message.error && message.tcp_probe_version !== 2) {
            reject(new Error('tcp_desktop_update_required')); return
          }
          if (message.type === 'error' || message.error) reject(new Error(message.error || message.code || 'tcp_probe_failed'))
          else if (message.type === 'tcp_answer' && typeof message.host === 'string' && Number.isInteger(message.port)) resolve(message)
        } catch { reject(new Error('tcp_signal_failed')) }
      }
      ws.send(JSON.stringify({ type: 'tcp_offer', host: mapped.host, port: mapped.port }))
    }, 10000)
    evidence.endpoint = evidence.remoteEndpoint = `${peer.host}:${peer.port}`
    advance('tcpPunch')
    const result = await nativeCall('punch', { host: peer.host, port: peer.port })
    if (typeof result.rtt_ms !== 'number') throw new Error('tcp_punch_failed')
    outcome = 'success'; resultRtt = result.rtt_ms
    report()
    return result.rtt_ms
  } catch (error) {
    if (options.udpMode) { evidence.error=error instanceof Error ? error.message : 'udp_punch_failed'; report() }
    throw error
  } finally {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'bye', [options.udpMode ? 'udp_report' : 'tcp_report']: {
      test: options.udpMode ? 'udp-multi-v1' : 'tcp-ipv4-v2', outcome: signal.aborted ? 'cancelled' : outcome, rtt_ms: resultRtt, ...evidence,
    } }))
    cancel(); native.onmessage = null
    signal.removeEventListener('abort', cancel)
  }
}
