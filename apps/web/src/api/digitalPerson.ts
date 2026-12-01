import { ApiError, request } from './transport'
export interface DigitalPersonProfile {
  enabled: boolean; name: string; role: string; personality: string; duties: string
  relationship_style?: 'balanced' | 'warm' | 'reserved' | 'tsundere'
  relationship_preferences?: string
  tone?: string
  persona_markdown?: string | null
  role_binding?: {kind:'role'|'team';id:string} | null
  avatar: 'robot' | 'spark'; greeting: string
  standing_agreements?: string
  memory_batch_size?: number
  proactive_contact_interval_minutes?: number
  proactive_interval_minutes?: number
  delegation_interval_seconds?: number
  proactive_shared_context?: boolean
  proactive_enabled?: boolean; reflection_enabled?: boolean; proactive_instruction?: string; quiet_enabled?: boolean; quiet_start?: number; quiet_end?: number
  onboarding_completed?: boolean; show_panel?: boolean; floating?: boolean; auto_speak?: boolean
  identity_setup?: {status:'pending'|'completed'; paused?:boolean; answers:Partial<Record<'name'|'role'|'personality'|'duties',string>>} | null
  voice_name?: string; voice_rate?: number; expression?: 'neutral' | 'happy' | 'concern'
}
export const digitalPersonApi = {
  mainSession: () => request<import('./conversations').ChatSessionDetail>('/digital-person/main-session', { method: 'POST' }),
  get: () => request<DigitalPersonProfile>('/digital-person'),
  save: (profile: DigitalPersonProfile) => request<DigitalPersonProfile>('/digital-person', { method: 'PUT', body: JSON.stringify(profile) }),
}

export interface VoiceWakeDraft {
  keyword: string; sensitivity: 'low' | 'balanced' | 'high'; sound_enabled?: boolean; greeting?: string
}
export interface VoiceWakeStatus extends VoiceWakeDraft { available: boolean; listening: boolean }
type WakeAudioChunk = { audio: string; format: 'pcm' | 'wav'; sampleRate: number }
export const VOICE_WAKE_CHANGED = 'workstep:voice-wake-settings-changed'
export const voiceWakeApi = {
  get: () => request<VoiceWakeStatus>('/digital-person/voice-wake'),
  save: (draft: VoiceWakeDraft) => request<VoiceWakeStatus>('/digital-person/voice-wake', { method: 'PUT', body: JSON.stringify(draft) }),
  audio: (signal: AbortSignal) => request<{
    status: 'none' | 'system' | 'pending' | 'ready' | 'failed'; text: string;
    mode?: import('./speechOutput').OutputSettings['mode']; rate?: number; volume?: number;
    normalized?: boolean;
    chunks?: WakeAudioChunk[]
    alternatives?: { text: string; chunks: WakeAudioChunk[] }[]
  }>('/digital-person/voice-wake/audio', { signal }),
}

export interface DigitalPeer { id: string; conversation_type: 'single' | 'group'; conversation_id: string; bot_id: string; bot_name: string; title: string; platform: string; notify?: boolean; use_main_session?: boolean }
export interface DigitalActivity {
  main_session_id?: string
  session_count?: number; reply_count?: number; task_count?: number; completed_task_count?: number
  skills?: Array<{id: string; name: string}>
  feedback: Record<string,number>; suggestions: Array<{id:string;label:string;prompt:string;count:number}>
  experience: number; level: number; next_level_experience: number; checking: boolean
  runs: Array<{ id: string; status: string; summary?: string; error?: string; created_at: string; sources: unknown; deliveries: unknown }>
  delegations: Array<{ id: string; project_id: string; session_id: string; title?: string | null; instruction: string; status: string; archived?: boolean; created_at?:string; message_id?:string|null; kind?:string|null; task_id?:string|null; workflow_id?:string|null; task_detail_url?:string|null; status_reason?:string|null; pending_confirmations?:Array<{step_key:string;reason:string}> }>
  answers: Array<{ id: string; content: string; feedback: number }>
}
export interface DigitalRunOutcome {delivery_failure_reasons?:string[];sent:number;failed:number;affinity_increased:number;affinity_decreased:number}
export interface DigitalRunNotification {state:string;reason:string;model_reason?:string}
export type DigitalMemoryChanges = Record<'added'|'updated',Partial<Record<MemoryKind,number>>>
export interface DigitalRunProcessing {messages:number;sessions:number;memories:number;changes?:DigitalMemoryChanges}
type DigitalRunSummary = Pick<DigitalActivity['runs'][number], 'id' | 'status' | 'summary' | 'created_at'> & {has_details?:boolean;failure_reason?:string|null;outcome?:DigitalRunOutcome|null;processing?:DigitalRunProcessing;notification?:DigitalRunNotification;delegation_notifications?:DigitalRunNotification[]}
export interface DigitalActivityRecords {
  checking: boolean
  reflection_count?:number
  reflection_count_lower_bound?:boolean
  run_total: number
  delegation_total: number
  delegation_pending?: boolean
  delegations: Array<DigitalActivity['delegations'][number] & {notification_state?: string; notification_run_id?: string | null; result_viewed?: boolean | null}>
  runs: Array<DigitalRunSummary & {prefetched_detail?:DigitalRunDetail}>
}
export type DigitalRunDetail = DigitalRunSummary & {error?:string;draft_summary?:string|null;failure_reason?:string|null;notification_message?:string|null}
export interface DigitalRunKnowledge {
  status: 'available' | 'legacy' | 'empty'
  items: Array<{id:string;summary:string;kind?:MemoryKind;operation?:'added'|'updated'}>
  unavailable: number
}

