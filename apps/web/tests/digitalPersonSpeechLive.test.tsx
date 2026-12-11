import test from 'node:test'
import assert from 'node:assert/strict'
import {act,StrictMode} from 'react'
import {createRoot} from 'react-dom/client'
import {installDomEnvironment} from './helpers/domEnv'
import {I18nProvider} from '../src/i18n'
import {createAssistantStore,type AssistantChatEvent} from '../src/stores/assistantStore'
import DigitalPersonSpeech from '../src/components/digital-person/DigitalPersonSpeech'
import Captions from '../src/components/digital-person/DigitalPersonCaptions'
import {speechOutputApi} from '../src/api/speechOutput'
import {outputStatus} from './fixtures/speechOutput'
import {DIGITAL_OUTPUT_FRAME,stopDigitalSpeech,type DigitalOutputFrame} from '../src/components/digital-person/digitalPersonVoiceEvents'

const profile={enabled:true,name:'合成助手',role:'',personality:'',duties:'',avatar:'robot' as const,greeting:'',auto_speak:true}
const samples=['合成短正文。','边'.repeat(48)+'。','长正文'.repeat(801)+'。尾巴']

for(const [leading,trailing] of [['\n','\n'],[' ',' '],['','\n'],['\n',''],['','']]) test(`turn completion drains playing and queued speech despite final whitespace normalization (${JSON.stringify([leading,trailing])})`,async()=>{
 const {window}=installDomEnvironment(),root=createRoot(document.body.appendChild(document.createElement('div')))
 const original=speechOutputApi.status,store=createAssistantStore({channel:'session_chat'})
 const sent:{id:string;type:string;text?:string}[]=[],frames:DigitalOutputFrame[]=[]
 const bridge:NonNullable<Window['WorkStepSpeech']>={postMessage:raw=>sent.push(JSON.parse(raw)),onmessage:null}
 Object.defineProperty(window,'WorkStepSpeech',{configurable:true,value:bridge})
 speechOutputApi.status=async()=>structuredClone(outputStatus)
 window.addEventListener(DIGITAL_OUTPUT_FRAME,(event:Event)=>frames.push((event as CustomEvent).detail))
 const projectId=`completion-${JSON.stringify([leading,trailing])}`
 store.getState().newSession('s')
 function View(){const messages=store(s=>s.sessions.s.messages);return <I18nProvider><DigitalPersonSpeech profile={profile} projectId={projectId} sessionId="s" messages={messages} active/></I18nProvider>}
 const emit=(type:string,id:string,extra:Partial<AssistantChatEvent>={})=>act(async()=>store.getState().handleWsEvent({type,channel:'session_chat',session_id:'s',messageId:id,...extra}))
 const speaks=()=>sent.filter(row=>row.type==='speak')
 const finish=()=>act(async()=>bridge.onmessage?.({data:JSON.stringify({id:speaks().at(-1)!.id,status:'done'})}))
 try{
  await act(async()=>root.render(<View/>))
  await emit('TEXT_MESSAGE_START','first',{role:'assistant'})
  await emit('TEXT_MESSAGE_CHUNK','first',{delta:leading+'第一句。'})
  await emit('TEXT_MESSAGE_CHUNK','first',{delta:'第二句。尾巴'+trailing})
  assert.equal(speaks().length,1,'first audio remains in flight with its successor queued')
  // engine_invocation returns joined chunks.strip(); base publishes snapshot then END.
  await emit('TEXT_MESSAGE_CONTENT','first',{content:'第一句。第二句。尾巴'})
  await emit('TEXT_MESSAGE_END','first',{content:'第一句。第二句。尾巴',status:'succeeded'})
  assert.equal(sent.filter(row=>row.type==='stop').length,0,'successful completion never cancels audio')
  assert.equal(frames.at(-1)?.busy,true)
  await finish();assert.equal(speaks().length,2)
  assert.equal(frames.at(-1)?.busy,true,'queued second sentence still owns playback')
  await finish();assert.equal(frames.at(-1)?.busy,false)
  assert.equal(speaks().map(row=>row.text).join(''),'第一句。第二句。尾巴')
  await emit('TEXT_MESSAGE_END','first',{content:'第一句。第二句。尾巴',status:'succeeded'})
  assert.equal(speaks().length,2,'duplicate END does not replay')
  await emit('TEXT_MESSAGE_START','second',{role:'assistant'})
  await emit('TEXT_MESSAGE_CHUNK','second',{delta:'下一轮。'})
  await finish();assert.equal(frames.at(-1)?.busy,false,'audio can finish before the LLM')
  const before=sent.length
  await emit('TEXT_MESSAGE_END','second',{content:'下一轮。',status:'succeeded'})
  assert.equal(sent.length,before,'later END does not restart or stop drained audio')
  assert.equal(speaks().map(row=>row.text).join(''),'第一句。第二句。尾巴下一轮。')
 }finally{await act(async()=>root.unmount());speechOutputApi.status=original;await window.happyDOM.close()}
})

