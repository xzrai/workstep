export type AddressFamily = 'auto' | 'ipv4' | 'ipv6'

/** Keep mDNS candidates: only the remote ICE agent can resolve their family. */
export function candidateMatchesFamily(candidate: string, family: AddressFamily): boolean {
  if (family === 'auto') return true
  const address = candidate.trim().split(/\s+/)[4] || ''
  if (address.endsWith('.local')) return true
  return family === 'ipv6' ? address.includes(':') : /^\d+\.\d+\.\d+\.\d+$/.test(address)
}

export type DirectTestPath = 'lan' | 'ipv4-punch'

export function isLocalIpv4CandidateAddress(address: string): boolean {
  return address.endsWith('.local')
    || /^(10\.|127\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.)/.test(address)
}

export function candidateMatchesPath(candidate: string, path?: DirectTestPath): boolean {
  if (!path) return true
  const parts = candidate.trim().split(/\s+/)
  if (parts[2]?.toLowerCase() !== 'udp') return false
  if (path === 'ipv4-punch') return ['srflx', 'prflx'].includes(parts[7])
  return parts[7] === 'host' && isLocalIpv4CandidateAddress(parts[4] || '')
}

export function filterSdpFamily(sdp: string, family: AddressFamily, path?: DirectTestPath): string {
  if (family === 'auto' && !path) return sdp
  return sdp.split(/\r?\n/).filter(line => !line.startsWith('a=candidate:') ||
    (candidateMatchesFamily(line.slice(2), family) && candidateMatchesPath(line.slice(2), path))).join('\r\n')
}