function normalizeLegacyRunSummary<Run extends {status:string;summary?:string;processing?:DigitalRunProcessing;notification_message?:string|null}>(run:Run, detail=false):Run {
  const {summary, status, processing} = run
  if (!summary) return run
  const legacy = summary.match(/^整理 (\d+) 条消息（(\d+) 个会话）(?:[，,](?:[ \t]*新增 (\d+) 条记忆)?)?(?:[；;][ \t]*好感度[^\r\n]*)?[ \t]*(?:\r?\n|$)/)
  if (processing && !legacy) return run
  const notification = ['notify', 'notifying', 'notified', 'delivery_failed', 'deferred'].includes(status)
  const text = legacy ? summary.slice(legacy[0].length) : summary
  return {
    ...run,
    summary:notification ? '' : text,
    ...(legacy && !processing ? {processing:{messages:Number(legacy[1]),sessions:Number(legacy[2]),memories:Number(legacy[3]??0)}} : {}),
    ...(detail && notification && text && !run.notification_message ? {notification_message:text} : {}),
  }
}

const internalRunLines = new Set([
  '已完成内部记忆整理','无需要通知的新变化','没有待处理事件','内部说明','无需普通通知',
  '本轮仅内部整理，普通通知不投递；委派通知单独处理','主动交流已关闭，已完成内部思考',
  'Archived source processed internally; no notification sent.','来源会话正在执行，已完成记忆整理',
  '相同结果已经处理，未重复通知','近期已进行人脸欢迎，暂不主动打扰',
])
const visibleRunText = (text?:string|null) => (text ?? '').split('\n')
  .filter(line=>!internalRunLines.has(line.trim().replace(/。$/, ''))).join('\n').trim()

function normalizeRunDetail(run:DigitalRunDetail):DigitalRunDetail {
  const detail=normalizeLegacyRunSummary(run,true)
  return {...detail,summary:detail.status==='silent'?visibleRunText(detail.summary):detail.summary,
    draft_summary:visibleRunText(detail.draft_summary)}
}

function legacyRunHasDetails(run:DigitalRunDetail):boolean {
  const failedDelivery=(run.status==='delivery_failed'||!!run.outcome?.failed) && !['notify','notifying','deferred'].includes(run.status)
  return Boolean(run.processing?.memories || run.summary?.trim() || run.draft_summary?.trim() ||
    run.notification_message?.trim() || (failedDelivery && run.outcome?.delivery_failure_reasons?.some(reason=>reason.trim())) ||
    (['failed','error','interrupted','delivery_failed'].includes(run.status) && run.error?.trim()))
}

const runDetailRequests = new Map<string,Promise<DigitalRunDetail>>()

