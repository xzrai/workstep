import './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import { installDomEnvironment } from './helpers/domEnv'
import { runTcpProbe } from '../src/webrtc/tcpProbeClient'

for (const scenario of ['success','desktop-failure','late-desktop-report','lost-desktop-report']) {
  const desktopConfirmed = scenario === 'success'
  const phoneFailed = scenario.endsWith('report')
  test(`UDP probe outcome and desktop counters: ${scenario}`,async () => {
    const {window}=installDomEnvironment(); window.happyDOM.setURL('https://signal.example/p2p/device/')
    const previous={fetch:globalThis.fetch,socket:globalThis.WebSocket}
    const signals: Record<string,unknown>[]=[], calls: Record<string,unknown>[]=[]
    const bridge={onmessage:null as ((event:{data:string})=>void)|null,postMessage(raw:string) {
      const request=JSON.parse(raw); calls.push(request)
      if (request.type==='cancel') return
      queueMicrotask(()=>bridge.onmessage?.({data:JSON.stringify({id:request.id,type:phoneFailed && request.type==='udp_punch'?'error':request.type,udp_probe_version:1,
        host:'8.8.8.8',port:12345,candidatePorts:[12345,23456],authenticated:request.type==='udp_punch',opened:256,sent:400,received:5,validReceived:4,rtt_ms:22})}))
    }}
    Object.assign(window,{WorkStepTcpProbe:bridge})
    class Socket {
      static OPEN=1; readyState=1
      onmessage?: (event:{data:string})=>void; onclose?: ()=>void
      constructor() { queueMicrotask(()=>this.onmessage?.({data:'{"type":"client_ready"}'})) }
      send(raw:string) {
        const message=JSON.parse(raw); signals.push(message)
        if (message.type==='offer') queueMicrotask(()=>{
          this.onmessage?.({data:JSON.stringify({type:'answer',udp_probe_version:1,udp_probe:{host:'1.1.1.1',port:4567},udp_diagnostics:{stage:'ready',sent:0,received:0,validReceived:0,candidateCount:2}})})
          if (scenario === 'lost-desktop-report') { setTimeout(()=>this.close(),5); return }
          setTimeout(()=>this.onmessage?.({data:JSON.stringify({type:'answer',udp_probe_version:1,
            udp_outcome:desktopConfirmed?'success':undefined,error:desktopConfirmed?undefined:'udp_punch_failed',
            udp_diagnostics:{stage:'probing',sent:2048,received:8,validReceived:7,authenticated:desktopConfirmed,peer:'8.8.8.8:23456'}})}),5)
        })
      }
      close() { this.readyState=3; this.onclose?.() }
    }
    globalThis.WebSocket=Socket as unknown as typeof WebSocket
    globalThis.fetch=async input=>String(input).includes('/config') ? Response.json({pair_key_salt:'salt'})
      : Response.json({p2p_ticket:'ticket',session_token:'token'})
    try {
      let latest: Record<string,unknown> = {}
      const call=runTcpProbe({deviceId:'device',pairKey:'a'.repeat(32),signal:new AbortController().signal,udpMode:true,onStage(){},onDiagnostics(value){ latest={...value} }})
      if(desktopConfirmed) assert.equal(await call,22)
      else await assert.rejects(call,/udp_punch_failed/)
      assert.deepEqual(calls.map(x=>x.type),['udp_prepare','udp_punch','cancel'])
      assert.equal(signals[0].type,'offer')
      assert.deepEqual((signals[0].udp_probe as {candidatePorts:number[]}).candidatePorts,[12345,23456])
      assert.equal(JSON.stringify(signals).includes(String(calls[0].secret)),false)
      assert.equal(JSON.stringify(signals).includes('a'.repeat(32)),false)
      if (scenario==='lost-desktop-report') {
        assert.equal(latest.desktopCandidateCount,2)
        assert.equal(latest.desktopSent,undefined)
        assert.equal(latest.desktopStage,'ready')
        return
      }
      const report=signals.at(-1)?.udp_report as Record<string,unknown>
      assert.equal(report.test,'udp-multi-v1'); assert.equal(report.desktopValidReceived,7)
      assert.equal(report.outcome,desktopConfirmed?'success':'failed')
      assert.equal(report.desktopPeer,'8.8.8.8:23456')
    } finally {globalThis.fetch=previous.fetch;globalThis.WebSocket=previous.socket;await window.happyDOM.close()}
  })
}
