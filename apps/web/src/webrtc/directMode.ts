export type DirectConnectionMode = 'auto' | 'webrtc' | 'udp-multi' | 'ipv6' | 'lan'

export const DIRECT_CONNECTION_MODES = ['auto', 'webrtc', 'udp-multi', 'ipv6', 'lan'] as const

export interface NativeUdpDirectBridge {
  postMessage(message: string | ArrayBuffer): void
  onmessage: ((event: { data: string | ArrayBuffer }) => void) | null
}

declare global {
  interface Window {
    WorkStepUdpDirect?: NativeUdpDirectBridge
    WorkStepDirectResources?: { readonly baseURL: string }
  }
}

const STORAGE_PREFIX = 'workstep:p2p-mode:'

export function hasNativeUdpDirect(): boolean {
  return typeof window !== 'undefined' && Boolean(window.WorkStepUdpDirect)
}

export function isDirectConnectionMode(value: unknown): value is DirectConnectionMode {
  return typeof value === 'string' && (DIRECT_CONNECTION_MODES as readonly string[]).includes(value)
}

export function loadDirectMode(deviceId: string): DirectConnectionMode {
  if (!deviceId || typeof window === 'undefined') return 'auto'
  try {
    const raw = window.localStorage.getItem(`${STORAGE_PREFIX}${deviceId}`)
    if (!isDirectConnectionMode(raw)) return 'auto'
    if (raw === 'udp-multi' && !hasNativeUdpDirect()) return 'auto'
    return raw
  } catch {
    return 'auto'
  }
}

export function saveDirectMode(deviceId: string, mode: DirectConnectionMode): void {
  if (!deviceId || typeof window === 'undefined') return
  try {
    window.localStorage.setItem(`${STORAGE_PREFIX}${deviceId}`, mode)
  } catch {
    /* ignore storage failures */
  }
}
