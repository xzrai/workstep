import { useCallback, useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react'
import type { DigitalPersonProfile } from '../../api/digitalPerson'
import { OUTPUT_CHANGED, type OutputSettings } from '../../api/speechOutput'
import { useI18n, localizeErrorDisplay } from '../../i18n'
import type { AssistantChatEvent, AssistantChatMessage } from '../../stores/assistantStore'
import { newCommentarySentences } from './digitalPersonCommentary'
import { completedSpeechBatches, primeSpeechOutput, SpeechOutputPlayer, speechText, streamingSpeechLimit, takeSpeechSentences } from '../../utils/speechOutput'
import { loadSpeechOutputSettings, invalidateSpeechOutputSettings } from '../../utils/speechOutputSettings'
import {DIGITAL_OUTPUT_FRAME,STOP_DIGITAL_SPEECH,type DigitalOutputFrame} from './digitalPersonVoiceEvents'
import {captionContent} from './DigitalPersonCaptions'
import Button from '../Button'
import './DigitalPersonSpeech.css'

export interface DigitalPersonSpeechControls { toggle: (id: string) => void }

function speechTracking(id = '', suppressed = false) {
  return {
    id, consumed: 0, text: '', started: false, suppressed, answerStarted: false,
    commentary: new Map<string | AssistantChatEvent, number>(),
  }
}

/** Owns playback only; reads the existing chat messages without another session/store. */
export default function DigitalPersonSpeech({ ref, profile, projectId, sessionId, messages, active, muted = false, blockNew = false, manualEnabled = true }: {
  profile: DigitalPersonProfile; projectId: string; sessionId: string | null
  messages: AssistantChatMessage[]; active: boolean; hideControls?: boolean; muted?: boolean
  ref?: Ref<DigitalPersonSpeechControls>; manualEnabled?: boolean; blockNew?: boolean
}) {
  const { t } = useI18n()
  const [settings, setSettings] = useState<OutputSettings | null>(null)
  const [playback, setPlayback] = useState({ busy: false }), [error, setError] = useState('')
  const playing = playback.busy
  const [hasRemaining, setHasRemaining] = useState(false)
  const player = useRef<SpeechOutputPlayer | null>(null)
  const manual = useRef<{id:string} | null>(null)
  const recovery = useRef<{remaining: string[]; submitted: number; readingId?: string} | null>(null)
  const tracked = useRef(speechTracking())
  const restoredIds = useRef(new Set<string>())
  const outputFrame=useRef({playing:false,level:0,busy:false,metered:false,text:''})
  const publishOutput=useCallback(()=>window.dispatchEvent(new window.CustomEvent<DigitalOutputFrame>(DIGITAL_OUTPUT_FRAME,{detail:{projectId,sessionId,...outputFrame.current,readingId:manual.current?.id}})),[projectId,sessionId])
  const latest = messages[messages.length - 1]
  const reply = latest?.role === 'assistant' ? latest : null
  const stop = useCallback((preserveRecovery = false) => {
    if (recovery.current) {
      if (preserveRecovery) recovery.current = { ...recovery.current }
      else { recovery.current = null; setHasRemaining(false); setError('') }
    }
    const current=player.current
    player.current=null; manual.current=null; current?.stop()
    if(outputFrame.current.busy||outputFrame.current.playing){
      outputFrame.current={playing:false,level:0,busy:false,metered:false,text:''};setPlayback({ busy: false });publishOutput()
    }
  }, [publishOutput])

  useEffect(() => {
    let alive = true
    const load = (event?: Event) => {
      if (event) invalidateSpeechOutputSettings(event)
      stop(!!event)
      if (!recovery.current) tracked.current.suppressed = true
      void loadSpeechOutputSettings(projectId).then(settings => { if (alive) { setSettings(settings); if (!recovery.current) setError('') } })
        .catch(reason => { if (alive) setError(reason instanceof Error ? reason.message : String(reason)) })
    }
    load()
    window.addEventListener(OUTPUT_CHANGED, load)
    return () => { alive = false; stop(); window.removeEventListener(OUTPUT_CHANGED, load) }
  }, [projectId, stop])
  useEffect(() => {
    stop(); tracked.current = speechTracking()
    restoredIds.current = new Set(messages.map(message => message.id))
    return stop
    // Capture existing messages only on scope entry; live updates must not become history.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stop])
  useEffect(() => {
    window.dispatchEvent(new window.CustomEvent('workstep:digital-person-speaking', { detail: playing }))
    return () => { window.dispatchEvent(new window.CustomEvent('workstep:digital-person-speaking', { detail: false })) }
  }, [playing])

  useEffect(()=>{
    const interrupt=(event:Event)=>{
      const detail=(event as CustomEvent).detail
      if(detail?.projectId!==projectId||detail?.sessionId!==sessionId)return
      tracked.current.suppressed=true;stop()
    }
    window.addEventListener(STOP_DIGITAL_SPEECH,interrupt)
    return()=>window.removeEventListener(STOP_DIGITAL_SPEECH,interrupt)
  },[projectId,sessionId,stop])

  const rememberFailure = (reason: unknown, remaining: string[], readingId?: string, submitted = 0) => {
    recovery.current = { remaining, submitted, readingId }
    setHasRemaining(remaining.length > 0)
    setError(reason instanceof Error ? reason.message : String(reason))
  }

  const makePlayer = (config:OutputSettings, readingId?: string) => {
    outputFrame.current.metered=config.mode!=='system'&&config.volume>0
    const result = new SpeechOutputPlayer({ projectId, completeReply: !!readingId, batchStreaming: !readingId, digitalSessionId: sessionId ?? undefined,
      settings: { ...config, rate: profile.voice_rate ?? config.rate }, systemVoice: profile.voice_name,
      onReference: text=>{if(player.current===result){outputFrame.current.text=text;publishOutput()}},
      onPlayback: value=>{if(player.current===result){outputFrame.current.playing=value;publishOutput()}},
      onLevel: value=>{if(player.current===result){outputFrame.current.level=value;publishOutput()}},
      onInterrupt: () => { if (player.current === result) { tracked.current.suppressed = true; stop() } },
      onState: value=>{if(player.current===result){if(!value)manual.current=null;setPlayback({ busy: value });outputFrame.current.busy=value;publishOutput()}},
      onRecovery: (reason, remaining, submitted) => { if (player.current === result) rememberFailure(reason, remaining, readingId, submitted) } })
    player.current = result
    return result
  }

  const retry = async () => {
    const pending = recovery.current
    if (!pending?.remaining.length || outputFrame.current.busy || !active || muted || blockNew || !manualEnabled) return
    primeSpeechOutput()
    outputFrame.current.busy = true; setPlayback({ busy: true }); publishOutput()
    try {
      const config = await loadSpeechOutputSettings(projectId)
      if (recovery.current !== pending || !outputFrame.current.busy) return
      recovery.current = null; setHasRemaining(false); setError('')
      if (pending.readingId) manual.current = { id: pending.readingId }
      makePlayer(config, pending.readingId).enqueue(pending.remaining, { final: !!pending.readingId || reply?.status === 'succeeded', submitted: pending.submitted })
    } catch (reason) {
      if (recovery.current !== pending || !outputFrame.current.busy) return
      stop(true); rememberFailure(reason, pending.remaining, pending.readingId, pending.submitted)
    }
  }

  useImperativeHandle(ref,()=>({toggle:async(id)=>{
    if(!active||!manualEnabled)return
    if(manual.current?.id===id){stop();return}
    if (recovery.current && (recovery.current.readingId ?? tracked.current.id) === id && recovery.current.remaining.length) { void retry(); return }
    const message=messages.find(row=>row.id===id&&row.role==='assistant'&&row.status!=='running')
    if(!message)return
    const content = speechText(captionContent(message.content)).trim()
    if(!content)return
    primeSpeechOutput()
    stop();tracked.current.suppressed=true;setError('')
    const request={id}
    manual.current=request;outputFrame.current.busy=true;publishOutput()
    let sentences = completedSpeechBatches(content)
    try{
      const config=await loadSpeechOutputSettings(projectId)
      if(manual.current!==request)return
      sentences = completedSpeechBatches(content, config)
      const current=makePlayer(config,id)
      await current.unlock()
      if(manual.current===request)current.enqueue(sentences, { final: true })
    }catch(reason){
      if(manual.current!==request)return
      stop();rememberFailure(reason,sentences,id)
    }
  }}))

  useEffect(() => {
    if (muted) {
      stop()
      if (tracked.current.id !== reply?.id) {
        tracked.current = speechTracking(reply?.id, !!reply && reply.status !== 'running' && (!reply.live_started || restoredIds.current.has(reply.id)))
      }
      // Discard muted text without suppressing future chunks of this live turn.
      const turn = tracked.current
      turn.text = speechText(reply?.content ?? '', reply?.status === 'succeeded').trimStart()
      turn.consumed = turn.text.length
      newCommentarySentences(reply?.events, turn.commentary, true)
      turn.answerStarted ||= !!reply?.content.trim()
      return
    }
    if (manual.current) {
      tracked.current = speechTracking(reply?.id, true); return
    }
    if (!profile.auto_speak) { stop(); return }
    if ((!active || blockNew) && (!tracked.current.started || tracked.current.id !== reply?.id)) {
      tracked.current = speechTracking(reply?.id, true); return
    }
    if (!reply) { stop(); tracked.current.id = ''; return }
    if (reply.proactive) { stop(); tracked.current.suppressed = true; return }
    if (tracked.current.id !== reply.id) {
      stop()
      tracked.current = speechTracking(reply.id, reply.status !== 'running' && (!reply.live_started || restoredIds.current.has(reply.id)))
    }
    if (reply.status === 'stopped' || reply.status === 'error') { stop(); tracked.current.suppressed = true; return }
    if (!settings || tracked.current.suppressed) return
    const turn = tracked.current
    const final = reply.status === 'succeeded'
    // The engine's final snapshot strips outer whitespace from streamed text.
    // Keep the speech cursor stable without cancelling audio already in flight.
    const text = speechText(reply.content, final).trimStart()
    if (text.length < tracked.current.consumed && text === tracked.current.text.trimEnd()) {
      tracked.current.consumed = text.length
    }
    if (!text.startsWith(tracked.current.text.slice(0, tracked.current.consumed))) { stop(); tracked.current.suppressed = true; return }
    tracked.current.text = text
    const limit = streamingSpeechLimit(settings)
    const hasAnswer = !!text.trim()
    if (hasAnswer && !turn.answerStarted) {
      turn.answerStarted = true
      player.current?.dropCommentary()
    }
    const commentarySentences = !turn.answerStarted
      ? newCommentarySentences(reply.events, turn.commentary, final, limit)
      : []
    const { sentences: answerSentences, rest } = hasAnswer
      ? takeSpeechSentences(text.slice(tracked.current.consumed), final, tracked.current.consumed === 0, limit)
      : { sentences: [], rest: '' }
    if (hasAnswer) tracked.current.consumed = text.length - rest.length
    if (final) turn.answerStarted = true
    const enqueueKind = (list: string[], kind: 'commentary' | 'answer') => {
      if (!list.length) return
      tracked.current.started = true
      const pending = recovery.current
      if (pending) {
        if (!pending.readingId) { pending.remaining.push(...list); setHasRemaining(true) }
      } else {
        setError('')
        const current = player.current || makePlayer(settings)
        current.enqueue(list, { final, kind })
      }
    }
    if (commentarySentences.length) enqueueKind(commentarySentences, 'commentary')
    if (answerSentences.length) enqueueKind(answerSentences, 'answer')
    else if (final && !commentarySentences.length) player.current?.enqueue([], { final })
    // Queue ownership is scoped to the existing chat/session, not every token render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reply?.id, reply?.content, reply?.status, reply?.proactive, reply?.events, reply?.live_started, profile.auto_speak, settings, active, muted, blockNew, playback])

  return error ? <div className="digital-person-speech-failure">
    <span role="alert" className="digital-person-speech-error">{localizeErrorDisplay(error)}</span>
    {hasRemaining && active && !muted && !blockNew && manualEnabled &&
      <Button type="button" variant="ghost" disabled={playing} onClick={() => void retry()}>{t('common.retry')}</Button>}
  </div> : null
}
