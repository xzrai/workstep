import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'

const source = readFileSync(new URL('../WorkStep/Resources/bridge.js', import.meta.url), 'utf8')
function page(origin, topFrame = true, pathname = '/p2p/device/', entry = '/p2p/device/') {
  const messages = [], listeners = {}
  const window = { location: { origin, pathname }, webkit: { messageHandlers: { workstep: { postMessage: value => messages.push(value) } } },
    addEventListener: (type, callback) => { listeners[type] = callback } }
  window.top = topFrame ? window : {}
  const context = { window, location: window.location, URL, __workstepOrigin: 'https://host', __workstepP2pEntry: entry, __workstepResourceBase: 'workstep-resource://test/', btoa, Uint8Array }
  vm.runInNewContext(source, context)
  return { window, messages, listeners }
}
test('bridge exists only on configured origin in main frame', () => {
  assert.equal(page('https://identity').window.WorkStepIOS, undefined)
  assert.equal(page('https://host', false).window.WorkStepIOS, undefined)
  assert.ok(page('https://host').window.WorkStepIOS)
})
test('bridge forwards bounded JSON without exposing Android identity', () => {
  const { window, messages } = page('https://host')
  window.WorkStepIOS.postMessage('{"type":"notify","id":"one"}')
  window.WorkStepIOS.postMessage('invalid')
  window.WorkStepIOS.postMessage('x'.repeat(70000))
  assert.equal(messages.length, 1)
  assert.equal(messages[0].id, 'one')
  assert.equal(window.WorkStepAndroid, undefined)
})
test('diagnostics omit page content and URL secrets', () => {
  const { listeners, messages } = page('https://host')
  listeners.error({ filename: 'https://host/assets/main.js?token=secret#secret', lineno: 2,
    message: 'sensitive user content', error: { name: 'TypeError' } })
  assert.equal(messages[0].code, 'TypeError')
  assert.equal(messages[0].path, '/assets/main.js')
  assert.ok(!JSON.stringify(messages).includes('secret'))
  assert.ok(!JSON.stringify(messages).includes('sensitive'))
})

test('system speech bridge forwards bounded requests and receives per-utterance acknowledgements', () => {
  const { window, messages } = page('https://host')
  assert.ok(window.WorkStepSpeech)
  let result
  window.WorkStepSpeech.onmessage = event => { result = JSON.parse(event.data) }
  window.WorkStepSpeech.postMessage(JSON.stringify({type:'speak',id:'one',text:'你好',rate:1,volume:1}))
  window.WorkStepSpeech.postMessage(JSON.stringify({type:'stop',id:'one'}))
  window.WorkStepSpeech.postMessage('invalid')
  window.WorkStepSpeech.postMessage('x'.repeat(70000))
  assert.equal(messages.length, 2)
  assert.equal(messages[0].type, 'systemSpeech')
  assert.equal(messages[0].request.id, 'one')
  assert.equal(messages[1].request.type, 'stop')
  window.WorkStepSpeech.onmessage({data:JSON.stringify({id:'one',status:'done'})})
  assert.equal(result.status, 'done')
  assert.equal(page('https://identity').window.WorkStepSpeech, undefined)
  assert.equal(page('https://host',false).window.WorkStepSpeech, undefined)
})

test('P2P native bridges forward control and payloads without Android identity', () => {
  const { window, messages } = page('https://host')
  window.WorkStepUdpDirect.postMessage('{"cmd":"prepare","secret":"test"}')
  window.WorkStepUdpDirect.postMessage('Bbinary')
  window.WorkStepTcpProbe.postMessage('{"id":1,"type":"udp_compare"}')
  assert.equal(messages[0].type, 'udpDirect')
  assert.equal(messages[1].raw, 'Bbinary')
  assert.equal(messages[2].type, 'directTest')
  assert.equal(page('https://identity').window.WorkStepUdpDirect, undefined)
  assert.equal(page('https://host', false).window.WorkStepTcpProbe, undefined)
  assert.equal(window.WorkStepAndroid, undefined)
})

test('native networking is unavailable on other devices and normal gateway pages', () => {
  assert.equal(page('https://host', true, '/p2p/device-evil/').window.WorkStepUdpDirect, undefined)
  assert.equal(page('https://host', true, '/p2p/other/').window.WorkStepTcpProbe, undefined)
  assert.equal(page('https://host', true, '/p2p/device/', '').window.WorkStepUdpDirect, undefined)
  assert.equal(page('https://host', true, '/p2p/device/chat').window.WorkStepUdpDirect !== undefined, true)
  const { window, messages } = page('https://host')
  window.WorkStepP2p.postMessage('settings')
  assert.equal(messages[0].request.type, 'settings')
  window.WorkStepTcpProbe.postMessage('x'.repeat(2049))
  assert.equal(messages.length, 1)
  assert.throws(() => window.WorkStepUdpDirect.postMessage(new ArrayBuffer(1)))
})

test('native resource bridge uses the authenticated transport and bounds paths', async () => {
  const { window, messages, listeners } = page('https://host')
  const paths = []
  window.__workstepDirect = {handle: {transport: {isOpen: true, fetch: async path => {
    paths.push(path)
    return new Response('export const value=1', {headers:{'content-type':'text/javascript'}})
  }}}}
  assert.equal(window.WorkStepDirectResources.baseURL, 'workstep-resource://test/')
  listeners['workstep:direct-native-resource']({detail:{id:'test',path:'/assets/main.js'}})
  listeners['workstep:direct-native-resource']({detail:{id:'bad',path:'//other.example/file'}})
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(paths, ['/assets/main.js'])
  assert.equal(messages[0].type, 'directResource')
  assert.equal(messages[0].status, 200)
  assert.equal(atob(messages[0].body), 'export const value=1')
})
