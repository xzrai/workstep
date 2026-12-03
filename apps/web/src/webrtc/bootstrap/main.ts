import { serveDirectResource } from '../directResourceBridge'
import { copyText } from '../../utils/clipboard'
import { mountDirectTestPage } from './directTestPage'
import { formatTemplate, selectBootstrapMessages, type BootstrapLocale } from './i18n'
import { WebRtcConnectionError, type ConnectionSnapshot, type WebRtcConnectionStage } from '../connectionDiagnostics'
import { connectionDiagnosticReport, diagnosticItems, connectionFailureMessage, type DiagnosticLabels } from '../diagnosticPresentation'
interface BootstrapRtcMessages {
  bootstrap: {
    cancel: string
    testLink: string
    workspaceStage: string
    stageWithPath: string
    loadingWorkspace: string
    swUnsupported: string
    workspaceLoadFailed: string
    workspaceUnavailable: string
    workspaceAssetFailed: string
  }
  steps: Record<WebRtcConnectionStage,string>
  copyDiagnostics: string
  diagnosticsCopied: string
  diagnosticsCopyFailed: string
  diagnostics: DiagnosticLabels
  connectionTest: Record<string,string>
  pairKey: string
  showKey: string
  hideKey: string
  connect: string
  connecting: string
  directMode: string
  directConnected?: string
  directConnectedIpv6?: string
  directConnectedIpv4?: string
  directConnectedLan?: string
  directConnectedUdpMulti?: string
  modes: { auto: string; webrtc: string; udpMulti: string; udpMultiAppOnly: string; ipv6: string; lan: string }
  udpDirectNativeRequired: string
  udpDirectDesktopUpdateRequired: string
}
declare const __WORKSTEP_RTC_LOCALES__: Record<BootstrapLocale, BootstrapRtcMessages>
const { messages: rtcText } = selectBootstrapMessages(__WORKSTEP_RTC_LOCALES__)
const setBusyButton=(button:HTMLButtonElement,label:string)=>{
  const spinner=document.createElement('span')
  spinner.className='spinner'
  button.replaceChildren(spinner,label)
}
import { connectP2pDirect } from '../directConnector'
import { describeDirectPath, hasNativeUdpDirect, isDirectConnectionMode, loadDirectMode, saveDirectMode, type DirectConnectionMode } from '../directMode'
import { fetchWebRtcDeviceConfig, type WebRtcStageTiming } from '../peerClient'
import { consumeWebRtcPairingLink, loadSessionPairKey, saveSessionPairKey, validWebRtcPairKey } from '../pairingLink'
import { webrtcDeviceIdFromPath, webrtcWorkspacePath } from '../webrtcLocation'
import type {} from '../bootstrapConnection'
import './style.css'

const deviceId=webrtcDeviceIdFromPath()
const prefix=webrtcWorkspacePath()
consumeWebRtcPairingLink()
window.addEventListener('vite:preloadError',event=>{
  const url=new URL(location.href)
  if(url.searchParams.has('_workstep_reload'))return
  event.preventDefault();url.searchParams.set('_workstep_reload',String(Date.now()));location.replace(url)
})
const root=document.getElementById('root')!
let workerPrepared=false
let workspaceAttempt=0
let activeCleanup:(()=>void)|undefined
if('serviceWorker' in navigator&&!window.WorkStepDirectResources){
  void navigator.serviceWorker.register('/p2p/rtc-worker.js',{scope:'/p2p/'}).catch(()=>undefined)
}