const json = (body: unknown, method = 'POST') => ({ method, body: JSON.stringify(body) })
export const digitalRuntimeApi = {
  records: (runOffset = 0, delegationOffset = 0, limit = 5) => request<DigitalActivityRecords>(`/digital-person/activity/records?run_offset=${runOffset}&delegation_offset=${delegationOffset}&limit=${limit}`).then(async records=>({...records,runs:await Promise.all(records.runs.map(async raw=>{
    const run=normalizeLegacyRunSummary(raw)
    if(typeof run.has_details==='boolean')return run
    const detail=await digitalRuntimeApi.runDetail(run.id)
    const has_details=detail.has_details ?? legacyRunHasDetails(detail)
    return {...run,summary:run.status==='silent'?visibleRunText(run.summary):run.summary,
      has_details,prefetched_detail:{...detail,has_details}}
  }))})),
  runDetail: (id: string):Promise<DigitalRunDetail> => {
    const pending=runDetailRequests.get(id)
    if(pending)return pending
    const requestPromise=request<DigitalRunDetail>(`/digital-person/runs/${encodeURIComponent(id)}`).then(normalizeRunDetail)
      .finally(()=>runDetailRequests.delete(id))
    runDetailRequests.set(id,requestPromise)
    return requestPromise
  },
  runKnowledge: (id: string, signal: AbortSignal) => request<DigitalRunKnowledge>(`/digital-person/runs/${encodeURIComponent(id)}/knowledge`, {signal}),
  retryDelivery: (id: string) => request(`/digital-person/runs/${encodeURIComponent(id)}/retry`,{method:'POST'}),
  stopDelegation: (id: string) => request(`/digital-person/delegations/${encodeURIComponent(id)}/stop`,{method:'POST'}),
  activity: () => request<DigitalActivity>('/digital-person/activity'),
  check: () => request('/digital-person/check', {method:'POST'}),
  stop: () => request('/digital-person/check/stop', {method:'POST'}),
  feedback: (message_id: string, value: number) => request<DigitalActivity>('/digital-person/feedback', json({message_id,value}, 'PUT')),
  delegate: (project_id: string, instruction: string, request_id: string) => request('/digital-person/delegate', json({project_id,instruction,request_id})),
  channels: () => request<{available: DigitalPeer[];bindings: DigitalPeer[]}>('/digital-person/channels'),
  bind: (peer: DigitalPeer, notify: boolean, useMainSession = false) => request('/digital-person/channels',json({bot_id:peer.bot_id,conversation_type:peer.conversation_type,conversation_id:peer.conversation_id,notify,use_main_session:useMainSession}, 'PUT')),
  unbind: (id: string) => request(`/digital-person/channels/${encodeURIComponent(id)}`,{method:'DELETE'}),
  test: (id: string) => request(`/digital-person/channels/${encodeURIComponent(id)}/test`,{method:'POST'}),
}

export interface DigitalAffectEvent {
  id:number; project_id:string; session_id:string; source_ids:string[]; kind:string
  delta:number; before_value:number; after_value:number; emotion:string; reason:string; at:string
}
export interface DigitalAffectState {
  person_id:string; name:string; affinity:number; emotion:string; valence:number; arousal:number
  updated_at:string|null; history:DigitalAffectEvent[]
}
export const digitalAffectApi = {
  read: (options:{project_id?:string;session_id?:string;person_id?:string}={}) => request<{state:DigitalAffectState|null}>(`/digital-person/affect?${new URLSearchParams(options)}`),
  people: () => request<{items:Array<Pick<DigitalAffectState,'person_id'|'name'|'affinity'|'emotion'|'updated_at'>>}>('/digital-person/affect/people'),
}

