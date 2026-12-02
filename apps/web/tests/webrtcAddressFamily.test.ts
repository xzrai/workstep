import test from 'node:test'
import assert from 'node:assert/strict'
import { candidateMatchesFamily, filterSdpFamily } from '../src/webrtc/addressFamily'

test('family isolation filters numeric candidates but preserves mDNS resolution and SDP credentials', () => {
  const v4 = 'candidate:1 1 udp 123 192.0.2.1 5000 typ host'
  const v6 = 'candidate:2 1 udp 123 2001:db8::1 5000 typ host'
  const mdns = 'candidate:3 1 udp 123 hidden.local 5000 typ host'
  assert.equal(candidateMatchesFamily(v4, 'ipv6'), false)
  assert.equal(candidateMatchesFamily(v6, 'ipv6'), true)
  assert.equal(candidateMatchesFamily(v6, 'ipv4'), false)
  assert.equal(candidateMatchesFamily(mdns, 'ipv6'), true)
  assert.equal(candidateMatchesFamily(v4, 'auto'), true)
  const sdp = `v=0\r\na=ice-ufrag:secret\r\na=${v4}\r\na=${v6}\r\n`
  const filtered = filterSdpFamily(sdp, 'ipv6')
  assert.equal(filtered.includes(v4), false)
  assert.equal(filtered.includes(v6), true)
  assert.equal(filtered.includes('a=ice-ufrag:secret'), true)
})

test('LAN and IPv4 punch offer different UDP candidate types', () => {
  const lines = [
    'a=candidate:1 1 UDP 9 192.168.1.10 4000 typ host',
    'a=candidate:2 1 UDP 9 203.0.113.7 4001 typ srflx',
    'a=candidate:3 1 TCP 9 192.168.1.10 4002 typ host',
    'a=ice-ufrag:abcd',
  ]
  assert.equal(filterSdpFamily(lines.join('\r\n'), 'ipv4', 'lan'), [lines[0], lines[3]].join('\r\n'))
  assert.equal(filterSdpFamily(lines.join('\r\n'), 'ipv4', 'ipv4-punch'), [lines[1], lines[3]].join('\r\n'))
})
