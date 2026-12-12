import { classifyConnectionFailure, type ConnectionFailure, type ConnectionSnapshot } from './connectionDiagnostics'

export interface DiagnosticLabels {
  title: string; signal: string; local: string; remote: string; probes: string; ice: string; dtls: string; channel: string; stunErrors: string
  candidateCount: string; probeCount: string; unavailable: string
  localTraffic?: string; remoteTraffic?: string; trafficCount?: string; notReported?: string
  states: Record<string, string>
  failures: Record<ConnectionFailure, string>
}
function format(template: string, values: Record<string, number>): string {
  return template.replace(/\{(\w+)\}/g, (match, key: string) => key in values ? String(values[key]) : match)
}
export function diagnosticItems(snapshot: ConnectionSnapshot, labels: DiagnosticLabels): { label: string; value: string }[] {
  const state = (value: string) => labels.states[value] || value
  const counts = (value: ConnectionSnapshot['local']) => format(labels.candidateCount, { local: value.host, mapped: value.srflx + value.prflx })
  const items = [
    { label: labels.signal, value: `${snapshot.signalingUrl} · ${state(snapshot.socketState)}` },
    { label: labels.local, value: counts(snapshot.local) },
    { label: labels.remote, value: counts(snapshot.remote) },
    { label: labels.probes, value: snapshot.probes.pairs ? format(labels.probeCount, snapshot.probes) : labels.unavailable },
    { label: labels.ice, value: (snapshot.transportMode === 'udp-multi' ? 'UDP · ' : '') + state(snapshot.iceState) },
    { label: labels.dtls, value: (snapshot.transportMode === 'udp-multi' ? 'AES-256-GCM · ' : '') + state(snapshot.dtlsState) },
    { label: labels.channel, value: state(snapshot.channelState) },
  ]
  if (labels.trafficCount && (snapshot.transportMode !== 'udp-multi' || snapshot.traffic || snapshot.remoteTraffic)) {
    const traffic = (value: ConnectionSnapshot['traffic']) => labels.trafficCount!.replace(/\{(\w+)\}/g, (_match, key: string) => {
      const count = value?.[key as keyof NonNullable<ConnectionSnapshot['traffic']>]
      return typeof count === 'number' ? String(count) : (labels.notReported || '—')
    })
    items.push({ label: labels.localTraffic || labels.probes, value: traffic(snapshot.traffic) },
      { label: labels.remoteTraffic || labels.remote, value: traffic(snapshot.remoteTraffic) })
  }
  if (snapshot.stunErrors.length) items.push({ label: labels.stunErrors, value: snapshot.stunErrors.map(item => `${item.server} (${item.code})`).join(' · ') })
  return items
}
export function connectionFailureMessage(snapshot: ConnectionSnapshot, original: string, labels: DiagnosticLabels): string {
  // Preserve explicit HTTP/auth/policy errors; only classify observed connection failures.
  if (snapshot.transportMode === 'udp-multi') return original
  if (!/timed out|WebSocket|DataChannel failed|hole-punching failed/i.test(original)) return original
  return labels.failures[classifyConnectionFailure(snapshot)]
}

export function translatedDiagnosticLabels(translate: (key: string) => string): DiagnosticLabels {
  const prefix = 'webrtcP2p.diagnostics.'
  const keys = ['title', 'signal', 'local', 'remote', 'probes', 'ice', 'dtls', 'channel', 'stunErrors', 'candidateCount', 'probeCount', 'unavailable', 'localTraffic', 'remoteTraffic', 'trafficCount', 'notReported']
  const states = ['new', 'connecting', 'checking', 'connected', 'completed', 'failed', 'closed', 'disconnected', 'open', 'closing']
  const failures: ConnectionFailure[] = ['configuration', 'pairing', 'signal_connect', 'signal_ready', 'signal_lost', 'answer', 'local_candidates', 'remote_candidates', 'ice_path', 'udp_blocked', 'no_public_candidate', 'dtls', 'datachannel', 'authentication']
  return {
    ...Object.fromEntries(keys.map(key => [key, translate(prefix + key)])),
    states: Object.fromEntries(states.map(key => [key, translate(prefix + 'states.' + key)])),
    failures: Object.fromEntries(failures.map(key => [key, translate(prefix + 'failures.' + key)])),
  } as DiagnosticLabels
}


/** Keep reports limited to observed connection evidence, never configuration or tickets. */
export function connectionDiagnosticReport(input: {
  deviceId: string; mode: string; error: string; snapshot?: ConnectionSnapshot | null
  timings: { stage: string; durationMs: number }[]; pairKey: string
}): string {
  const report = JSON.stringify({ timestamp: new Date().toISOString(), deviceId: input.deviceId,
    mode: input.mode, userAgent: typeof navigator === 'undefined' ? '' : navigator.userAgent, error: input.error, timings: input.timings, diagnostics: input.snapshot || null }, null, 2)
  return input.pairKey ? report.split(input.pairKey).join('[redacted]') : report
}
