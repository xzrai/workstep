import { markChatChunk } from '../utils/runtimeDiagnostics'
import { preserveFirstOutput } from '../utils/firstOutput'
/**
 * assistantStore — generic chat store for any LLM assistant conversation.
 *
 * Every assistant chat (task coordinator, AI flow designer, …) shares the
 * same session lifecycle over the global WebSocket: messages are keyed by a
 * session id, live events (message_started / text_delta / thinking_delta /
 * tool_use / tool_result / usage / interaction_request / interaction_response / message_snapshot /
 * message_completed / error) update the same
 * message list, and assistant-specific "structured choices" (e.g. flow
 * proposals) are configured per assistant. Adding a new assistant only
 * requires calling `createAssistantStore(config)`; no copied store logic.
 */

import { create } from 'zustand'
import { useUserSettingsStore } from './userSettingsStore.ts'
import type { EngineInputItem } from '../api/client.ts'
import type { ChatResponseReviewMessage } from '../api/conversations.ts'
import {
  CUSTOM,
  appendMessageContent,
  availableCommandInputItems,
  customValue,
  isCustom,
  isReasoningEvent,
  isToolEvent,
  messageId,
} from '../utils/agui.ts'

/** A session-scoped WS event — AG-UI 标准事件（无 task_id，按 session_id 分流）。 */
export interface AssistantChatEvent {
  previewOnly?: boolean
  previewCount?: number
  previewHasResult?: boolean
  previewIsError?: boolean
  previewEndedAt?: number
  proactive?: boolean
  type: string
  /** Persisted JSONL sequence number (distinct from AG-UI live sequence). */
  seq?: number
  data?: Record<string, unknown>
  session_id?: string
  message_id?: string
  channel?: string
  engine?: string
  model?: string
  /** 模型编排元数据（链授权与端点切换），随 message_started 下发。 */
  retry?: boolean
  orchestration?: import('../api/modelOrchestration').OrchestrationTrace
  event_sequence?: number
  created_at?: string
  timestamp?: number
  /** AG-UI 标准字段 */
  messageId?: string
  name?: string
  value?: Record<string, unknown>
  role?: string
  delta?: string
  phase?: string
  source_item_id?: string
  content?: string
  prompt?: string
  status?: string
  error?: string
  ended_at?: string
  toolCallId?: string
  toolCallName?: string
  args?: unknown
  output?: unknown
  isError?: boolean
  task_id?: string
  step_key?: string
  sequence?: number
  actor?: { id?: string; name?: string; device_id?: string; device_name?: string }
}

export interface AssistantChatMessage {
  response_review?: ChatResponseReviewMessage
  /** Validated proposal cards owned by this reply, including historical turns. */
  proposals?: AssistantProposalCard[]
  /** Validated structured result owned by this reply. */
  result?: Record<string, unknown>
  proactive?: boolean
  id: string
  role: 'user' | 'assistant'
  content: string
  status: 'running' | 'succeeded' | 'stopped' | 'error'
  engine?: string
  model?: string
  /** 模型编排元数据：链授权与端点切换，驱动消息页脚编排展示。 */
  orchestration?: import('../api/modelOrchestration').OrchestrationTrace
  prompt?: string
  error?: string
  created_at?: string
  started_at?: string
  ended_at?: string
  /** HTTP seeded this reply before its first live START supplied server time. */
  awaiting_start?: boolean
  /** In-memory live START/chunk provenance; history hydration never creates it. */
  live_started?: boolean
  author_id?: string
  target_agent_id?: string | null
  target_user_name?: string | null
  round_id?: string | null
  assignments?: Array<{ name: string; task: string; agent_id?: string }>
  replacement_message_id?: string
  dispatch?: { agent_id: string | null; name: string; message_id?: string | null; task: string }
  references?: Array<{ agent_id: string | null; name: string; message_id: string }>
  author_username?: string
  author_name?: string
  author_type?: 'user' | 'assistant' | 'system' | 'scheduler' | 'coordinator'
  initiated_by_user_id?: string
  initiated_by_username?: string
  author_device_id?: string
  author_device_name?: string
  /** Process events (thinking/usage/…), consumed by ProcessTrace + footer. */
  events?: AssistantChatEvent[]
  event_summary?: {
    first_output_at?: string
    event_count?: number
    last_event_seq?: number
    thought_characters?: number
    commentary_characters?: number
    commentary_preview?: { text: string; complete: boolean }[]
    commentary_full?: boolean
    tool_count?: number
    edited_files?: string[]
  }
  event_detail?: {
    available?: boolean
    loaded?: boolean
    preview_loaded?: boolean
    loading?: boolean
    complete?: boolean
    next_cursor?: number | null
    error?: string
  }
}

export interface AssistantProposalCard {
  id: string
  title: string
  workflowName?: string
  summary: string
  steps: any
  nodeCount: number
  autoApply?: boolean
  /** Steps this proposal touched (patch edits only), for partial apply. */
  stepChanges?: AssistantStepChange[]
  /** Raw incremental patch when the proposal came from a patch edit. */
  patch?: {
    upsertNodes?: Record<string, unknown>[]
    removeNodeIds?: number[]
    connections?: Record<string, unknown>[]
  }
}