for(const action of ['interrupt','mute','replace','unmount']) test(`completion cannot revive cancelled speech after ${action}`,async()=>{
 const {window}=installDomEnvironment(),root=createRoot(document.body.appendChild(document.createElement('div')))
 const original=speechOutputApi.status,store=createAssistantStore({channel:'session_chat'})
 const sent:{id:string;type:string;text?:string}[]=[],frames:DigitalOutputFrame[]=[]
 const bridge:NonNullable<Window['WorkStepSpeech']>={postMessage:raw=>sent.push(JSON.parse(raw)),onmessage:null}
 Object.defineProperty(window,'WorkStepSpeech',{configurable:true,value:bridge})
 speechOutputApi.status=async()=>structuredClone(outputStatus)
 window.addEventListener(DIGITAL_OUTPUT_FRAME,(event:Event)=>frames.push((event as CustomEvent).detail))
 const projectId=`cancel-completion-${action}`
 store.getState().newSession('s')
 function View({muted=false}:{muted?:boolean}){const messages=store(s=>s.sessions.s.messages);return <I18nProvider><DigitalPersonSpeech profile={profile} projectId={projectId} sessionId="s" messages={messages} active muted={muted}/></I18nProvider>}
 const emit=(type:string,id:string,extra:Partial<AssistantChatEvent>={})=>act(async()=>store.getState().handleWsEvent({type,channel:'session_chat',session_id:'s',messageId:id,...extra}))
 const speaks=()=>sent.filter(row=>row.type==='speak')
 try{
  await act(async()=>root.render(<View/>))
  await emit('TEXT_MESSAGE_START','old',{role:'assistant'})
  await emit('TEXT_MESSAGE_CHUNK','old',{delta:'正在播放。'})
  await emit('TEXT_MESSAGE_CHUNK','old',{delta:'旧队列。'})
  const old=speaks().at(-1)!
  if(action==='interrupt')await act(async()=>stopDigitalSpeech(projectId,'s'))
  if(action==='mute')await act(async()=>root.render(<View muted/>))
  if(action==='unmount')await act(async()=>root.unmount())
  if(action==='replace'){
   await emit('TEXT_MESSAGE_START','new',{role:'assistant'})
   await emit('TEXT_MESSAGE_CHUNK','new',{delta:'新回复。'})
  }
  assert.ok(sent.some(row=>row.type==='stop'&&row.id===old.id))
  await emit('TEXT_MESSAGE_END','old',{content:'正在播放。旧队列。',status:'succeeded'})
  await act(async()=>bridge.onmessage?.({data:JSON.stringify({id:old.id,status:'done'})}))
  assert.deepEqual(speaks().map(row=>row.text),action==='replace'?['正在播放。','新回复。']:['正在播放。'])
  if(action==='replace'){
   assert.equal(frames.at(-1)?.busy,true,'old completion cannot end the new player')
   await emit('TEXT_MESSAGE_END','new',{content:'新回复。',status:'succeeded'})
   await act(async()=>bridge.onmessage?.({data:JSON.stringify({id:speaks().at(-1)!.id,status:'done'})}))
  }
  assert.equal(frames.at(-1)?.busy,false)
 }finally{if(action!=='unmount')await act(async()=>root.unmount());speechOutputApi.status=original;await window.happyDOM.close()}
})