async function prepareWorker(){
  if(workerPrepared)return
  if(window.WorkStepDirectResources){workerPrepared=true;return}
  if(!('serviceWorker' in navigator))throw new Error(rtcText.bootstrap.swUnsupported)
  await navigator.serviceWorker.register('/p2p/rtc-worker.js',{scope:'/p2p/'})
  await navigator.serviceWorker.ready
  if(!navigator.serviceWorker.controller)await new Promise<void>(resolve=>navigator.serviceWorker.addEventListener('controllerchange',()=>resolve(),{once:true}))
  navigator.serviceWorker.addEventListener('message',event=>{
    if(event.data?.type!=='workstep:direct-resource'||!event.ports[0])return
    const normalizedPath=String(event.data.path).replace(/^\/__r\d+(?=\/)/,'')
    void serveDirectResource(event.ports[0],{path:normalizedPath,range:event.data.range,streaming:event.data.streaming},async(path,init)=>{
      const connection=window.__workstepDirect?.handle
      if(!connection?.transport.isOpen)throw new Error('Direct connection closed')
      return connection.transport.fetch(path,init)
    })
  })
  workerPrepared=true
}

function mountPairPage(onOpenTest:()=>void):()=>void{
const nativeUdp=hasNativeUdpDirect()
document.title='WorkStep'
root.innerHTML=`<div class="modal-overlay webrtc-pair-overlay"><section class="modal webrtc-pair-card" role="dialog" aria-modal="true" aria-labelledby="pair-title"><h1 id="pair-title">WorkStep</h1><form class="webrtc-pair-form"><label for="webrtc-remote-pair-key">${rtcText.pairKey}</label><div class="webrtc-secret-group"><input class="ws-input" id="webrtc-remote-pair-key" type="password" minlength="24" maxlength="128" autocomplete="off" required><button class="btn webrtc-secret-toggle" type="button" aria-label="${rtcText.showKey}" aria-pressed="false"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg></button></div><label for="webrtc-direct-mode">${rtcText.directMode}</label><select class="ws-input webrtc-mode-select" id="webrtc-direct-mode"><option value="auto">${rtcText.modes.auto}</option><option value="webrtc">${rtcText.modes.webrtc}</option><option value="udp-multi"${nativeUdp?'':' disabled'}>${nativeUdp?rtcText.modes.udpMulti:rtcText.modes.udpMultiAppOnly}</option><option value="ipv6">${rtcText.modes.ipv6}</option><option value="lan">${rtcText.modes.lan}</option></select><ol class="webrtc-stage-list" hidden></ol><details class="webrtc-diagnostics" hidden><summary></summary><dl></dl></details><p class="webrtc-pair-error" role="alert" hidden></p><div class="webrtc-error-details" hidden><button class="btn copy-diagnostics" type="button"></button><span role="status"></span></div><div class="webrtc-pair-footer"><button class="btn cancel" type="button">${rtcText.bootstrap.cancel}</button><button class="btn btn-primary" type="submit" disabled>${rtcText.connect}</button></div></form></section></div>`
const testLink=document.createElement('a')
testLink.className='btn direct-test-link';testLink.href='?direct_test=1';testLink.textContent=rtcText.bootstrap.testLink
const pairFooter=root.querySelector('.webrtc-pair-footer')!
const pairActions=document.createElement('div')
pairActions.className='webrtc-pair-actions'
while(pairFooter.firstChild)pairActions.append(pairFooter.firstChild)
pairFooter.append(testLink,pairActions)
testLink.onclick=event=>{
  if(validWebRtcPairKey(input.value.trim()))saveSessionPairKey(deviceId,input.value.trim())
  abort?.abort()
  if(event.button!==0||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return
  event.preventDefault()
  onOpenTest()
}
const input=root.querySelector<HTMLInputElement>('#webrtc-remote-pair-key')!
const modeSelect=root.querySelector<HTMLSelectElement>('#webrtc-direct-mode')!
modeSelect.value=loadDirectMode(deviceId)
modeSelect.onchange=()=>{
  if(!isDirectConnectionMode(modeSelect.value))return
  saveDirectMode(deviceId,modeSelect.value)
  if(busy&&validWebRtcPairKey(input.value.trim())){abort?.abort();void connect(true)}
}
const submit=root.querySelector<HTMLButtonElement>('button[type=submit]')!
const error=root.querySelector<HTMLElement>('.webrtc-pair-error')!
let originalError=''
const copyPanel=root.querySelector<HTMLElement>('.webrtc-error-details')!
const copyButton=copyPanel.querySelector<HTMLButtonElement>('button')!
copyButton.textContent=rtcText.copyDiagnostics
copyButton.onclick=async()=>{const copied=await copyText(connectionDiagnosticReport({deviceId,mode:modeSelect.value,error:originalError||error.textContent||'',snapshot:diagnostics,timings,pairKey:input.value}));copyPanel.querySelector('[role=status]')!.textContent=copied?rtcText.diagnosticsCopied:rtcText.diagnosticsCopyFailed}
const stages=root.querySelector<HTMLOListElement>('.webrtc-stage-list')!
const overlay=root.querySelector<HTMLElement>('.webrtc-pair-overlay')!
const viewport=()=>{overlay.style.setProperty('--app-viewport-height',`${window.visualViewport?.height||innerHeight}px`)}
viewport();window.visualViewport?.addEventListener('resize',viewport);window.addEventListener('resize',viewport)
const labels={...rtcText.steps,workspace:rtcText.bootstrap.workspaceStage}
const diagnosticPanel=root.querySelector<HTMLDetailsElement>('.webrtc-diagnostics')!
diagnosticPanel.querySelector('summary')!.textContent=rtcText.diagnostics.title
let diagnostics:ConnectionSnapshot|undefined
function renderDiagnostics(){
  copyPanel.hidden=error.hidden
  if(error.hidden)copyPanel.querySelector('[role=status]')!.textContent=''
  diagnosticPanel.hidden=!diagnostics
  if(!diagnostics)return
  diagnosticPanel.querySelector('dl')!.replaceChildren(...diagnosticItems(diagnostics,rtcText.diagnostics).map(item=>{const row=document.createElement('div'),name=document.createElement('dt'),value=document.createElement('dd');name.textContent=item.label;value.textContent=item.value;row.append(name,value);return row}))
}
type Timing={stage:WebRtcStageTiming['stage']|'workspace';durationMs:number}
let abort:AbortController|undefined, timings:Timing[]=[],stageStarted=0,busy=false,connectSeq=0,disposed=false,resolvedPath=''
function renderStages(){
  const names=Object.keys(labels) as (keyof typeof labels)[]
  stages.replaceChildren(...names.map(name=>{
    const item=document.createElement('li'),label=document.createElement('span'),elapsed=document.createElement('span')
    const index=timings.findIndex(stage=>stage.stage===name)
    const current=index>=0&&index===timings.length-1
    label.textContent=name==='workspace'&&resolvedPath?formatTemplate(rtcText.bootstrap.stageWithPath,{stage:labels[name],path:resolvedPath}):labels[name]
    elapsed.textContent=index<0?'—':`${((timings[index].durationMs+(busy&&current?performance.now()-stageStarted:0))/1000).toFixed(1)} ${rtcText.connectionTest.seconds}`
    if(current&&busy)item.setAttribute('aria-current','step')
    if(current&&!busy&&!error.hidden)item.setAttribute('data-failed','true')
    item.append(label,elapsed);return item
  }))
}
input.oninput=()=>{submit.disabled=busy||!validWebRtcPairKey(input.value.trim())}
root.querySelector<HTMLButtonElement>('.webrtc-secret-toggle')!.onclick=()=>{input.type=input.type==='password'?'text':'password';const toggle=root.querySelector<HTMLButtonElement>('.webrtc-secret-toggle')!;toggle.setAttribute('aria-pressed',String(input.type==='text'));toggle.setAttribute('aria-label',input.type==='text'?rtcText.hideKey:rtcText.showKey)}
root.querySelector<HTMLButtonElement>('.cancel')!.onclick=()=>{
  const wasBusy=busy
  connectSeq++
  abort?.abort()
  if(window.__workstepDirect&&!window.__workstepDirect.adopted){
    window.__workstepDirect.handle.close()
    window.__workstepDirect=undefined
  }
  for(const el of document.querySelectorAll('[data-workstep-workspace-asset]'))el.remove()
  busy=false;stages.hidden=true;error.hidden=true;diagnostics=undefined;renderDiagnostics()
  submit.removeAttribute('aria-busy');submit.textContent=rtcText.connect;submit.disabled=!validWebRtcPairKey(input.value.trim())
  if(!wasBusy)window.WorkStepP2p?.postMessage('settings')
}

async function loadWorkspace(handle:Awaited<ReturnType<typeof connectP2pDirect>>,isCurrent:()=>boolean){
  const attempt=++workspaceAttempt
  const retrySegment=attempt>1?`/__r${attempt}`:''
  const response=await handle.transport.fetch('/')
  if(!isCurrent())return
  if(!response.ok)throw new Error(formatTemplate(rtcText.bootstrap.workspaceLoadFailed,{status:response.status}))
  const documentSource=new DOMParser().parseFromString(await response.text(),'text/html')
  if(!isCurrent())return
  const resource=(source:string)=>{
    const url=new URL(source,location.origin)
    if(url.origin!==location.origin)throw new Error('Invalid workspace resource')
    if(window.WorkStepDirectResources)return new URL(url.pathname+url.search,window.WorkStepDirectResources.baseURL).href
    return prefix+'/__host'+retrySegment+url.pathname+url.search
  }
  const entry=documentSource.querySelector<HTMLScriptElement>('script[type=module][src]')
  if(!entry)throw new Error(rtcText.bootstrap.workspaceUnavailable)
  const added:HTMLElement[]=[]
  const cleanupAdded=()=>{for(const el of added)el.remove()}
  try{
    for(const link of documentSource.querySelectorAll<HTMLLinkElement>('link[rel=stylesheet],link[rel=icon]')){
      const element=document.createElement('link');element.rel=link.rel;element.href=resource(link.getAttribute('href')!);element.dataset.workstepWorkspaceAsset='true';document.head.append(element);added.push(element)
    }
    // The application owns the existing root; retain the peer and page URL.
    window.__workstepDirect={handle,adopted:false}
    const script=document.createElement('script');script.type='module';script.src=resource(entry.getAttribute('src')!);script.dataset.workstepWorkspaceAsset='true';added.push(script)
    await new Promise<void>((resolve,reject)=>{script.onload=()=>resolve();script.onerror=()=>reject(new Error(rtcText.bootstrap.workspaceAssetFailed));document.body.append(script)})
    if(!isCurrent()){cleanupAdded();return}
    window.removeEventListener('popstate',onPopState)
    const observer=new MutationObserver(()=>{
      if(document.querySelector('[data-webrtc-connected="true"]')){
        document.getElementById('rtc-bootstrap-style')?.remove();observer.disconnect()
        window.visualViewport?.removeEventListener('resize',viewport);window.removeEventListener('resize',viewport)
      }
    })
    observer.observe(root,{childList:true,subtree:true})
  }catch(err){
    cleanupAdded()
    throw err
  }
}

async function connect(forceRestart=false){
  if(disposed||(busy&&!forceRestart)||!validWebRtcPairKey(input.value.trim()))return
  const selectedMode:DirectConnectionMode=isDirectConnectionMode(modeSelect.value)?modeSelect.value:'auto'
  saveDirectMode(deviceId,selectedMode)
  const seq=++connectSeq
  const currentAbort=new AbortController()
  abort=currentAbort
  busy=true;submit.disabled=true;submit.setAttribute('aria-busy','true');setBusyButton(submit,rtcText.connecting)
  originalError='';resolvedPath='';error.hidden=true;stages.hidden=false;timings=[];diagnostics=undefined;diagnosticPanel.open=false;renderDiagnostics()
  const timer=setInterval(()=>{if(seq===connectSeq&&!disposed)renderStages()},100)
  try{
    const handle=await connectP2pDirect({mode:selectedMode,deviceId,pairKey:input.value.trim(),signal:currentAbort.signal,
      onDiagnostics:snapshot=>{if(seq!==connectSeq||disposed)return;diagnostics=snapshot;renderDiagnostics()},
      onDeviceConfig:config=>{const title=root.querySelector('#pair-title');if(title)title.textContent=config.device_name||'WorkStep'},
      onStage:stage=>{if(seq!==connectSeq||disposed)return;const now=performance.now();if(timings.length)timings.at(-1)!.durationMs=now-stageStarted;stageStarted=now;if(!timings.some(item=>item.stage===stage))timings.push({stage,durationMs:0});renderStages()}})
    if(seq!==connectSeq||disposed){handle.close();return}
    saveSessionPairKey(deviceId,input.value.trim())
    resolvedPath=describeDirectPath({transportMode:handle.transportMode,addressFamily:handle.addressFamily,testedPath:handle.candidateInfo.testedPath},rtcText)
    const now=performance.now();if(timings.length)timings.at(-1)!.durationMs=now-stageStarted;stageStarted=now
    timings.push({stage:'workspace',durationMs:0});renderStages()
    setBusyButton(submit,rtcText.bootstrap.loadingWorkspace)
    await prepareWorker()
    if(seq!==connectSeq||disposed){handle.close();return}
    await loadWorkspace(handle,()=>seq===connectSeq&&!disposed)
    if(seq!==connectSeq||disposed){handle.close();window.__workstepDirect=undefined;return}
  }catch(cause){
    if(seq!==connectSeq||disposed)return
    window.__workstepDirect?.handle.close();window.__workstepDirect=undefined
    if(!currentAbort.signal.aborted){const original=cause instanceof Error?cause.message:String(cause);originalError=original;diagnostics=cause instanceof WebRtcConnectionError?cause.diagnostics:diagnostics;const mapped=original==='udp_multi_native_required'?rtcText.udpDirectNativeRequired:original==='udp_direct_desktop_update_required'?rtcText.udpDirectDesktopUpdateRequired:original;error.textContent=diagnostics?connectionFailureMessage(diagnostics,mapped,rtcText.diagnostics):mapped;error.hidden=false;diagnosticPanel.open=Boolean(diagnostics);renderDiagnostics()}
  }finally{
    clearInterval(timer)
    if(seq!==connectSeq||disposed)return
    if(timings.length)timings.at(-1)!.durationMs+=performance.now()-stageStarted
    busy=false;renderStages();submit.removeAttribute('aria-busy');submit.textContent=rtcText.connect;submit.disabled=!validWebRtcPairKey(input.value.trim())
  }
}
root.querySelector<HTMLFormElement>('form')!.onsubmit=event=>{event.preventDefault();void connect()}
input.value=loadSessionPairKey(deviceId);submit.disabled=!validWebRtcPairKey(input.value.trim())
if(input.value)void connect()
else void fetchWebRtcDeviceConfig(deviceId).then(config=>{const title=root.querySelector('#pair-title');if(!disposed&&title)title.textContent=config.device_name||'WorkStep'}).catch(()=>undefined)

return ()=>{
  disposed=true
  connectSeq++
  abort?.abort()
  window.visualViewport?.removeEventListener('resize',viewport)
  window.removeEventListener('resize',viewport)
}
}

function navigateTo(search:string){
  history.pushState(null,'',location.pathname+search)
  renderRoute()
}

function renderRoute(){
  if(window.__workstepDirect)return
  for(const el of document.querySelectorAll('[data-workstep-workspace-asset]'))el.remove()
  activeCleanup?.()
  activeCleanup=undefined
  window.scrollTo?.(0,0)
  if(new URLSearchParams(location.search).get('direct_test')==='1'){
    document.title=rtcText.connectionTest.title
    activeCleanup=mountDirectTestPage(root,deviceId,rtcText,undefined,undefined,()=>navigateTo(''))
  }else{
    activeCleanup=mountPairPage(()=>navigateTo('?direct_test=1'))
  }
}

function onPopState(){
  if(window.__workstepDirect)return
  renderRoute()
}
window.addEventListener('popstate',onPopState)
renderRoute()
