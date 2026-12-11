import './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import { installDomEnvironment } from './helpers/domEnv'
import { runTcpProbe } from '../src/webrtc/tcpProbeClient'

test('TCP uses native port mapping and sends no probe secret through signaling', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://signal.example/p2p/device/')
  const previous = { fetch: globalThis.fetch, socket: globalThis.WebSocket }
  const signals: Record<string, unknown>[] = []
  const calls: Record<string, unknown>[] = []
  const bridge = { onmessage: null as ((event: {data: string}) => void) | null, postMessage(raw: string) {
    const request = JSON.parse(raw); calls.push(request)
    if (request.type === 'cancel') return
    queueMicrotask(() => bridge.onmessage?.({data: JSON.stringify({id:request.id,type:request.type==='mapping_check'?'mapping_result':'done',host:'192.0.2.1',port:4567,rtt_ms:12,listenWindows:2,inboundAccepted:1,mapping_check_version:1,tcp_mapping_status:'changed',comparison_host:'192.0.2.1',comparison_port:4568,local_port:5000,comparison_local_port:5000,udp_host:'192.0.2.3',udp_port:6000,udp_second_host:'192.0.2.3',udp_second_port:6000,udp_local_port:6000,udp_mapping_status:'same'})}))
  } }
  Object.assign(window, { WorkStepTcpProbe: bridge })
  class Socket {
    static OPEN = 1
    readyState = 1
    onmessage?: (event: { data: string }) => void
    onclose?: () => void
    constructor() { queueMicrotask(() => this.onmessage?.({data:'{"type":"client_ready"}'})) }
    send(raw: string) { const message=JSON.parse(raw); signals.push(message); if(message.type==='tcp_offer')queueMicrotask(()=>this.onmessage?.({data:'{"type":"tcp_answer","tcp_probe_version":2,"host":"192.0.2.2","port":5678}'})) }
    close() { this.readyState=3; this.onclose?.() }
  }
  globalThis.WebSocket = Socket as unknown as typeof WebSocket
  globalThis.fetch = async input => String(input).includes('/config')
    ? Response.json({pair_key_salt:'salt',tcp_stun:{host:'signal.example',port:3478}})
    : Response.json({p2p_ticket:'private-ticket',session_token:'private-token'})
  try {
    const stages: string[] = []
    const evidence: import('../src/webrtc/tcpProbeClient').TcpProbeDiagnostics[] = []
    const result = await runTcpProbe({onDiagnostics:value=>evidence.push(value),deviceId:'device',pairKey:'a'.repeat(32),signal:new AbortController().signal,onStage:stage=>stages.push(stage)})
    assert.equal(result,12)
    assert.deepEqual(stages,['configuration','pairing','signaling','tcpMapping','exchange','tcpPunch'])
    assert.equal(typeof calls[0].secret,'string')
    assert.match(String(calls[0].secret),/^[a-f0-9]{64}$/)
    assert.equal(JSON.stringify(signals).includes(String(calls[0].secret)),false)
    assert.equal(JSON.stringify(signals).includes('a'.repeat(32)),false)
    assert.deepEqual(signals[0],{type:'tcp_offer',host:'192.0.2.1',port:4567})
    assert.equal(calls[0].host,'stun.nextcloud.com')
    assert.equal(calls[0].port,443)
    assert.equal(calls[1].type,'punch')
    assert.equal(calls.at(-1)?.type,'cancel')
    assert.equal(evidence.at(-1)?.tcpMappingStatus,'changed')
    assert.equal(evidence.at(-1)?.udpMappingStatus,'same')
    assert.equal(evidence.at(-1)?.tcpLocalPort,5000)
    assert.equal(evidence.at(-1)?.listenWindows,2)
    assert.equal(evidence.at(-1)?.inboundAccepted,1)
    const before=signals.filter(x=>x.type==='tcp_offer').length
    assert.equal(await runTcpProbe({deviceId:'device',pairKey:'a'.repeat(32),signal:new AbortController().signal,onStage(){},mappingOnly:true}),0)
    assert.equal(signals.filter(x=>x.type==='tcp_offer').length,before)
    assert.equal((signals.at(-1)?.tcp_report as Record<string,unknown>).outcome,'mapping_checked')
  } finally { globalThis.fetch=previous.fetch;globalThis.WebSocket=previous.socket;await window.happyDOM.close() }
})

test('browser without native TCP bridge reports unsupported before any network request', async () => {
  const { window } = installDomEnvironment()
  try {
    await assert.rejects(runTcpProbe({deviceId:'device',pairKey:'a'.repeat(32),signal:new AbortController().signal,onStage(){}}), /tcp_native_required/)
  } finally { await window.happyDOM.close() }
})