test('muting cancels the real queue and reopening reads new commentary and answer once',async()=>{
 const {window}=installDomEnvironment(),root=createRoot(document.body.appendChild(document.createElement('div')))
 const original=speechOutputApi.status,sent:{id:string;type:string;text?:string}[]=[]
 const bridge:NonNullable<Window['WorkStepSpeech']>={postMessage:raw=>sent.push(JSON.parse(raw)),onmessage:null}
 Object.defineProperty(window,'WorkStepSpeech',{configurable:true,value:bridge})
 speechOutputApi.status=async()=>structuredClone(outputStatus)
 let content='',events:AssistantChatEvent[]=[]
 const render=(muted=false)=>act(async()=>root.render(<I18nProvider><DigitalPersonSpeech profile={profile} projectId="toggle-queue" sessionId="s" messages={[{id:'live',role:'assistant',status:'running',content,events}]} active muted={muted}/></I18nProvider>))
 const speaks=()=>sent.filter(row=>row.type==='speak')
 const commentary=(text:string)=>{events=[...events,{type:'TEXT_MESSAGE_CHUNK',phase:'commentary',source_item_id:String(events.length),delta:text}]}
 try{
  await render()
  commentary('我先看看进展。');await render()
  const cancelled=speaks().at(-1)!
  await render(true)
  assert.ok(sent.some(row=>row.type==='stop'&&row.id===cancelled.id))
  commentary('静音时的说明。');await render(true);await render()
  assert.equal(speaks().length,1)
  commentary('我再核对一下。');await render()
  await act(async()=>bridge.onmessage?.({data:JSON.stringify({id:cancelled.id,status:'done'})}))
  assert.deepEqual(speaks().map(row=>row.text),['我先看看进展。','我再核对一下。'])
  for(let i=0;i<3;i++){
   await render(true);content+='静音。';await render(true);await render()
   content+='恢复。';await render()
   const current=speaks().at(-1)!
   assert.equal(current.text,'恢复。')
   await act(async()=>bridge.onmessage?.({data:JSON.stringify({id:current.id,status:'done'})}))
   await render();assert.equal(speaks().length,i+3)
  }
 }finally{await act(async()=>root.unmount());speechOutputApi.status=original;await window.happyDOM.close()}
})

for(const commentary of [false,true]) test(`real store batched START/CHUNK/END auto-reads ${commentary?'commentary':'answer'} after display`,async()=>{
 const {window}=installDomEnvironment(),host=document.body.appendChild(document.createElement('div')),root=createRoot(host)
 const original=speechOutputApi.status,store=createAssistantStore({channel:'session_chat'})
 store.getState().newSession('s')
 const sent:{id:string;type:string;text?:string}[]=[],frames:DigitalOutputFrame[]=[]
 const bridge:NonNullable<Window['WorkStepSpeech']>={postMessage:raw=>{
  const value=JSON.parse(raw);sent.push(value)
  if(value.type==='speak')assert.ok(host.querySelector('.digital-home-subtitles')?.textContent?.includes(value.text),'full text committed before playback')
 },onmessage:null}
 Object.defineProperty(window,'WorkStepSpeech',{configurable:true,value:bridge})
 window.addEventListener(DIGITAL_OUTPUT_FRAME,(event:Event)=>frames.push((event as CustomEvent).detail))
 speechOutputApi.status=async()=>structuredClone(outputStatus)
 const emit=(event:Partial<AssistantChatEvent>,id:string)=>store.getState().handleWsEvent({channel:'session_chat',session_id:'s',messageId:id,...event} as AssistantChatEvent)
 function View(){const messages=store(s=>s.sessions.s.messages);return <I18nProvider><Captions projectId={`batched-${commentary}`} sessionId="s" greeting="" liveText="" messages={messages}/><DigitalPersonSpeech profile={profile} projectId={`batched-${commentary}`} sessionId="s" messages={messages} active/></I18nProvider>}
 const drain=async()=>{
  for(let count=0;count<100;count++){
   const last=sent.at(-1),before=sent.length
   if(!last||last.type!=='speak')break
   await act(async()=>bridge.onmessage?.({data:JSON.stringify({id:last.id,status:'done'})}))
   if(before===sent.length)break
  }
 }
 try{
  await act(async()=>root.render(<StrictMode><View/></StrictMode>))
  for(const [index,text] of samples.entries()){
   const id=`reply-${index}`,before=sent.length
   await act(async()=>{
    emit({type:'TEXT_MESSAGE_START',role:'assistant'},id)
    emit({type:'REASONING_MESSAGE_CHUNK',delta:'合成内部思考'.repeat(1000)},id)
    emit({type:'TEXT_MESSAGE_CHUNK',role:'assistant',delta:text,...(commentary?{phase:'commentary',source_item_id:id}:{})},id)
    emit({type:'TEXT_MESSAGE_END',status:'succeeded',content:commentary?'':text},id)
   })
   assert.ok(sent.length>before,`length ${text.length} starts TTS even when running render is batched away`)
   await drain()
   const spoken=sent.slice(before)
   assert.ok(spoken.every(row=>row.type==='speak'&&row.text!.length<=160))
   assert.equal(spoken.map(row=>row.text).join(''),text)
   assert.equal(frames.at(-1)?.busy,false,'queue drained to idle')
   const count=sent.length
   await act(async()=>emit({type:'TEXT_MESSAGE_END',status:'succeeded',content:commentary?'':text},id))
   assert.equal(sent.length,count,'duplicate completion never replays')
  }
  const count=sent.length
  await act(async()=>{
   emit({type:'TEXT_MESSAGE_START',role:'assistant'},'empty')
   emit({type:'REASONING_MESSAGE_CHUNK',delta:'只思考'.repeat(1000)},'empty')
   emit({type:'TEXT_MESSAGE_END',content:' ',status:'succeeded'},'empty')
  })
  assert.equal(sent.length,count,'empty and analysis do not play')
  await act(async()=>stopDigitalSpeech(`batched-${commentary}`,'s'))
 }finally{await act(async()=>root.unmount());speechOutputApi.status=original;await window.happyDOM.close()}
})


