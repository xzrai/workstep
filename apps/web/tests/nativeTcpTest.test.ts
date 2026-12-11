import './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import { installDomEnvironment } from './helpers/domEnv'
import { mountNativeTcpTest } from '../src/webrtc/bootstrap/nativeTcpTest'
import { zhCN } from '../src/i18n/locales/zh-CN'
import { enUS } from '../src/i18n/locales/en-US'
import type { runTcpProbe } from '../src/webrtc/tcpProbeClient'

test('bundled test page preserves directional evidence and copies a credential-free report', async () => {
  const { window, document } = installDomEnvironment()
  const root = document.createElement('div'); document.body.append(root)
  let copied = ''
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { async writeText(text: string) { copied = text } } })
  const run: typeof runTcpProbe = async options => {
    options.onStage('tcpPunch')
    options.onDiagnostics?.({stage:'tcpPunch',localEndpoint:'8.8.8.8:4567',remoteEndpoint:'1.1.1.1:5678',
      mode:'connection',listenWindows:4,inboundAccepted:0,attempts:9,connected:0,authenticated:false,nativeStage:'listening_peer',errorType:'IOException',lastErrorType:'SocketTimeoutException'})
    throw new Error('tcp_punch_failed')
  }
  try {
    mountNativeTcpTest(root, 'device', zhCN.webrtcP2p, run)
    assert.equal(root.querySelector('h1')?.textContent, '直连测试')
    const input = root.querySelector<HTMLInputElement>('input')!
    input.value = 'a'.repeat(32); input.dispatchEvent(new Event('input'))
    root.querySelector<HTMLButtonElement>('[data-mode=tcp]')!.click()
    await new Promise(resolve => setTimeout(resolve,0))
    assert.match(root.textContent!, /SocketTimeoutException/)
    assert.match(root.textContent!, /8\.8\.8\.8:4567/)
    assert.equal(root.querySelectorAll('.spinner').length,0)
    root.querySelector<HTMLButtonElement>('.copy')!.click()
    await new Promise(resolve => setTimeout(resolve,0))
    const report = JSON.parse(copied)
    assert.equal(report.listenWindows,4); assert.equal(report.inboundAccepted,0)
    assert.match(root.textContent!, /手机等待电脑连接/)
    assert.equal(report.outcome,'failed'); assert.equal(report.attempts,9)
    assert.equal(copied.includes(input.value),false)
    assert.equal(root.textContent!.includes(input.value),false)
  } finally { await window.happyDOM.close() }
})

test('UDP button runs the multi-port probe and preserves both directions',async () => {
  const {window,document}=installDomEnvironment()
  const root=document.createElement('div'); document.body.append(root)
  let copied=''
  Object.defineProperty(navigator,'clipboard',{configurable:true,value:{async writeText(value:string){copied=value}}})
  const run: typeof runTcpProbe=async options=>{
    assert.equal(options.udpMode,true)
    options.onDiagnostics?.({mode:'udp',stage:'udpPunch',opened:256,sent:400,received:4,validReceived:3,
      desktopSent:512,desktopReceived:6,desktopValidReceived:5,desktopPeer:'8.8.8.8:23456',authenticated:true,desktopAuthenticated:true})
    return 22
  }
  try {
    mountNativeTcpTest(root,'device',zhCN.webrtcP2p,run)
    const input=root.querySelector<HTMLInputElement>('input')!
    input.value='a'.repeat(32); input.dispatchEvent(new Event('input'))
    assert.equal(root.querySelector('button[type=submit]')?.getAttribute('data-mode'),'udp')
    root.querySelector<HTMLButtonElement>('.udp')!.click()
    await new Promise(resolve=>setTimeout(resolve,0))
    assert.match(root.textContent!,/UDP 多端口 直连成功/)
    assert.match(root.textContent!,/400 \/ 4/)
    assert.match(root.textContent!,/512 \/ 6/)
    root.querySelector<HTMLButtonElement>('.copy')!.click()
    await new Promise(resolve=>setTimeout(resolve,0))
    assert.equal(JSON.parse(copied).test,'udp-multi-v1')
    assert.equal(JSON.parse(copied).desktopAuthenticated,true)
    assert.equal(copied.includes(input.value),false)
  } finally {await window.happyDOM.close()}
})

