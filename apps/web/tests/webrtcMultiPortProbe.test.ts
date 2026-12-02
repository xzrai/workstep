import test from 'node:test'
import assert from 'node:assert/strict'
import { runWebRtcMultiPortProbe } from '../src/webrtc/webrtcMultiPortProbe'
import type { connectWebRtcDirect, WebRtcConnectionHandle } from '../src/webrtc/peerClient'

function handle(close: () => void, ping = async () => 19): WebRtcConnectionHandle {
  return { close, addressFamily: 'ipv4', candidateInfo: { localType: 'srflx', remoteType: 'prflx', testedPath: 'ipv4-punch' }, transport: { ping } } as unknown as WebRtcConnectionHandle
}

test('races four browser ICE sessions and closes late losers after verified ping', async () => {
  const pending: ((value: WebRtcConnectionHandle) => void)[] = []
  let closed = 0
  const connect = (async options => {
    assert.equal(options.multiPortProbe, true)
    assert.equal(options.addressFamily, 'ipv4')
    assert.equal(options.testPath, 'ipv4-punch')
    return new Promise(resolve => pending.push(resolve))
  }) as typeof connectWebRtcDirect
  const result = runWebRtcMultiPortProbe({ deviceId: 'device', pairKey: 'a'.repeat(32) }, connect)
  assert.equal(pending.length, 4)
  pending[1](handle(() => closed++))
  const winner = await result
  assert.equal(winner.rttMs, 19)
  assert.equal(winner.winner, 2)
  for (const i of [0, 2, 3]) pending[i](handle(() => closed++))
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.equal(closed, 3)
  winner.handle.close()
  assert.equal(closed, 4)
})

test('rejects an unverified route and keeps racing after a failed ping', async () => {
  let index = 0, closed = 0
  const connect = (async () => {
    const i = index++
    const h = handle(() => closed++, async () => { if (i === 1) throw new Error('ping failed'); return 22 })
    if (i === 0) h.candidateInfo.testedPath = 'lan'
    if (i === 3) throw new Error('ICE failed')
    return h
  }) as typeof connectWebRtcDirect
  const result = await runWebRtcMultiPortProbe({ deviceId: 'd', pairKey: 'a'.repeat(32) }, connect)
  assert.equal(result.winner, 3)
  assert.equal(closed, 2)
  result.handle.close()
})

test('stop aborts all attempts promptly and closes handles returned after cancellation', async () => {
  const controller = new AbortController()
  let aborted = 0, closed = 0
  const pending: ((value: WebRtcConnectionHandle) => void)[] = []
  const connect = (options => new Promise(resolve => {
    options.signal!.addEventListener('abort', () => aborted++)
    pending.push(resolve)
  })) as typeof connectWebRtcDirect
  const result = runWebRtcMultiPortProbe({ deviceId: 'd', pairKey: 'a'.repeat(32), signal: controller.signal }, connect)
  controller.abort()
  await assert.rejects(result, { name: 'AbortError' })
  assert.equal(aborted, 4)
  for (const resolve of pending) resolve(handle(() => closed++))
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.equal(closed, 4)
})

test('all failures settle with a useful error', async () => {
  const connect = (async () => { throw new Error('Desktop update required') }) as typeof connectWebRtcDirect
  await assert.rejects(runWebRtcMultiPortProbe({ deviceId: 'd', pairKey: 'a'.repeat(32) }, connect), /Desktop update required/)
})
