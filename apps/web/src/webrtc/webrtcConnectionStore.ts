import { create } from 'zustand'

export interface WebRtcConnectionState {
  connected: boolean
  reconnecting: boolean
  latencyMs: number | null
  deviceName: string
  transportMode?: 'webrtc' | 'udp-multi'
  addressFamily?: string
  testedPath?: string
}

export const useWebRtcConnectionStore = create<WebRtcConnectionState>(() => ({
  connected: false,
  reconnecting: false,
  latencyMs: null,
  deviceName: '',
  transportMode: undefined,
  addressFamily: '',
  testedPath: undefined,
}))

export type DirectConnectionLabelKey =
  | 'webrtcP2p.directConnected'
  | 'webrtcP2p.directConnectedIpv6'
  | 'webrtcP2p.directConnectedIpv4'
  | 'webrtcP2p.directConnectedLan'
  | 'webrtcP2p.directConnectedUdpMulti'

export function directConnectionLabelKey(conn: {
  transportMode?: 'webrtc' | 'udp-multi'
  addressFamily?: string
  testedPath?: string
}): DirectConnectionLabelKey {
  if (conn.transportMode === 'udp-multi') return 'webrtcP2p.directConnectedUdpMulti'
  if (conn.addressFamily === 'ipv6') return 'webrtcP2p.directConnectedIpv6'
  if (conn.testedPath === 'lan') return 'webrtcP2p.directConnectedLan'
  if (conn.addressFamily === 'ipv4') return 'webrtcP2p.directConnectedIpv4'
  return 'webrtcP2p.directConnected'
}

export function formatLatencyDisplay(latencyMs: number | null): {
  valid: boolean
  value: number | null
  suffix: string
  modifierClass: string
} {
  if (latencyMs === null || !Number.isFinite(latencyMs) || latencyMs < 0) {
    return { valid: false, value: null, suffix: '', modifierClass: '' }
  }
  const value = Math.round(latencyMs)
  const modifierClass = value > 1000
    ? ' gateway-connection-latency--slow'
    : value >= 500
      ? ' gateway-connection-latency--warning'
      : ''
  return { valid: true, value, suffix: ` · ${value} ms`, modifierClass }
}