test('late TTS initialization preserves a live complete reply without replaying hydrated or remounted history',async()=>{
 const {window}=installDomEnvironment(),host=document.body.appendChild(document.createElement('div')),root=createRoot(host)
 const original=speechOutputApi.status,store=createAssistantStore({channel:'session_chat'}),sent:{id:string;type:string;text?:string}[]=[]
 let ready!:(value:typeof outputStatus)=>void
 speechOutputApi.status=()=>new Promise(resolve=>{ready=resolve})
 const bridge:NonNullable<Window['WorkStepSpeech']>={postMessage:raw=>sent.push(JSON.parse(raw)),onmessage:null}
 Object.defineProperty(window,'WorkStepSpeech',{configurable:true,value:bridge})
 const emit=(type:string,id:string,extra:Partial<AssistantChatEvent>={})=>store.getState().handleWsEvent({type,channel:'session_chat',session_id:'s',messageId:id,...extra})
 const complete=(id:string,content:string)=>{
  emit('TEXT_MESSAGE_START',id,{role:'assistant'})
  emit('TEXT_MESSAGE_CONTENT',id,{content})
  emit('TEXT_MESSAGE_END',id,{content,status:'succeeded'})
 }
 complete('before-mount','挂载前已经结束。')
 function View({muted=false,blockNew=false}:{muted?:boolean;blockNew?:boolean}){const messages=store(s=>s.sessions.s.messages);return <I18nProvider><DigitalPersonSpeech profile={profile} projectId="late-config" sessionId="s" messages={messages} active muted={muted} blockNew={blockNew}/></I18nProvider>}
 try{
  await act(async()=>root.render(<View/>))
  await act(async()=>store.getState().hydrateSession('s',[{id:'restored',role:'assistant',content:'恢复的历史。',status:'succeeded'}]))
  assert.equal(sent.length,0)
  await act(async()=>complete('fresh','设置就绪后播报。'))
  assert.equal(sent.length,0,'no TTS before settings initialize')
  await act(async()=>ready(structuredClone(outputStatus)))
  assert.deepEqual(sent.map(row=>row.text),['设置就绪后播报。'])
  await act(async()=>bridge.onmessage?.({data:JSON.stringify({id:sent.at(-1)!.id,status:'done'})}))
  await act(async()=>root.render(<View key="remounted"/>))
  assert.equal(sent.length,1,'cached live provenance is not a license to replay on remount')
  await act(async()=>root.render(<View key="remounted" muted/>))
  await act(async()=>complete('muted','静音时不播报。'))
  await act(async()=>root.render(<View key="remounted"/>))
  assert.equal(sent.length,1)
  await act(async()=>root.render(<View key="remounted" blockNew/>))
  await act(async()=>complete('blocked','面板开启时不播报。'))
  await act(async()=>root.render(<View key="remounted"/>))
  assert.equal(sent.length,1)
  await act(async()=>{
   emit('TEXT_MESSAGE_START','cancelled',{role:'assistant'})
  })
  await act(async()=>stopDigitalSpeech('late-config','s'))
  await act(async()=>{
   emit('TEXT_MESSAGE_CHUNK','cancelled',{delta:'取消后不会重新触发。'})
   emit('TEXT_MESSAGE_END','cancelled',{content:'取消后不会重新触发。',status:'succeeded'})
  })
  assert.equal(sent.length,1)
 }finally{await act(async()=>root.unmount());speechOutputApi.status=original;await window.happyDOM.close()}
})