export type MemoryKind = 'event' | 'preference' | 'experience' | 'fact'
export interface MemorySource {
  id:string; project_id:string; project_name:string; source_time:string
  source_kind:'chat'|'task'; role:string
}
export interface MemoryViewItem {
  id:string; summary:string; kind:MemoryKind; outcome:string; state:string
  interpretation:boolean; time:string; time_is_source:boolean
  entities:Array<{kind:'person'|'event'|'object'|'place'|'time';name:string;aliases:string[]}>
  relations:Array<{from:string;to:string;relation:string}>
  sources:MemorySource[]
}
export interface MemoryLibraryStats {
  knowledge_count:number; indexed_count:number; processed_count:number; pending_count:number
  today_count:number; latest_knowledge_at:string|null; by_kind:Record<MemoryKind,number>
}
export interface MemoryBrowseResult {
  items:MemoryViewItem[]; bounded:boolean; stats?:MemoryLibraryStats
  has_next?:boolean; projects?:Array<{id:string;name:string}>
}
interface MemoryBrowseFilters { kind?:MemoryKind|''; projectId?:string; page?:number; signal?:AbortSignal }
export interface MemorySourcePage {
  id:string; content:string; source_hash:string; offset:number; next_offset:number|null
  has_more:boolean; total_chars:number; created_at:string; project_id:string
  companion?:Pick<MemorySource,'id'|'project_id'|'source_time'|'source_kind'|'role'>
}
export interface AtlasStar {
  id:string; time:string; importance:number; kind?:MemoryKind; legacy?:true
}
export interface AtlasLink {
  from:string; to:string
}
export const atlasStarLimit=500
export const atlasRecallLimit=48
export type AtlasDetail = Pick<MemoryViewItem,'summary'|'sources'> & {links?:AtlasLink[]}
type AtlasMarkerResponse = {
  id:string; time?:string; event_time?:string|null; importance:number; kind?:MemoryKind; sources?:MemorySource[]
}
export const digitalMemoryApi = {
  atlas: async (signal:AbortSignal, ids:string[]=[]) => {
    const query=new URLSearchParams({limit:String(ids.length?atlasRecallLimit:atlasStarLimit)})
    for(const id of ids)query.append('ids',id.slice('knowledge:'.length))
    const load=()=>request<{items:AtlasMarkerResponse[];links?:AtlasLink[]}>(`/digital-person/memory/atlas?${query}`,{signal})
    const {items,links}=await load().catch(error=>{
      if(ids.length||signal.aborted||!(error instanceof ApiError)||error.status!==422)throw error
      query.set('limit',String(atlasRecallLimit))
      return load()
    })
    if(!Array.isArray(items))throw new Error('Invalid atlas markers')
    const requested=new Set(ids)
    const markers:AtlasStar[]=[]
    for(const item of items){
      if(!item||typeof item.id!=='string'||!/^knowledge:[1-9]\d*$/.test(item.id)
        ||(requested.size&&!requested.has(item.id)))continue
      const legacy=typeof item.time!=='string'
      const time=[item.time,item.event_time,item.sources?.[0]?.source_time].find(value=>typeof value==='string')??''
      markers.push({id:item.id,time,importance:Number.isFinite(item.importance)?item.importance:0,kind:item.kind,...(legacy?{legacy:true}:{})})
    }
    const visible=new Set(markers.map(marker=>marker.id))
    const edges=Array.isArray(links)?links.filter(link=>link&&link.from!==link.to&&visible.has(link.from)&&visible.has(link.to)):[]
    return {items:markers,links:edges}
  },
  atlasDetail: async (star:AtlasStar,signal:AbortSignal):Promise<AtlasDetail> => {
    const id=star.id.slice('knowledge:'.length)
    let detail:AtlasDetail|undefined
    if(star.legacy){
      // Older daemons expose cursor pagination only. Ask for the single row below id + 1.
      const cursor=BigInt(id)+1n
      const {items}=await request<{items:(AtlasDetail&{id:string})[]}>(`/digital-person/memory/atlas?cursor=${cursor}&limit=1`,{signal})
      detail=items?.find(item=>item.id===star.id)
    }else{
      detail=await request<AtlasDetail>(`/digital-person/memory/atlas/${encodeURIComponent(id)}`,{signal})
    }
    if(typeof detail?.summary!=='string'||!Array.isArray(detail.sources))throw new Error('Invalid atlas preview')
    const links=Array.isArray(detail.links)?detail.links.filter(link=>link&&link.from!==link.to&&
      /^knowledge:[1-9]\d*$/.test(link.from)&&/^knowledge:[1-9]\d*$/.test(link.to)):undefined
    return {summary:detail.summary,links,sources:detail.sources.map(source=>({...source,project_name:source.project_name??source.project_id}))}
  },
  browse: async (query='', {kind='',projectId='',page=1,signal}:MemoryBrowseFilters={}) => {
    const params=new URLSearchParams()
    if (query) params.set('query',query)
    if (kind) params.set('kind',kind)
    // The Gateway treats an explicit, empty project_id as an invalid scope.
    if (projectId) params.set('project_id',projectId)
    if (page>1) params.set('page',String(page))
    const search=params.toString()
    const result=await request<MemoryBrowseResult>(`/digital-person/memory/view${search?`?${search}`:''}`,{signal})
    if ((kind||projectId||page>1) && typeof result.has_next!=='boolean') {
      throw new Error('Memory filters require an updated daemon')
    }
    return result
  },
  read: (id:string,offset=0,signal?:AbortSignal) => request<MemorySourcePage>(`/digital-person/memory/source/${encodeURIComponent(id)}?offset=${offset}`,{signal}),
}