/** One step touched by an incremental flow patch. */
export interface AssistantStepChange {
  id: number
  key: string
  title: string
  change: 'added' | 'updated' | 'removed'
}

export interface AssistantSessionState {
  /** Ordered conversation messages (user + assistant). */
  messages: AssistantChatMessage[]
  running: boolean
  /** Latest validated structured choice cards from the assistant. */
  latestProposals: AssistantProposalCard[]
  /** Human-readable reason when the latest choices were rejected. */
  rejectionMessage?: string
  /** Latest assistant-specific structured result (e.g. a generated task draft). */
  latestResult?: Record<string, unknown>
  /** A2UI 载荷（``CUSTOM a2ui.surface``），按 messageId 追加。 */
  a2uiMessages?: Record<string, Record<string, unknown>[]>
  /** Latest full command catalog advertised by this engine session. */
  availableCommands?: EngineInputItem[]
}

export interface AssistantStore {
  sessions: Record<string, AssistantSessionState>
  newSession: (sessionId: string) => void
  addUserMessage: (sessionId: string, content: string) => string
  confirmUserMessage: (sessionId: string, optimisticId: string, messageId: string, createdAt?: string) => void
  acceptAssistantReply: (sessionId: string, messageId: string, metadata: {
    engine?: string; model?: string; status?: string
  }) => void
  removeMessage: (sessionId: string, messageId: string) => void
  hydrateSession: (
    sessionId: string,
    messages: AssistantChatMessage[],
    running?: boolean,
    unchangedMessages?: AssistantChatMessage[],
  ) => void
  handleWsEvent: (event: AssistantChatEvent) => void
  setMessageEventLoading: (
    sessionId: string,
    messageId: string,
    loading: boolean,
    error?: string,
  ) => void
  setMessageEventDetails: (
    sessionId: string,
    messageId: string,
    events: AssistantChatEvent[],
    detail: { complete: boolean; next_cursor: number | null; preview?: boolean },
  ) => void
  markStopped: (sessionId: string) => void
  resetSession: (sessionId: string) => void
}

export interface AssistantStoreConfig {
  /** Only accept WebSocket events emitted by these assistant channels. */
  channel?: string | readonly string[]
  /** WS event type carrying structured choice cards (e.g. 'flow_proposals'). */
  proposalEvent?: string
  /** Extract choice cards from a proposal event's data payload. */
  proposalExtractor?: (
    data: Record<string, unknown>,
  ) => AssistantProposalCard[]
  /** WS event type signalling that structured choices were rejected. */
  rejectionEvent?: string
  /** Extract the human-readable rejection message. */
  rejectionMessageExtractor?: (data: Record<string, unknown>) => string
  /** Max cached sessions (LRU-ish by insertion order). */
  maxSessions?: number
  /** Fallback text when a rejection event has no message. */
  proposalRejectedText?: () => string
  /** Fallback text for an error event with no message. */
  generateFailedText?: () => string
  /** WS event carrying one non-choice structured result. */
  resultEvent?: string
  /** Normalize the structured result before storing it in the session. */
  resultExtractor?: (
    data: Record<string, unknown>,
  ) => Record<string, unknown> | undefined
}

const DEFAULT_MAX_SESSIONS = 30

/**
 * 单条消息在前端 live 保留的过程事件上限。子代理/长工具回合可产生上万条事件，
 * 不设上限会让 pushEvent 的整数组复制退化为 O(n²) 并让时间线全量渲染 → 主线程冻结。
 * 超过上限只保留最近若干条；完整事件流服务端持久化，展开时经 messageEvents 懒加载。
 */
const MAX_LIVE_EVENTS_PER_MESSAGE = 2000

/** 封顶追加：超限只保留最近 N 条（live 增量与正文 chunk 共用同一上限）。 */
function appendCappedEvent(
  events: AssistantChatEvent[] | undefined,
  event: AssistantChatEvent,
): AssistantChatEvent[] {
  const combined = [...(events || []), event]
  return combined.length > MAX_LIVE_EVENTS_PER_MESSAGE
    ? combined.slice(-MAX_LIVE_EVENTS_PER_MESSAGE)
    : combined
}

/** 封顶追加 A2UI 载荷：流式界面更新可产生任意多条，不能让缓存无限增长。 */
function appendCappedA2uiPayload(
  payloads: Record<string, unknown>[] | undefined,
  payload: Record<string, unknown>,
): Record<string, unknown>[] {
  const combined = [...(payloads || []), payload]
  return combined.length > MAX_LIVE_EVENTS_PER_MESSAGE
    ? combined.slice(-MAX_LIVE_EVENTS_PER_MESSAGE)
    : combined
}

