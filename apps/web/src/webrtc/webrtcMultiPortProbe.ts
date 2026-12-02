import { connectWebRtcDirect, type WebRtcConnectionHandle } from './peerClient'
import type { ConnectionSnapshot, WebRtcConnectionStage } from './connectionDiagnostics'

export const WEBRTC_MULTI_PORT_CONNECTIONS = 4
export interface MultiPortProgress {
  started: number
  failed: number
  winner?: number
  sweepSent: number
}

/** Test-only race. A winner must authenticate, verify IPv4 punching and answer a ping. */
export async function runWebRtcMultiPortProbe(options: {
  deviceId: string
  pairKey: string
  signal?: AbortSignal
  onStage?: (stage: WebRtcConnectionStage) => void
  onDiagnostics?: (snapshot: ConnectionSnapshot) => void
  onProgress?: (progress: MultiPortProgress) => void
}, connect = connectWebRtcDirect): Promise<{ handle: WebRtcConnectionHandle; rttMs: number; winner: number }> {
  const controllers = Array.from({ length: WEBRTC_MULTI_PORT_CONNECTIONS }, () => new AbortController())
  const handles = new Map<number, WebRtcConnectionHandle>()
  const sent = new Map<number, number>()
  const snapshots = new Map<number, ConnectionSnapshot>()
  let settled = false, failed = 0
  let rejectRace!: (error: unknown) => void
  const report = (winner?: number) => options.onProgress?.({
    started: controllers.length, failed, winner, sweepSent: Array.from(sent.values()).reduce((a, b) => a + b, 0),
  })
  const dispose = (keep?: number) => controllers.forEach((controller, index) => {
    if (index === keep) return
    controller.abort()
    handles.get(index)?.close()
    handles.delete(index)
  })
  const abort = () => {
    if (settled) return
    settled = true
    dispose()
    rejectRace(new DOMException('Connection cancelled', 'AbortError'))
  }
  try {
    return await new Promise((resolve, reject) => {
      rejectRace = reject
      if (options.signal?.aborted) { abort(); return }
      options.signal?.addEventListener('abort', abort, { once: true })
      report()
      controllers.forEach((controller, index) => {
        void (async () => {
          try {
            const handle = await connect({
              deviceId: options.deviceId, pairKey: options.pairKey, signal: controller.signal,
              addressFamily: 'ipv4', testPath: 'ipv4-punch', multiPortProbe: true, iceTimeoutMs: 45000,
              onStage: value => { if (!settled) options.onStage?.(value) },
              onDiagnostics: value => { if (!settled) { snapshots.set(index, value); options.onDiagnostics?.(value) } },
              onPortProbe: value => { if (!settled) { sent.set(index, value.sent); report() } },
            })
            if (settled || controller.signal.aborted) { handle.close(); return }
            handles.set(index, handle)
            if (handle.addressFamily !== 'ipv4' || handle.candidateInfo.testedPath !== 'ipv4-punch') {
              throw new Error('webrtc_multi_path_unverified')
            }
            const rttMs = await handle.transport.ping(3000)
            if (settled || controller.signal.aborted) return
            settled = true
            handles.delete(index)
            dispose(index)
            const snapshot = snapshots.get(index)
            if (snapshot) options.onDiagnostics?.(snapshot)
            report(index + 1)
            resolve({ handle, rttMs, winner: index + 1 })
          } catch (error) {
            handles.get(index)?.close()
            handles.delete(index)
            if (settled) return
            failed++
            report()
            if (failed === controllers.length) {
              settled = true
              dispose()
              const snapshot = snapshots.get(index)
              if (snapshot) options.onDiagnostics?.(snapshot)
              reject(error)
            }
          }
        })()
      })
    })
  } finally {
    options.signal?.removeEventListener('abort', abort)
  }
}