for (const [repeat, status] of [
  ['8.8.8.8:4000', 'UDP 映射对照完成'],
  ['8.8.8.8:9000', '原目标映射已变化'],
  ['SocketTimeoutException', 'UDP 映射对照不完整'],
]) {
  test(`standalone UDP comparison with repeat ${repeat}`, async () => {
    const {window, document} = installDomEnvironment()
    const root = document.createElement('div')
    document.body.append(root)
    let copied = ''
    Object.defineProperty(navigator,'clipboard',{configurable:true,value:{async writeText(value:string){copied=value}}})
    const bridge = {onmessage:null as ((event:{data:string})=>void)|null,postMessage(raw:string){
      const message = JSON.parse(raw)
      if (message.type === 'cancel') return
      assert.equal(message.type, 'udp_compare')
      assert.deepEqual(Object.keys(message).sort(), ['id','type'])
      queueMicrotask(()=>bridge.onmessage?.({data:JSON.stringify({id:message.id,type:message.type,udp_probe_version:1,
        local_port:5000,observations:['8.8.8.8:4000','8.8.8.8:4000','8.8.8.8:7000',repeat]})}))
    }}
    Object.assign(window,{WorkStepTcpProbe:bridge})
    try {
      mountNativeTcpTest(root,'device',zhCN.webrtcP2p)
      const button = root.querySelector<HTMLButtonElement>('[data-mode=compare]')!
      button.click()
      await new Promise(resolve=>setTimeout(resolve,0))
      assert.equal(root.querySelector('[role=status]')!.textContent,status)
      root.querySelector<HTMLButtonElement>('.copy')!.click()
      await new Promise(resolve=>setTimeout(resolve,0))
      const result=JSON.parse(copied)
      assert.equal(result.test,'udp-mapping-control-v1')
      assert.equal(result.observations[3],repeat)
      assert.equal(result.udpLocalPort,5000)
      assert.equal(result.outcome,repeat==='8.8.8.8:4000'?'mapping_checked':'inconclusive')
    } finally { await window.happyDOM.close() }
  })
}

test('renders fully localized English native direct test page without hardcoded Chinese', async () => {
  const { window, document } = installDomEnvironment()
  const root = document.createElement('div'); document.body.append(root)
  const run: typeof runTcpProbe = async options => {
    options.onStage('udpPunch')
    options.onDiagnostics?.({
      mode: 'udp', stage: 'udpPunch', candidateCount: 128, desktopCandidateCount: 128,
      localEndpoint: '1.2.3.4:1000', remoteEndpoint: '5.6.7.8:2000',
      opened: 128, sent: 200, received: 3, validReceived: 3,
      desktopSent: 250, desktopReceived: 3, desktopValidReceived: 3,
      peer: '5.6.7.8:2000', desktopPeer: '1.2.3.4:1000',
      authenticated: true, desktopAuthenticated: true, desktopStage: 'complete',
    })
    return 19
  }
  try {
    mountNativeTcpTest(root, 'device', enUS.webrtcP2p, run)
    const input = root.querySelector<HTMLInputElement>('input')!
    input.value = 'f'.repeat(32); input.dispatchEvent(new Event('input'))
    root.querySelector<HTMLButtonElement>('.udp')!.click()
    await new Promise(resolve => setTimeout(resolve, 0))
    const text = root.textContent || ''
    assert.match(text, /Direct connection test/)
    assert.match(text, /19 ms/)
    assert.doesNotMatch(text, /\p{Script=Han}/u, `Unexpected Chinese characters in English UI: ${text}`)
  } finally { await window.happyDOM.close() }
})