/** 历史消息进 store 前同样封顶：条数可达数万，全量常驻会随会话缓存叠加撑爆内存。 */
function capHistoryEvents(message: AssistantChatMessage): AssistantChatMessage {
  const summary = preserveFirstOutput(message.event_summary, message.events ?? [])
  const events = message.events && message.events.length > MAX_LIVE_EVENTS_PER_MESSAGE
    ? message.events.slice(-MAX_LIVE_EVENTS_PER_MESSAGE) : message.events
  return summary !== message.event_summary || events !== message.events
    ? { ...message, event_summary: summary, events } : message
}

/** History owns persisted order; omitted cached rows keep their next shared anchor. */
function mergeHistoryOrder(
  history: AssistantChatMessage[],
  cached: AssistantChatMessage[],
): AssistantChatMessage[] {
  const historyIds = new Set(history.map((message) => message.id))
  const before = new Map<string, AssistantChatMessage[]>()
  const tail: AssistantChatMessage[] = []
  let nextId: string | undefined
  for (let index = cached.length - 1; index >= 0; index--) {
    const message = cached[index]
    if (historyIds.has(message.id)) {
      nextId = message.id
    } else if (nextId) {
      const group = before.get(nextId) ?? []
      group.push(message)
      before.set(nextId, group)
    } else {
      tail.push(message)
    }
  }
  return [
    ...history.flatMap((message) => [...(before.get(message.id) ?? []).reverse(), message]),
    ...tail.reverse(),
  ]
}

function eventIdentity(event: AssistantChatEvent): string {
  const sequence = event.seq ?? event.event_sequence ?? event.sequence
  if (sequence !== undefined) return `sequence:${sequence}:${event.type}`
  return JSON.stringify([
    event.type,
    event.messageId ?? event.message_id,
    event.timestamp ?? event.created_at,
    event.toolCallId,
    event.name,
  ])
}

function mergeMessageEvents(
  persisted: AssistantChatEvent[],
  live: AssistantChatEvent[],
): AssistantChatEvent[] {
  const merged = new Map<string, AssistantChatEvent>()
  for (const event of [...persisted, ...live]) merged.set(eventIdentity(event), event)
  return [...merged.values()].sort((left, right) => {
    const a = left.seq ?? left.event_sequence ?? left.sequence
    const b = right.seq ?? right.event_sequence ?? right.sequence
    if (a === undefined || b === undefined) return 0
    return a - b
  })
}

function emptySession(): AssistantSessionState {
  return {
    messages: [],
    running: false,
    latestProposals: [],
    rejectionMessage: '',
    a2uiMessages: {},
  }
}

function upsertSession(
  sessions: Record<string, AssistantSessionState>,
  sessionId: string,
  session: AssistantSessionState,
  maxSessions: number,
): Record<string, AssistantSessionState> {
  const next = { ...sessions, [sessionId]: session }
  const keys = Object.keys(next)
  if (keys.length > maxSessions) {
    // Drop the oldest inserted sessions to bound memory usage.
    const drop = keys.length - maxSessions
    for (const key of keys.slice(0, drop)) delete next[key]
  }
  return next
}

