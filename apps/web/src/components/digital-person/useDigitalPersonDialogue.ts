import {useCallback,useEffect,useMemo,useRef,useState} from 'react'
import {primeSpeechOutput,setSpeechOutputDucked} from '../../utils/speechOutput'
import {useVoiceInput,type VoiceCaptureProgress} from '../../hooks/useVoiceInput'
import {stopDigitalSpeech} from './digitalPersonVoiceEvents'
import {completePhoneTurn,withoutPlaybackEcho,PHONE_SEND_SILENCE_MS,phoneFiller,playbackStopCommand} from '../../audio/phoneTurn'
import {PlaybackDucker} from '../../audio/playbackDucker'
const PHONE_IDLE_TIMEOUT_MS=60_000
interface Options{
 projectId:string;sessionId:string;active:boolean;running:boolean;speaking:boolean;playbackText?:string;showLevel?:boolean
 onRecognized:(text:string)=>void;onSendDraft?:(text:string)=>Promise<boolean>;onStop:()=>Promise<boolean>
}
/** Owns the conversation microphone, including rearming after playback. */
export function useDigitalPersonDialogue(options:Options){
 const [connected,setConnected]=useState(false),[muted,setMuted]=useState(false),[error,setError]=useState('')
 const [continuous,setContinuous]=useState(false),continuousRef=useRef(false)
 const [callMicMuted,setCallMicMuted]=useState(false)
 const [playbackOverride,setPlaybackOverride]=useState(false)
 const playbackPaused=options.speaking&&!playbackOverride&&!continuous
 const [draft,setDraft]=useState<string|null>(null),draftRef=useRef<string|null>(null)
 const [sending,setSending]=useState(false),sendingRef=useRef(false),retryDevice=useRef(true)
 const updateDraft=(value:string|null)=>{draftRef.current=value;setDraft(value)}
 const epoch=useRef(0)
 const latest=useRef({...options,playbackPaused});latest.current={...options,playbackPaused}
 const connectedRef=useRef(false),mutedRef=useRef(false)
 connectedRef.current=connected;mutedRef.current=muted
 const resumeAfter=useRef(0),wasSpeaking=useRef(false)
 const stopAfterFinish=useRef(false)
 const pendingTurn=useRef(''),interrupted=useRef(false)
 const [pendingText,setPendingText]=useState('')
 const keepTurn=(text:string)=>{pendingTurn.current=text;setPendingText(text)}
 const idleTimer=useRef<ReturnType<typeof setTimeout>|undefined>(undefined)
 const idleEnabled=useRef(false)
 const idleExpired=useRef(()=>{})
 const resetIdle=()=>{
  if(!idleEnabled.current)return
  clearTimeout(idleTimer.current)
  idleTimer.current=setTimeout(()=>idleExpired.current(),PHONE_IDLE_TIMEOUT_MS)
 }
 const deliverTurn=(progress:VoiceCaptureProgress)=>{
  if(!continuousRef.current||!connectedRef.current||mutedRef.current||!latest.current.active||document.hidden)return
  // During playback (and its echo tail), VAD alone cannot identify the user.
  if(progress.speechActive&&!latest.current.speaking&&performance.now()>=playbackReference.current.until)resetIdle()
  const text=pendingTurn.current
  if(progress.recognizing||progress.silenceMs<PHONE_SEND_SILENCE_MS||!text)return
  if(!completePhoneTurn(text)&&!phoneFiller(text))return
  keepTurn('')
  latest.current.onRecognized(text)
 }
 const playbackReference=useRef({text:'',until:0}),previousPlayback=useRef(false)
 const ducker=useMemo(()=>new PlaybackDucker(value=>setSpeechOutputDucked(options.projectId,options.sessionId,value)),[options.projectId,options.sessionId])
 useEffect(()=>()=>ducker.reset(),[ducker])
 useEffect(()=>{
  if(!options.speaking||!connected||muted||!continuous||!options.active)ducker.reset()
 },[options.speaking,connected,muted,continuous,options.active,ducker])
 if(previousPlayback.current&&!options.speaking)playbackReference.current.until=performance.now()+600
 previousPlayback.current=options.speaking
 if(options.speaking&&!playbackOverride)playbackReference.current={text:options.playbackText??' ',until:performance.now()+600}
 const interrupt=(text:string,context?:string)=>{
  if(!continuousRef.current||!connectedRef.current||mutedRef.current||!latest.current.active)return
  const userText=context?withoutPlaybackEcho(text,context):text
  if(/[\p{L}\p{N}]/u.test(userText))resetIdle()
  if(!latest.current.speaking||interrupted.current)return
  if(context&&!userText){if(text.trim())ducker.reject();return}
  if(!/[\p{L}\p{N}]/u.test(text)||/^[嗯啊呃额唔哦噢\p{P}\s]+$/u.test(text))return
  interrupted.current=true
  ducker.reset()
  setPlaybackOverride(true)
  stopDigitalSpeech(latest.current.projectId,latest.current.sessionId)
 }
 useEffect(()=>{if(!options.speaking)interrupted.current=false},[options.speaking])
 const voice=useVoiceInput({ownerKey:`digital-dialogue:${options.projectId}:${options.sessionId}`,projectId:options.projectId,
  disabled:!options.active,compact:false,value:'',cursor:0,deliverSegments:true,voiceprintNotices:false,showLevel:options.showLevel,reuseCaptureContext:true,trackSpeechLevel:true,
  recognitionContext:()=>continuousRef.current&&(latest.current.speaking||performance.now()<playbackReference.current.until)?playbackReference.current.text||undefined:undefined,
  onSpeechActivity:active=>{
   const current=latest.current
   if(continuousRef.current&&connectedRef.current&&!mutedRef.current&&current.active&&current.speaking&&current.playbackText?.trim()&&!interrupted.current)ducker.activity(active)
   else ducker.reset()
  },
  onCaptureProgress:deliverTurn,
  onPreview:interrupt,onInsert:(text,_cursor,context)=>{
   if(!connectedRef.current||mutedRef.current||!latest.current.active||latest.current.playbackPaused)return
   if(!/[\p{L}\p{N}]/u.test(text))return
   retryDevice.current=true
   const segment=context?withoutPlaybackEcho(text,context):text.trim()
   if(!segment){if(context)ducker.reject();return}
   if(continuousRef.current){
    resetIdle()
    interrupt(text,context)
    if(playbackStopCommand(segment))return
    // An isolated filler is discarded without erasing an unfinished thought.
    if(phoneFiller(segment)){
     if(!pendingTurn.current)keepTurn(segment)
     return
    }
    const previous=phoneFiller(pendingTurn.current)?'':pendingTurn.current
    keepTurn(previous?`${previous} ${segment}`:segment)
   }
   else updateDraft(draftRef.current?`${draftRef.current} ${segment}`:segment)
  }})
 const capture=useRef(voice);capture.current=voice
 const end=useCallback(()=>{
  ducker.reset()
  stopAfterFinish.current=false
  keepTurn('')
  stopDigitalSpeech(options.projectId,options.sessionId)
  epoch.current++;connectedRef.current=false;setConnected(false);setMuted(false);capture.current.cancel()
  sendingRef.current=false;setSending(false)
  continuousRef.current=false;setContinuous(false)
 },[options.projectId,options.sessionId,ducker])
 useEffect(()=>{
  if(voice.phase==='error'){
   ducker.reset()
   stopAfterFinish.current=false
   if(voice.error==='speech.deviceLost'&&retryDevice.current&&connectedRef.current&&!mutedRef.current
      &&latest.current.active&&!latest.current.playbackPaused&&!document.hidden){
    retryDevice.current=false
    capture.current.cancel()
   }else{mutedRef.current=true;setMuted(true);setError(voice.error)}
  }
 },[voice.phase,voice.error,ducker])
 useEffect(()=>{
  if(voice.phase==='idle'&&stopAfterFinish.current){
   stopAfterFinish.current=false
   connectedRef.current=false
   setConnected(false)
   return
  }
  if(playbackPaused){
   wasSpeaking.current=true
   if(capture.current.active)capture.current.cancel()
   return
  }
  if(wasSpeaking.current){
   wasSpeaking.current=false
   resumeAfter.current=options.speaking?0:performance.now()+600
  }
  if(!connected||muted||!options.active||document.hidden||voice.phase!=='idle')return
  const start=()=>{
   const current=latest.current
   if(connectedRef.current&&!mutedRef.current&&current.active&&!current.playbackPaused&&!document.hidden){
    void capture.current.start(continuousRef.current)
   }
  }
  const delay=Math.max(0,resumeAfter.current-performance.now())
  if(!delay){start();return}
  const timer=setTimeout(start,delay)
  return()=>clearTimeout(timer)
 },[connected,muted,voice.phase,options.active,options.speaking,playbackPaused])
 useEffect(()=>{if(!options.speaking||!connected||!options.active)setPlaybackOverride(false)},[options.speaking,connected,options.active])
 useEffect(()=>{
  stopAfterFinish.current=false
  setPlaybackOverride(false)
  keepTurn('')
  updateDraft(null);sendingRef.current=false;setSending(false)
  const leave=()=>{
   ducker.reset()
   stopAfterFinish.current=false
   keepTurn('')
   connectedRef.current=false;setConnected(false);setMuted(false);capture.current.cancel()
   continuousRef.current=false;setContinuous(false)
   stopDigitalSpeech(options.projectId,options.sessionId)
  }
  const hide=()=>{if(document.hidden)leave()}
  document.addEventListener('visibilitychange',hide)
  window.addEventListener('pagehide',leave)
  return()=>{
   epoch.current++;connectedRef.current=false;capture.current.cancel();stopDigitalSpeech(options.projectId,options.sessionId)
   document.removeEventListener('visibilitychange',hide)
   window.removeEventListener('pagehide',leave)
  }
 },[options.projectId,options.sessionId,ducker])
 useEffect(()=>{if(!options.active){keepTurn('');connectedRef.current=false;setConnected(false);continuousRef.current=false;setContinuous(false);capture.current.cancel()}},[options.active])
 const begin=(keepListening:boolean,overridePlayback=false)=>{
  ducker.reset()
  stopAfterFinish.current=false
  if(continuousRef.current!==keepListening&&voice.active)voice.cancel()
  retryDevice.current=true
  continuousRef.current=keepListening;setContinuous(keepListening)
  setCallMicMuted(false)
  setPlaybackOverride(overridePlayback)
  primeSpeechOutput()
  connectedRef.current=true;mutedRef.current=false;setConnected(true);setMuted(false);setError('')
  if(!voice.active&&(keepListening||overridePlayback||(!options.speaking&&performance.now()>=resumeAfter.current)))void voice.start(keepListening)
 }
 const mute=()=>{ducker.reset();stopAfterFinish.current=false;mutedRef.current=true;setMuted(true);setPlaybackOverride(false);voice.cancel()}
 // Timeout only releases the microphone; playback and the current reply continue.
 idleExpired.current=()=>{setCallMicMuted(true);mute()}
 const idleListening=connected&&continuous&&!muted&&options.active&&voice.phase==='recording'
 useEffect(()=>{
  idleEnabled.current=idleListening
  if(idleListening)resetIdle()
  return()=>{idleEnabled.current=false;clearTimeout(idleTimer.current)}
 },[idleListening])
 const toggle=()=>{
  if(continuousRef.current){
   if(options.speaking){
    wasSpeaking.current=false
    resumeAfter.current=0
    stopDigitalSpeech(options.projectId,options.sessionId)
    playbackReference.current={text:'',until:0}
    voice.cancel()
    begin(true,true)
   }else if(mutedRef.current||playbackPaused)begin(true,options.speaking)
   else{setCallMicMuted(true);mute()}
   return
  }
  if(connected&&!muted&&!playbackPaused){
   if(stopAfterFinish.current)return
   if(voice.phase==='recording'){
    stopAfterFinish.current=true
    void voice.finish()
    return
   }
   voice.recover()
   mutedRef.current=true;setMuted(true)
   connectedRef.current=false;setConnected(false)
   return
  }
  begin(false,options.speaking)
 }
 const clearDraft=()=>{
  if(continuousRef.current||sendingRef.current)return
  updateDraft(null)
  voice.cancel()
 }
 const editDraft=(value:string)=>{
  if(continuousRef.current||sendingRef.current||draftRef.current===null)return
  updateDraft(value)
 }
 const sendDraft=async()=>{
  const submit=latest.current.onSendDraft
  if(!draftRef.current?.trim()||!submit||!latest.current.active||sendingRef.current)return
  const text=draftRef.current
  const version=epoch.current
  sendingRef.current=true;setSending(true);setError('')
  try{
   const accepted=await submit(text.trim())
   if(version===epoch.current){
    // Recognition can append more text while the submitted prefix is in flight.
    if(accepted)updateDraft(draftRef.current?.slice(text.length).trimStart()||null)
    else setError('chatSession.sendFailed')
   }
  }catch{if(version===epoch.current)setError('chatSession.sendFailed')}
  finally{if(version===epoch.current){sendingRef.current=false;setSending(false)}}
 }
 const stopReply=()=>{
  stopDigitalSpeech(options.projectId,options.sessionId)
  if(options.running)void options.onStop().catch(()=>setError('digitalPerson.homeInterruptFailed'))
 }
 return {connected,continuous:continuous&&connected,muted,playbackPaused,callMicMuted:continuous&&connected&&callMicMuted,error,notice:voice.notice,phase:voice.phase,text:[pendingText,voice.hasSpeech?voice.text:''].filter(Boolean).join(' '),level:voice.level,readSpeechLevel:voice.readSpeechLevel,
  draft,sending,sendDraft,clearDraft,editDraft,toggle,
  startContinuous:()=>begin(true),
  startWakeContinuous:()=>begin(true),mute,end,stopReply}
}