for (const failureStage of ['prepare', 'punch', 'desktopMapping'] as const) {
  test(`TCP preserves failure phase: ${failureStage}`, async () => {
    const { window } = installDomEnvironment()
    window.happyDOM.setURL('https://signal.example/p2p/device/')
    const previous = { fetch: globalThis.fetch, socket: globalThis.WebSocket }
    let offered = false
    const bridge = { onmessage: null as ((event: {data: string}) => void) | null, postMessage(raw: string) {
      const request = JSON.parse(raw)
      if (request.type === 'cancel') return
      queueMicrotask(() => bridge.onmessage?.({data: JSON.stringify({id:request.id,
        type:request.type === (failureStage === 'prepare' ? 'mapping_check' : failureStage) ? 'error' : 'mapping_result',mapping_check_version:1,stage:'connecting',error_type:'SocketTimeoutException',host:'192.0.2.1',port:4567})}))
    } }
    Object.assign(window, { WorkStepTcpProbe: bridge })
    class Socket {
      static OPEN = 1
      readyState = 1
      onmessage?: (event: {data:string}) => void
      onclose?: () => void
      constructor() { queueMicrotask(() => this.onmessage?.({data:'{"type":"client_ready"}'})) }
      send(raw:string) {
        if (JSON.parse(raw).type !== 'tcp_offer') return
        offered = true
        queueMicrotask(() => this.onmessage?.({data:JSON.stringify(failureStage === 'desktopMapping'
          ? {type:'tcp_answer',error:'tcp_desktop_mapping_failed',diagnostics:{stage:'mapping',errorType:'TimeoutError'}} : {type:'tcp_answer',tcp_probe_version:2,host:'192.0.2.2',port:5678})}))
      }
      close() { this.readyState=3; this.onclose?.() }
    }
    globalThis.WebSocket = Socket as unknown as typeof WebSocket
    globalThis.fetch = async input => String(input).includes('/config')
      ? Response.json({pair_key_salt:'salt',tcp_stun:{host:'signal.example',port:3478}})
      : Response.json({p2p_ticket:'ticket',session_token:'token'})
    try {
      const reports: import('../src/webrtc/tcpProbeClient').TcpProbeDiagnostics[] = []
      const expected = failureStage === 'prepare' ? 'tcp_mapping_failed' : failureStage === 'punch' ? 'tcp_punch_failed' : 'tcp_desktop_mapping_failed'
      await assert.rejects(runTcpProbe({deviceId:'device',pairKey:'a'.repeat(32),signal:new AbortController().signal,onStage(){},onDiagnostics:value=>reports.push(value)}), new RegExp(expected))
      if (failureStage !== 'desktopMapping') {
        assert.equal(reports.at(-1)?.nativeStage,'connecting')
        assert.equal(reports.at(-1)?.errorType,'SocketTimeoutException')
        assert.equal(reports.at(-1)?.endpoint,failureStage === 'prepare' ? 'stun.nextcloud.com:443' : '192.0.2.2:5678')
      }
      assert.equal(JSON.stringify(reports).includes('a'.repeat(32)),false)
      assert.equal(offered, failureStage !== 'prepare')
    } finally { globalThis.fetch=previous.fetch; globalThis.WebSocket=previous.socket; await window.happyDOM.close() }
  })
}

test('UDP multi-port signaling errors report UDP signaling codes instead of TCP punch timeout', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://signal.example/p2p/device/')
  const previous = { fetch: globalThis.fetch, socket: globalThis.WebSocket }
  const bridge = { onmessage: null as ((event: { data: string }) => void) | null, postMessage() {} }
  Object.assign(window, { WorkStepTcpProbe: bridge })
  globalThis.fetch = async input => String(input).includes('/config')
    ? Response.json({ pair_key_salt: 'salt' })
    : Response.json({ p2p_ticket: 'ticket', session_token: 'token' })

  try {
    // 1. WebSocket close before client_ready -> udp_signal_failed
    class CloseSocket {
      static OPEN = 1
      readyState = 1
      onclose?: () => void
      constructor() { queueMicrotask(() => { this.readyState = 3; this.onclose?.() }) }
      send() {}
      close() {}
    }
    globalThis.WebSocket = CloseSocket as unknown as typeof WebSocket
    await assert.rejects(
      runTcpProbe({ udpMode: true, deviceId: 'device', pairKey: 'a'.repeat(32), signal: new AbortController().signal, onStage() {} }),
      /udp_signal_failed/,
    )

    // 2. Signaling server error message -> fail fast with error code instead of hanging 10s
    class ErrorMsgSocket {
      static OPEN = 1
      readyState = 1
      onmessage?: (event: { data: string }) => void
      constructor() { queueMicrotask(() => this.onmessage?.({ data: '{"type":"error","code":"device_offline"}' })) }
      send() {}
      close() {}
    }
    globalThis.WebSocket = ErrorMsgSocket as unknown as typeof WebSocket
    await assert.rejects(
      runTcpProbe({ udpMode: true, deviceId: 'device', pairKey: 'a'.repeat(32), signal: new AbortController().signal, onStage() {} }),
      /device_offline/,
    )

    // 3. Signaling timeout -> udp_signal_timeout (never tcp_probe_timeout)
    const origSetTimeout = globalThis.setTimeout
    globalThis.setTimeout = ((fn: () => void) => origSetTimeout(fn, 5)) as typeof setTimeout
    try {
      class SilentSocket {
        static OPEN = 1
        readyState = 1
        send() {}
        close() {}
      }
      globalThis.WebSocket = SilentSocket as unknown as typeof WebSocket
      await assert.rejects(
        runTcpProbe({ udpMode: true, deviceId: 'device', pairKey: 'a'.repeat(32), signal: new AbortController().signal, onStage() {} }),
        /udp_signal_timeout/,
      )
    } finally {
      globalThis.setTimeout = origSetTimeout
    }
  } finally {
    globalThis.fetch = previous.fetch
    globalThis.WebSocket = previous.socket
    await window.happyDOM.close()
  }
})