/** Create a zustand assistant chat store from declarative per-assistant config. */
export function createAssistantStore(
  config: AssistantStoreConfig = {},
) {
  const maxSessions = config.maxSessions ?? DEFAULT_MAX_SESSIONS
  const fallbackRejected = config.proposalRejectedText ?? (() => '提案未通过校验')
  const fallbackFailed = config.generateFailedText ?? (() => '生成失败')

  return create<AssistantStore>((set) => ({
    sessions: {},

    newSession: (sessionId) =>
      set((s) => {
        if (s.sessions[sessionId]) return s
        return {
          sessions: upsertSession(s.sessions, sessionId, emptySession(), maxSessions),
        }
      }),

    addUserMessage: (sessionId, content) => {
      const optimisticId = `user-${Date.now()}-${Math.random().toString(36).slice(2)}`
      const identity = useUserSettingsStore.getState()
      set((s) => {
        const session = s.sessions[sessionId] || emptySession()
        const message: AssistantChatMessage = {
          id: optimisticId,
          role: 'user',
          content,
          status: 'succeeded',
          created_at: new Date().toISOString(),
          ...(identity.userName.trim() ? {
            author_name: identity.userName,
            author_username: identity.gatewayUsername || identity.userName,
            author_device_id: identity.deviceId,
            author_device_name: identity.deviceName,
            author_type: 'user',
          } : {}),
        }
        return {
          sessions: upsertSession(s.sessions, sessionId, {
            ...session,
            messages: [...session.messages, message],
          }, maxSessions),
        }
      })
      return optimisticId
    },

    confirmUserMessage: (sessionId, optimisticId, messageId, createdAt) =>
      set((s) => {
        const session = s.sessions[sessionId]
        if (!session || !messageId || !session.messages.some((m) => m.id === optimisticId)) return s
        const confirmed = session.messages.find((m) => m.id === messageId)
        return {
          sessions: {
            ...s.sessions,
            [sessionId]: {
              ...session,
              messages: session.messages.flatMap((message) => {
                if (message.id === optimisticId) return [{
                  ...message, ...confirmed, id: messageId,
                  ...(createdAt ? { created_at: createdAt } : {}),
                }]
                return message.id === messageId ? [] : [message]
              }),
            },
          },
        }
      }),

    acceptAssistantReply: (sessionId, messageId, metadata) =>
      set((s) => {
        const session = s.sessions[sessionId] || emptySession()
        // HTTP can arrive after a complete live reply. Never revive or replace it.
        if (!messageId || session.messages.some((message) => message.id === messageId)) return s
        const active = !metadata.status || ['queued', 'running'].includes(metadata.status)
        const status = active ? 'running' : metadata.status === 'stopped' ? 'stopped'
          : ['error', 'failed'].includes(metadata.status!) ? 'error' : 'succeeded'
        return { sessions: upsertSession(s.sessions, sessionId, {
          ...session,
          running: session.running || active,
          messages: [...session.messages, {
            id: messageId, role: 'assistant', content: '', status,
            engine: metadata.engine, model: metadata.model,
            created_at: session.messages.at(-1)?.created_at || new Date().toISOString(),
            awaiting_start: active, events: [],
          }],
        }, maxSessions) }
      }),

    removeMessage: (sessionId, messageId) =>
      set((s) => {
        const session = s.sessions[sessionId]
        if (!session) return s
        return {
          sessions: {
            ...s.sessions,
            [sessionId]: {
              ...session,
              messages: session.messages.filter((m) => m.id !== messageId),
            },
          },
        }
      }),

    hydrateSession: (sessionId, messages, running = false, unchangedMessages) =>
      set((s) => {
        const session = s.sessions[sessionId] || emptySession()
        // Recovery can precede both HTTP and WebSocket acknowledgement. Match
        // only pending bubbles to new persisted user rows, once per send and
        // inside known history anchors; older pages can contain identical text.
        const cachedIds = new Set(session.messages.map((m) => m.id))
        const historyIndexes = new Map(messages.map((m, index) => [m.id, index]))
        const acknowledgements = new Map<string, AssistantChatMessage>()
        for (const [historyIndex, message] of messages.entries()) {
          if (message.role !== 'user' || cachedIds.has(message.id)) continue
          const pending = session.messages.find((m, index) => {
            if (m.role !== 'user' || !m.id.startsWith('user-') || acknowledgements.has(m.id)
              || m.content !== message.content) return false
            const isConfirmed = (row: AssistantChatMessage) => !row.id.startsWith('user-')
            const previous = session.messages.slice(0, index).reverse().find(isConfirmed)
            if (previous) {
              const anchor = historyIndexes.get(previous.id)
              return anchor !== undefined && historyIndex > anchor
            }
            const next = session.messages.slice(index + 1).find(isConfirmed)
            const anchor = next ? historyIndexes.get(next.id) : undefined
            return anchor !== undefined && historyIndex < anchor
              && !messages.slice(historyIndex + 1, anchor).some((row) => row.role === 'user')
          })
          if (pending) acknowledgements.set(pending.id, { ...pending, ...message })
        }
        const cachedMessages = session.messages.map((m) => acknowledgements.get(m.id) ?? m)
        // Merge: keep any live messages (running turn) and backfill history.
        const unchanged = new Map(unchangedMessages?.map((m) => {
          const confirmed = acknowledgements.get(m.id) ?? m
          return [confirmed.id, confirmed]
        }))
        const recovered = new Map(messages.map((m) => [m.id, capHistoryEvents(m)]))
        const live = new Map(cachedMessages.map((m) => [m.id, m]))
        const liveChanged = cachedMessages.some((m) => unchanged.get(m.id) !== m)
        const merged = mergeHistoryOrder(messages.map((m) => (
          live.has(m.id) && (!unchangedMessages || unchanged.get(m.id) !== live.get(m.id))
            ? live.get(m.id)! : recovered.get(m.id)!
        )), cachedMessages)
        // A cached message can predate prompt persistence; backfill only the
        // missing prompt without replacing newer streamed content or inputs.
        const mergedWithPrompts = merged.map((message) => {
          const stored = recovered.get(message.id)
          if (!stored) return message
          const backfill: Partial<AssistantChatMessage> = {}
          const cached = live.get(message.id)
          // Recovery returns event summaries. Keep details the user already
          // loaded instead of clearing the still-expanded process timeline.
          if (cached?.event_detail?.loaded && stored.event_detail?.available
            && !stored.event_detail.loaded && message !== cached) {
            backfill.events = mergeMessageEvents(stored.events ?? [], cached.events ?? [])
            backfill.event_detail = cached.event_detail
          }
          for (const key of ['author_id', 'author_username', 'author_name',
            'initiated_by_user_id', 'initiated_by_username', 'author_device_id', 'author_device_name'] as const) {
            if (!message[key] && stored[key]) backfill[key] = stored[key]
          }
          if (!message.author_type && stored.author_type) backfill.author_type = stored.author_type
          if (!message.prompt && stored.prompt) backfill.prompt = stored.prompt
          return Object.keys(backfill).length ? { ...message, ...backfill } : message
        })
        // 历史事件兼容两种形状：内部词汇（``type: 'a2ui'``，data 为载荷）与
        // 对外 AG-UI CUSTOM（``type: 'CUSTOM'``、``name: 'a2ui.surface'``）。
        const historyPayloads = (events: AssistantChatEvent[] | undefined, internalType: string, aguiName: string) =>
          (events ?? []).flatMap((event) => {
            if (event.type === internalType && event.data && typeof event.data === 'object') {
              return [event.data as Record<string, unknown>]
            }
            if (event.type === 'CUSTOM' && event.name === aguiName && event.value && typeof event.value === 'object') {
              return [event.value as Record<string, unknown>]
            }
            return []
          })
        // 内部事件类型 = AG-UI 名去掉 ``workstep.`` 前缀（如 flow_proposals）。
        const internalTypeOf = (aguiName?: string) =>
          aguiName ? (aguiName.startsWith('workstep.') ? aguiName.slice('workstep.'.length) : aguiName) : undefined
        // 从历史事件重建 A2UI 界面（fence 仅作旧数据回退）。
        const a2uiMessages = { ...(session.a2uiMessages ?? {}) }
        // 最近一轮结构化提案卡片与拒绝原因随历史恢复，重开对话框后仍可应用。
        let latestProposals = session.latestProposals
        let rejectionMessage = session.rejectionMessage
        const messageProposals = new Map<string, AssistantProposalCard[]>()
        for (const message of messages) {
          const a2uiPayloads = historyPayloads(message.events, 'a2ui', CUSTOM.a2ui)
          if (a2uiPayloads.length > 0) {
            a2uiMessages[message.id] = a2uiPayloads.slice(-MAX_LIVE_EVENTS_PER_MESSAGE)
          }
          const proposalEvent = config.proposalEvent
          if (proposalEvent && config.proposalExtractor) {
            const proposalPayloads = historyPayloads(
              message.events,
              internalTypeOf(proposalEvent) ?? '',
              proposalEvent,
            )
            const proposals = proposalPayloads.flatMap((data) => config.proposalExtractor!(data))
            if (proposals.length > 0) {
              latestProposals = proposals
              messageProposals.set(message.id, proposals)
              rejectionMessage = ''
            }
          }
          const rejectionEvent = config.rejectionEvent
          if (rejectionEvent && config.rejectionMessageExtractor) {
            const rejected = historyPayloads(
              message.events,
              internalTypeOf(rejectionEvent) ?? '',
              rejectionEvent,
            )
            if (rejected.length > 0) {
              latestProposals = []
              rejectionMessage = config.rejectionMessageExtractor(rejected[rejected.length - 1])
            }
          }
        }
        return {
          sessions: upsertSession(s.sessions, sessionId, {
            ...session,
            messages: mergedWithPrompts.map(message => {
              const proposals = messageProposals.get(message.id)
              return proposals ? { ...message, proposals } : message
            }),
            running: (unchangedMessages && liveChanged ? session.running : running || (!unchangedMessages && session.running)) || merged.some((message) => (
              message.role === 'assistant' && message.status === 'running'
            )),
            a2uiMessages,
            latestProposals,
            rejectionMessage,
          }, maxSessions),
        }
      }),

    handleWsEvent: (event) => {
      const sessionId = event.session_id
      if (!sessionId || (config.channel && (typeof config.channel === 'string'
        ? event.channel !== config.channel
        : !config.channel.includes(event.channel || '')))) return
      const mid = messageId(event)
      set((s) => {
        const session = s.sessions[sessionId] || emptySession()
        const messages = [...session.messages]
        let running = session.running
        let latestProposals = session.latestProposals
        let rejectionMessage = session.rejectionMessage
        let latestResult = session.latestResult
        let a2uiMessages = session.a2uiMessages
        let availableCommands = session.availableCommands

        const findIndex = (id?: string) =>
          id ? messages.findIndex((m) => m.id === id) : -1

        const pushEvent = (id?: string) => {
          if (!id) return
          let index = findIndex(id)
          if (index === -1) {
            // Reconnects can miss START; process/goal events still own an assistant reply.
            const processEvent = isReasoningEvent(event) || isToolEvent(event)
            const goalEvent = isCustom(event, CUSTOM.goalUpdate)
            if (!processEvent && !goalEvent) return
            const active = processEvent || (goalEvent && customValue(event).status === 'active')
            messages.push({
              id, role: 'assistant', content: '', status: active ? 'running' : 'succeeded',
              engine: event.engine, model: event.model, created_at: event.created_at, events: [],
            })
            index = messages.length - 1
            if (active) running = true
          }
          if (index !== -1) {
            // Live 事件封顶：子代理等异常回合可产生上万条事件，逐条整数组复制是
            // O(n²)（即便切走仍在后台跑，占满主线程），且 buildMessageTimeline /
            // ProcessTrace 会全量渲染。只保留最近 N 条；完整日志服务端已持久化，
            // 可经 messageEvents 按需懒加载。文本正文走 content，不在此裁剪。
            messages[index] = {
              ...messages[index],
              events: appendCappedEvent(messages[index].events, event),
            }
          }
        }

        if (event.channel === 'session_chat' && isCustom(event, 'workstep.chat_response_review') && mid) {
          const value = customValue(event) as Partial<AssistantChatMessage>
          const review = value.response_review
          if (!review || !['review', 'revision'].includes(review.kind) || typeof value.content !== 'string'
            || !value.status || !['running', 'succeeded', 'stopped', 'error'].includes(value.status)) return s
          const row: AssistantChatMessage = {
            id: mid, role: 'assistant', content: value.content, status: value.status,
            engine: value.engine, model: value.model, created_at: value.created_at, ended_at: value.ended_at,
            ...(typeof value.prompt === 'string' ? { prompt: value.prompt } : {}),
            response_review: review,
            event_summary: value.event_summary,
            event_detail: value.event_detail,
          }
          const index = findIndex(mid)
          if (index < 0) messages.push(row)
          else {
            const previous = messages[index]
            const restarted = row.status === 'running' && previous.status === 'error'
            messages[index] = { ...previous, ...row, events: restarted ? [] : previous.events }
          }
          const candidate = findIndex(review.reply_id)
          if (candidate >= 0 && messages[candidate].status === 'running') {
            messages[candidate] = { ...messages[candidate], status: 'succeeded', ended_at: row.created_at }
          }
          running = row.status !== 'stopped' || messages.some(message => message.role === 'assistant' && message.status === 'running')
        } else if (isCustom(event, CUSTOM.availableCommandsUpdate)) {
          availableCommands = availableCommandInputItems(customValue(event))
          pushEvent(mid)
        } else if (event.type === 'TEXT_MESSAGE_START' && mid) {
          const index = findIndex(mid)
          const prompt = String(
            event.prompt
            ?? (event.data as Record<string, unknown> | undefined)?.prompt
            ?? '',
          )
          const isUserEvent = event.role === 'user'
          const liveStarted = isUserEvent ? {} : { live_started: true }
          const userStatus: AssistantChatMessage['status'] = 'succeeded'
          if (index === -1) {
            // 自己的乐观气泡使用 `user-` 前缀的临时 id；后端确认后把该气泡
            // 换成持久化 messageId，避免 A/B 双方看到重复的用户消息。
            const optimisticIndex = isUserEvent
              ? messages.findIndex((m) => (
                  m.role === 'user'
                  && String(m.id).startsWith('user-')
                  && (m.content || '').trim() === String(event.content ?? '').trim()
                ))
              : -1
            if (optimisticIndex !== -1) {
              messages[optimisticIndex] = {
                ...messages[optimisticIndex],
                id: mid,
                role: 'user',
                content: String(event.content ?? messages[optimisticIndex].content),
                status: userStatus,
                engine: event.engine,
                model: event.model,
                prompt,
                created_at: event.created_at || messages[optimisticIndex].created_at,
                author_id: event.actor?.id,
                author_name: event.actor?.name,
                author_device_id: event.actor?.device_id,
                author_device_name: event.actor?.device_name,
              }
            } else {
              messages.push({
                id: mid,
                role: isUserEvent ? 'user' : 'assistant',
                content: isUserEvent ? String(event.content ?? '') : '',
                status: isUserEvent ? userStatus : 'running',
                ...liveStarted,
                proactive: event.proactive === true,
                engine: event.engine,
                model: event.model,
                ...(event.orchestration ? { orchestration: event.orchestration } : {}),
                prompt,
                created_at: event.created_at,
                author_id: event.actor?.id,
                author_name: event.actor?.name,
                author_device_id: event.actor?.device_id,
                author_device_name: event.actor?.device_name,
                events: [],
              })
            }
          } else {
            messages[index] = {
              ...messages[index],
              ...(event.retry ? { events: [] } : {}),
              role: isUserEvent ? 'user' : messages[index].role,
              content: event.retry ? '' : isUserEvent && event.content != null
                ? String(event.content)
                : messages[index].content,
              status: isUserEvent ? userStatus : 'running',
              ...liveStarted,
              proactive: event.proactive === true,
              prompt: prompt || messages[index].prompt,
              created_at: isUserEvent || messages[index].awaiting_start
                ? event.created_at || messages[index].created_at : messages[index].created_at,
              awaiting_start: false,
              engine: event.engine ?? messages[index].engine,
              model: event.model ?? messages[index].model,
              ...(event.orchestration ? { orchestration: event.orchestration } : {}),
              ...(isUserEvent ? {
                author_id: event.actor?.id ?? messages[index].author_id,
                author_name: event.actor?.name ?? messages[index].author_name,
                author_device_id: event.actor?.device_id ?? messages[index].author_device_id,
                author_device_name: event.actor?.device_name ?? messages[index].author_device_name,
              } : {}),
            }
          }
          if (!isUserEvent) running = true
        } else if (event.type === 'TEXT_MESSAGE_CHUNK' && mid) {
          const index = findIndex(mid)
          if (index === -1) {
            messages.push({
              id: mid,
              role: event.role === 'user' ? 'user' : 'assistant',
              content: appendMessageContent('', event),
              live_started: event.role !== 'user' || undefined,
              status: 'running',
              engine: event.engine,
              model: event.model,
              created_at: event.created_at,
              author_id: event.actor?.id,
              author_name: event.actor?.name,
              author_device_id: event.actor?.device_id,
              author_device_name: event.actor?.device_name,
              events: [event],
            })
          } else {
            const current = messages[index]
            messages[index] = {
              ...current,
              role: event.role === 'user' ? 'user' : current.role,
              content: appendMessageContent(current.content, event),
              live_started: event.role !== 'user' || current.live_started,
              // chunk 事件同样封顶：长回复每个 token 一条，不封顶则单条消息
              // 事件数组无界增长（且每次追加整数组复制 → O(n²)）。
              events: appendCappedEvent(current.events, event),
            }
          }
          if (event.role !== 'user') running = true
        } else if (event.type === 'TEXT_MESSAGE_CONTENT' && mid) {
          if (event.role !== 'user') markChatChunk(sessionId, mid)
          const index = findIndex(mid)
          if (index === -1) {
            messages.push({
              id: mid, role: event.role === 'user' ? 'user' : 'assistant',
              content: appendMessageContent('', event), status: 'running',
              live_started: event.role !== 'user' || undefined,
              engine: event.engine, model: event.model, created_at: event.created_at, events: [],
            })
          } else {
            messages[index] = {
              ...messages[index],
              content: appendMessageContent(messages[index].content, event),
              live_started: event.role !== 'user' || messages[index].live_started,
            }
          }
          if (event.role !== 'user') running = true
        } else if (
          isCustom(event, config.proposalEvent ?? '')
          && config.proposalExtractor
        ) {
          const value = customValue(event)
          const items = config.proposalExtractor(value)
          if (items.length > 0 || value.proposals !== undefined) {
            latestProposals = items
            if (mid) {
              const index = findIndex(mid)
              if (index === -1) {
                messages.push({ id: mid, role: 'assistant', content: '', status: 'running', proposals: items })
              } else {
                messages[index] = { ...messages[index], proposals: items }
              }
            }
          }
          rejectionMessage = ''
        } else if (isCustom(event, config.rejectionEvent ?? '')) {
          latestProposals = []
          rejectionMessage = config.rejectionMessageExtractor
            ? config.rejectionMessageExtractor(customValue(event))
            : fallbackRejected()
        } else if (
          isCustom(event, config.resultEvent ?? '')
          && config.resultExtractor
        ) {
          latestResult = config.resultExtractor(customValue(event))
          if (mid && latestResult) {
            const index = findIndex(mid)
            if (index === -1) {
              messages.push({ id: mid, role: 'assistant', content: '', status: 'running', result: latestResult })
            } else {
              messages[index] = { ...messages[index], result: latestResult }
            }
          }
        } else if (isCustom(event, CUSTOM.error) || event.type === 'error') {
          running = false
          if (mid) {
            const error = String((isCustom(event, CUSTOM.error)
              ? customValue(event).message
              : (event.data as Record<string, unknown> | undefined)?.message)
              || fallbackFailed())
            const index = findIndex(mid)
            if (index === -1) {
              messages.push({
                id: mid, role: 'assistant', content: '', status: 'error', error,
                engine: event.engine, model: event.model, created_at: event.created_at,
                events: [event],
              })
            } else {
              messages[index] = {
                ...messages[index], status: 'error', error,
                events: appendCappedEvent(messages[index].events, event),
              }
            }
          }
        } else if (event.type === 'TEXT_MESSAGE_END' && mid) {
          running = false
          const index = findIndex(mid)
          const status = event.status === 'error' || event.status === 'failed'
            || (!event.status && index !== -1 && messages[index].status === 'error')
            ? 'error'
            : event.status === 'stopped'
              ? 'stopped'
              : 'succeeded'
          const content = typeof event.content === 'string'
            ? event.content
            : index !== -1
              ? messages[index].content
              : ''
          if (index === -1) {
            messages.push({
              id: mid,
              role: 'assistant',
              content,
              status,
              engine: event.engine,
              model: event.model,
              error: status === 'error' ? event.error || content || fallbackFailed() : undefined,
              created_at: event.created_at,
              ended_at: event.ended_at ?? event.created_at,
              events: [],
            })
          } else {
            messages[index] = {
              ...messages[index],
              content,
              status,
              error: status === 'error' ? event.error || messages[index].error || content || fallbackFailed() : messages[index].error,
              ended_at: event.ended_at ?? event.created_at,
            }
          }
        } else if (isCustom(event, CUSTOM.a2ui) && mid) {
          a2uiMessages = {
            ...(a2uiMessages ?? {}),
            [mid]: appendCappedA2uiPayload(
              a2uiMessages?.[mid],
              customValue(event),
            ),
          }
        } else if ((isReasoningEvent(event) || isToolEvent(event)) && mid) {
          // Preserve process events so the message can render text and tools in sequence.
          pushEvent(mid)
        } else if (
          mid && (
            isCustom(event, CUSTOM.usage)
            || isCustom(event, CUSTOM.plan)
            || isCustom(event, CUSTOM.planUpdate)
            || isCustom(event, CUSTOM.goalUpdate)
            || isCustom(event, CUSTOM.planRemoved)
            || isCustom(event, CUSTOM.interactionRequest)
            || isCustom(event, CUSTOM.interactionResponse)
            || isCustom(event, CUSTOM.asyncQuestion)
            || isCustom(event, CUSTOM.subagent)
            || isCustom(event, CUSTOM.compacted)
            || isCustom(event, CUSTOM.sessionStarted)
            || isCustom(event, CUSTOM.engineState)
            || isCustom(event, CUSTOM.sessionInfoUpdate)
            || isCustom(event, CUSTOM.availableCommandsUpdate)
            || isCustom(event, CUSTOM.configOptionUpdate)
            || isCustom(event, CUSTOM.currentModeUpdate)
            || isCustom(event, CUSTOM.mcpMessage)
            || isCustom(event, CUSTOM.elicitationCompleted)
            || isCustom(event, CUSTOM.acpRaw)
          )
        ) {
          pushEvent(mid)
        } else if (
          mid && (
            event.type === 'thinking_delta'
            || event.type === 'tool_use'
            || event.type === 'tool_input_delta'
            || event.type === 'tool_result'
            || event.type === 'usage'
            || event.type === 'interaction_request'
            || event.type === 'interaction_response'
            || event.type === 'plan'
            || event.type === 'subagent'
          )
        ) {
          pushEvent(mid)
        }

        if (mid) {
          const outputIndex = messages.findIndex((message) => message.id === mid)
          if (outputIndex >= 0) {
            const message = messages[outputIndex]
            if(message.role==='assistant'&&(isCustom(event,CUSTOM.sessionStarted)||isCustom(event,CUSTOM.sessionInfoUpdate)||isCustom(event,CUSTOM.usage))){
              const model=customValue(event).model
              if(typeof model==='string'&&model.trim())messages[outputIndex]={...message,model:model.trim()}
            }
            const summary = preserveFirstOutput(message.event_summary, [event])
            if (summary !== message.event_summary) messages[outputIndex] = { ...messages[outputIndex], event_summary: summary }
          }
        }
        return {
          sessions: upsertSession(s.sessions, sessionId, {
            ...session,
            messages,
            running,
            latestProposals,
            rejectionMessage,
            latestResult,
            a2uiMessages,
            availableCommands,
          }, maxSessions),
        }
      })
    },

    setMessageEventLoading: (sessionId, messageId, loading, error = '') =>
      set((s) => {
        const session = s.sessions[sessionId]
        if (!session) return s
        return {
          sessions: upsertSession(s.sessions, sessionId, {
            ...session,
            messages: session.messages.map((message) => message.id === messageId
              ? {
                  ...message,
                  event_detail: {
                    ...message.event_detail,
                    available: true,
                    loading,
                    error,
                  },
                }
              : message),
          }, maxSessions),
        }
      }),

    setMessageEventDetails: (sessionId, messageId, events, detail) =>
      set((s) => {
        const session = s.sessions[sessionId]
        if (!session) return s
        return {
          sessions: upsertSession(s.sessions, sessionId, {
            ...session,
            messages: session.messages.map((message) => message.id === messageId
              ? {
                  ...message,
                  events: mergeMessageEvents(events, (message.events ?? []).filter(event => !event.previewOnly)),
                  event_detail: {
                    ...message.event_detail,
                    available: true,
                    loaded: !detail.preview,
                    preview_loaded: true,
                    loading: false,
                    complete: detail.complete,
                    next_cursor: detail.next_cursor,
                    error: '',
                  },
                }
              : message),
          }, maxSessions),
        }
      }),

    markStopped: (sessionId) =>
      set((s) => {
        const session = s.sessions[sessionId]
        if (!session) return s
        return {
          sessions: upsertSession(s.sessions, sessionId, {
            ...session,
            running: false,
            messages: session.messages.map((message) => (
              message.role === 'assistant' && message.status === 'running'
                ? { ...message, status: 'stopped', ended_at: new Date().toISOString() }
                : message
            )),
          }, maxSessions),
        }
      }),

    resetSession: (sessionId) =>
      set((s) => {
        const next = { ...s.sessions }
        delete next[sessionId]
        return { sessions: next }
      }),
  }))
}
