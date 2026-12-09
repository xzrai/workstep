import { collectWorkspaceHeadLinks, waitForStylesheets } from './workspaceStyles'
import { serveDirectResource } from '../directResourceBridge'
import { copyText } from '../../utils/clipboard'
import { mountDirectTestPage } from './directTestPage'
import { formatTemplate, selectBootstrapMessages, type BootstrapLocale } from './i18n'
import { WebRtcConnectionError, type ConnectionSnapshot, type WebRtcConnectionStage } from '../connectionDiagnostics'
import { connectionDiagnosticReport, diagnosticItems, connectionFailureMessage, type DiagnosticLabels } from '../diagnosticPresentation'
interface BootstrapRtcMessages {
  bootstrap: {
    retry: string
    stageFailed: string
    answerTimeout: string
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
import { describeDirectPath, hasNativeUdpDirect, loadDirectMode, saveDirectMode, type DirectConnectionMode } from '../directMode'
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
root.innerHTML=`<div class="modal-overlay webrtc-pair-overlay"><section class="modal webrtc-pair-card" role="dialog" aria-modal="true" aria-labelledby="pair-title"><header class="pair-device-header">
  <span class="pair-device-symbol" aria-hidden="true"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><rect x="2.5" y="4" width="19" height="13" rx="2.5"/><path d="M12 17v3m-4 0h8"/></svg></span>
  <div><span class="pair-brand">WorkStep</span><h1 id="pair-title">${rtcText.connect}</h1></div>
</header><form class="webrtc-pair-form"><label for="webrtc-remote-pair-key">${rtcText.pairKey}</label><div class="webrtc-secret-group"><input class="ws-input" id="webrtc-remote-pair-key" type="password" minlength="24" maxlength="128" autocomplete="off" required><button class="btn webrtc-secret-toggle" type="button" aria-label="${rtcText.showKey}" aria-pressed="false"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg></button></div><div class="pair-mode-field"><span id="pair-mode-label">${rtcText.directMode}</span>
<details class="pair-mode-picker"><summary aria-labelledby="pair-mode-label pair-mode-value"><span id="pair-mode-value"></span></summary>
<div class="pair-mode-options" role="radiogroup" aria-labelledby="pair-mode-label"></div></details></div><details class="webrtc-diagnostics" hidden>
  <summary class="pair-stage-summary"><span class="pair-stage-name"></span><span class="pair-stage-time"></span></summary>
  <section class="pair-diagnostic-panel">
    <header><strong>${rtcText.diagnostics.title}</strong><button class="btn copy-diagnostics" type="button"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V4a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1v11a1 1 0 0 0 1 1h4"/></svg><span>${rtcText.copyDiagnostics}</span></button></header>
    <div class="pair-diagnostic-scroll" tabindex="0"><ol class="webrtc-stage-list"></ol><dl></dl><p class="webrtc-pair-error" role="alert" hidden></p></div>
    <span class="pair-copy-status" role="status"></span>
  </section>
</details><div class="webrtc-pair-footer"><button class="btn cancel" type="button">${rtcText.bootstrap.cancel}</button><button class="btn btn-primary" type="submit" disabled>${rtcText.connect}</button></div></form></section></div>`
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
const picker=root.querySelector<HTMLDetailsElement>('.pair-mode-picker')!
const modeSummary=picker.querySelector('summary')!
const options=picker.querySelector<HTMLElement>('.pair-mode-options')!
let selectedMode=loadDirectMode(deviceId)
const modes: DirectConnectionMode[]=['auto','webrtc','udp-multi','ipv6','lan']
const modeName=(mode:DirectConnectionMode)=>mode==='udp-multi'
  ? (nativeUdp?rtcText.modes.udpMulti:rtcText.modes.udpMultiAppOnly)
  : rtcText.modes[mode]
const modeValue=modeSummary.querySelector('span')!
modeValue.textContent=modeName(selectedMode)
for(const mode of modes){
  const label=document.createElement('label'),radio=document.createElement('input')
  radio.type='radio';radio.name='direct-mode';radio.value=mode
  radio.checked=mode===selectedMode;radio.disabled=mode==='udp-multi'&&!nativeUdp
  radio.onchange=()=>{
    selectedMode=mode;modeValue.textContent=modeName(mode);saveDirectMode(deviceId,mode)
    if(busy&&validWebRtcPairKey(input.value.trim())){abort?.abort();void connect(true)}
  }
  radio.onclick=()=>{picker.open=false;modeSummary.focus()}
  label.append(document.createTextNode(modeName(mode)),radio);options.append(label)
}
picker.onkeydown=event=>{
  if(event.key==='Escape'&&picker.open){event.preventDefault();picker.open=false;modeSummary.focus()}
}
const closeModePicker=(event:PointerEvent)=>{
  if(picker.open&&event.target instanceof Node&&!picker.contains(event.target))picker.open=false
}
document.addEventListener('pointerdown',closeModePicker)
const submit=root.querySelector<HTMLButtonElement>('button[type=submit]')!
const error=root.querySelector<HTMLElement>('.webrtc-pair-error')!
let originalError=''
const copyStatus=root.querySelector<HTMLElement>('.pair-copy-status')!
const copyButton=root.querySelector<HTMLButtonElement>('.copy-diagnostics')!
copyButton.onclick=async()=>{
  const copied=await copyText(connectionDiagnosticReport({deviceId,mode:selectedMode,error:originalError,snapshot:diagnostics,timings:liveTimings(),pairKey:input.value}))
  copyStatus.textContent=copied?rtcText.diagnosticsCopied:rtcText.diagnosticsCopyFailed
}
const stages=root.querySelector<HTMLOListElement>('.webrtc-stage-list')!
const overlay=root.querySelector<HTMLElement>('.webrtc-pair-overlay')!
const viewport=()=>{overlay.style.setProperty('--app-viewport-height',`${window.visualViewport?.height||innerHeight}px`)}
viewport();window.visualViewport?.addEventListener('resize',viewport);window.addEventListener('resize',viewport)
const labels={...rtcText.steps,workspace:rtcText.bootstrap.workspaceStage}
const diagnosticPanel=root.querySelector<HTMLDetailsElement>('.webrtc-diagnostics')!
const summary=diagnosticPanel.querySelector('summary')!
const stageName=summary.querySelector<HTMLElement>('.pair-stage-name')!
const stageTime=summary.querySelector<HTMLElement>('.pair-stage-time')!
summary.title=rtcText.diagnostics.title
stageTime.title=rtcText.connectionTest.totalDuration
let diagnostics:ConnectionSnapshot|undefined
function renderDiagnostics(){
  if(!diagnostics){diagnosticPanel.querySelector('dl')!.replaceChildren();return}
  diagnosticPanel.querySelector('dl')!.replaceChildren(...diagnosticItems(diagnostics,rtcText.diagnostics).map(item=>{const row=document.createElement('div'),name=document.createElement('dt'),value=document.createElement('dd');name.textContent=item.label;value.textContent=item.value;row.append(name,value);return row}))
}
type Timing={stage:WebRtcStageTiming['stage']|'workspace';durationMs:number}
let abort:AbortController|undefined, timings:Timing[]=[],stageStarted=0,busy=false,connectSeq=0,disposed=false,resolvedPath=''
let connectionStarted=0, connectionDuration=0
function liveTimings():Timing[]{
  return timings.map((item,index)=>busy&&index===timings.length-1?{...item,durationMs:performance.now()-stageStarted}:item)
}
function seconds(ms:number){return `${(ms/1000).toFixed(1)} ${rtcText.connectionTest.seconds}`}
function renderElapsed(){
  if(!busy||!timings.length)return
  const now=performance.now()
  stageTime.textContent=seconds(now-connectionStarted)
  const currentStepTime=stages.lastElementChild?.lastElementChild
  if(currentStepTime)currentStepTime.textContent=seconds(now-stageStarted)
}
function renderStages(){
  const current=timings.at(-1)
  diagnosticPanel.hidden=!current&&error.hidden
  const failed=!error.hidden
  const label=current?.stage==='workspace'&&resolvedPath
    ?formatTemplate(rtcText.bootstrap.stageWithPath,{stage:labels.workspace,path:resolvedPath})
    :current?labels[current.stage]:rtcText.connect
  let status=label
  if(failed){
    const answerTimedOut=current?.stage==='exchange'&&/timed out|timeout/i.test(originalError)
    status=answerTimedOut?rtcText.bootstrap.answerTimeout:formatTemplate(rtcText.bootstrap.stageFailed,{stage:label})
  }
  stageName.textContent=status
  stageTime.textContent=current?seconds(connectionDuration):''
  if(busy)summary.setAttribute('aria-current','step')
  else summary.removeAttribute('aria-current')
  if(failed)summary.dataset.failed='true'
  else delete summary.dataset.failed
  stages.replaceChildren(...timings.map(timing=>{
    const item=document.createElement('li'),name=document.createElement('span'),elapsed=document.createElement('span')
    name.textContent=labels[timing.stage];elapsed.textContent=seconds(timing.durationMs)
    item.append(name,elapsed);return item
  }))
  renderElapsed()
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
  busy=false;timings=[];error.hidden=true;diagnosticPanel.open=false;diagnostics=undefined;renderDiagnostics();renderStages()
  submit.removeAttribute('aria-busy');submit.textContent=rtcText.connect;submit.disabled=!validWebRtcPairKey(input.value.trim())
  if(!wasBusy)window.WorkStepP2p?.postMessage('settings')
}

async function loadWorkspace(handle:Awaited<ReturnType<typeof connectP2pDirect>>,isCurrent:()=>boolean,signal:AbortSignal){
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
  const entrySrc=entry?.getAttribute('src')
  if(!entry||!entrySrc)throw new Error(rtcText.bootstrap.workspaceUnavailable)
  const added:HTMLElement[]=[]
  const cleanupAdded=()=>{for(const el of added)el.remove()}
  try{
    window.__workstepDirect={handle,adopted:false}
    const styles = new Map<HTMLLinkElement, string>()
    for(const spec of collectWorkspaceHeadLinks(documentSource, entrySrc)){
      const element=document.createElement('link');element.rel=spec.rel;element.href=resource(spec.href);element.dataset.workstepWorkspaceAsset='true';added.push(element)
      if (spec.rel === 'stylesheet') {
        styles.set(element, spec.media)
        element.media = 'not all'
      }
    }
    const stylesReady=waitForStylesheets([...styles.keys()],signal,rtcText.bootstrap.workspaceAssetFailed)
    document.head.append(...added)
    await stylesReady
    if(!isCurrent()){cleanupAdded();return}
    const script=document.createElement('script');script.type='module';script.src=resource(entrySrc);script.dataset.workstepWorkspaceAsset='true';added.push(script)
    await new Promise<void>((resolve, reject) => {
      const cleanup = () => {
        observer.disconnect()
        signal.removeEventListener('abort', onAbort)
        script.onerror = null
      }
      const onAbort = () => {
        cleanup()
        reject(new DOMException('Aborted', 'AbortError'))
      }
      const observer = new MutationObserver(() => {
        if (root.contains(overlay)) return
        cleanup()
        // Apply both sides of the handoff before the browser paints the new root.
        for (const [link, media] of styles) link.media = media
        document.getElementById('rtc-bootstrap-style')?.remove()
        resolve()
      })
      observer.observe(root, { childList: true })
      signal.addEventListener('abort', onAbort, { once: true })
      script.onerror = () => {
        cleanup()
        reject(new Error(rtcText.bootstrap.workspaceAssetFailed))
      }
      document.body.append(script)
    })
    if(!isCurrent()){cleanupAdded();return}
    window.removeEventListener('popstate',onPopState)
    document.removeEventListener('pointerdown',closeModePicker)
    window.visualViewport?.removeEventListener('resize',viewport)
    window.removeEventListener('resize',viewport)
  }catch(err){
    cleanupAdded()
    handle.close()
    if(window.__workstepDirect?.handle===handle)window.__workstepDirect=undefined
    throw err
  }
}

async function connect(forceRestart=false){
  if(disposed||(busy&&!forceRestart)||!validWebRtcPairKey(input.value.trim()))return
  saveDirectMode(deviceId,selectedMode)
  const seq=++connectSeq
  const currentAbort=new AbortController()
  abort=currentAbort
  connectionStarted=performance.now();connectionDuration=0
  busy=true;submit.disabled=true;submit.setAttribute('aria-busy','true');setBusyButton(submit,rtcText.connecting)
  originalError='';resolvedPath='';error.hidden=true;copyStatus.textContent='';timings=[];diagnostics=undefined;diagnosticPanel.open=false;renderDiagnostics();renderStages()
  const timer=setInterval(()=>{if(seq===connectSeq&&!disposed)renderElapsed()},100)
  try{
    const handle=await connectP2pDirect({mode:selectedMode,deviceId,pairKey:input.value.trim(),signal:currentAbort.signal,
      onDiagnostics:snapshot=>{if(seq!==connectSeq||disposed)return;diagnostics=snapshot;renderDiagnostics()},
      onDeviceConfig:config=>{const title=root.querySelector('#pair-title');if(title)title.textContent=config.device_name||rtcText.connect},
      onStage:stage=>{
        if(seq!==connectSeq||disposed||timings.at(-1)?.stage===stage)return
        const now=performance.now()
        if(timings.length)timings.at(-1)!.durationMs=now-stageStarted
        stageStarted=now
        timings.push({stage,durationMs:0})
        renderStages()
      }})
    if(seq!==connectSeq||disposed){handle.close();return}
    saveSessionPairKey(deviceId,input.value.trim())
    resolvedPath=describeDirectPath({transportMode:handle.transportMode,addressFamily:handle.addressFamily,testedPath:handle.candidateInfo.testedPath},rtcText)
    const now=performance.now();if(timings.length)timings.at(-1)!.durationMs=now-stageStarted;stageStarted=now
    timings.push({stage:'workspace',durationMs:0});renderStages()
    setBusyButton(submit,rtcText.bootstrap.loadingWorkspace)
    await prepareWorker()
    if(seq!==connectSeq||disposed){handle.close();return}
    await loadWorkspace(handle,()=>seq===connectSeq&&!disposed,currentAbort.signal)
    if(seq!==connectSeq||disposed){handle.close();if(window.__workstepDirect?.handle===handle)window.__workstepDirect=undefined;return}
  }catch(cause){
    if(seq!==connectSeq||disposed)return
    window.__workstepDirect?.handle.close();window.__workstepDirect=undefined
    if(!currentAbort.signal.aborted){const original=cause instanceof Error?cause.message:String(cause);originalError=original;diagnostics=cause instanceof WebRtcConnectionError?cause.diagnostics:diagnostics;const mapped=original==='udp_multi_native_required'?rtcText.udpDirectNativeRequired:original==='udp_direct_desktop_update_required'?rtcText.udpDirectDesktopUpdateRequired:original;error.textContent=diagnostics?connectionFailureMessage(diagnostics,mapped,rtcText.diagnostics):mapped;error.hidden=false;renderDiagnostics()}
  }finally{
    clearInterval(timer)
    if(seq===connectSeq&&!disposed&&root.contains(overlay)){
      const now=performance.now()
      connectionDuration=now-connectionStarted
      if(timings.length)timings.at(-1)!.durationMs=now-stageStarted
      busy=false;renderStages();submit.removeAttribute('aria-busy');submit.textContent=error.hidden?rtcText.connect:rtcText.bootstrap.retry;submit.disabled=!validWebRtcPairKey(input.value.trim())
    }
  }
}
root.querySelector<HTMLFormElement>('form')!.onsubmit=event=>{event.preventDefault();void connect()}
input.value=loadSessionPairKey(deviceId);submit.disabled=!validWebRtcPairKey(input.value.trim())
if(input.value)void connect()
else void fetchWebRtcDeviceConfig(deviceId).then(config=>{const title=root.querySelector('#pair-title');if(!disposed&&title)title.textContent=config.device_name||rtcText.connect}).catch(()=>undefined)

return ()=>{
  document.removeEventListener('pointerdown',closeModePicker)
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
