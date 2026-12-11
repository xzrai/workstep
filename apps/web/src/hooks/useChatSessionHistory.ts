import { runtimeStamp, timeRuntimeMark } from '../utils/runtimeDiagnostics'
import { useChatMessageEvents } from './useChatMessageEvents'
import { useCallback, useEffect, useRef, useState } from 'react'
import { chatSessionApi, type ChatSessionDetail } from '../api/client'
import { useI18n } from '../i18n'
import { getMessageHistoryPageSize, loadMessageHistoryPageSize } from '../stores/userSettingsStore'
import { useChatSessionStore } from '../stores/chatSessionStore'
import type { AssistantChatMessage } from '../stores/assistantStore'
import { useChatExecutionConfigStore } from '../stores/chatExecutionConfigStore'

const pendingPages = new Map<string, {
  controller: AbortController
  result: Promise<ChatSessionDetail>
  consumers: number
}>()

async function requestHistoryPage(sessionId: string, projectId: string, limit: number, offset: number, signal?: AbortSignal) {
  signal?.throwIfAborted()
  const start = runtimeStamp()
  const key = JSON.stringify([projectId, sessionId, limit, offset])
  let pending = pendingPages.get(key)
  if (!pending) {
    const controller = new AbortController()
    pending = { controller, result: chatSessionApi.get(sessionId, projectId, limit, offset, controller.signal), consumers: 0 }
    pendingPages.set(key, pending)
  }
  const page = pending
  page.consumers++
  let subscribed = true
  const release = () => {
    if (!subscribed) return
    subscribed = false
    if (--page.consumers !== 0 || pendingPages.get(key) !== page) return
    pendingPages.delete(key)
    if (signal?.aborted) page.controller.abort()
  }
  signal?.addEventListener('abort', release, { once: true })
  try {
    return await page.result
  } finally {
    signal?.removeEventListener('abort', release)
    release()
    if (!signal?.aborted) timeRuntimeMark('chat-history-request', start)
  }
}

function normalizeMessages(messages: ChatSessionDetail['messages']) {
  return messages.map((message) => ({
    ...message,
    events: (message.events || []).map((event) => ({
      ...event, type: event.type || '', data: event.data || {},
    })),
  }))
}

export interface InitialSessionHistory {
  projectId: string
  detail: ChatSessionDetail
  limit: number
  unchangedMessages: AssistantChatMessage[]
}

/** Load the first page and retain the live-message snapshot used when merging it. */
export async function loadInitialSessionHistory(sessionId: string, projectId: string): Promise<InitialSessionHistory> {
  const limit = await loadMessageHistoryPageSize()
  const unchangedMessages = useChatSessionStore.getState().sessions[sessionId]?.messages ?? []
  const detail = await requestHistoryPage(sessionId, projectId, limit, 0)
  return { projectId, detail, limit, unchangedMessages }
}

interface Options {
  /** Session selected by the URL; only this identity triggers history hydration. */
  sessionId: string | null
  /** Current store session can change when the send endpoint migrates its id. */
  messageSessionId?: string | null
  projectId?: string
  initialHistory?: InitialSessionHistory
  waitForPaint?: boolean
  onLoaded: (detail: ChatSessionDetail) => void
  onMissing: () => void
}

/** Loads a selected session and its paged event details into the shared store. */
export function useChatSessionHistory({ sessionId, messageSessionId, projectId, initialHistory, waitForPaint, onLoaded, onMissing }: Options) {
  const [historyError, setHistoryError] = useState('')
  const [historyLoading, setHistoryLoading] = useState(false)
  const [loadedScope, setLoadedScope] = useState('')
  const scope = projectId && sessionId ? `${projectId}/${sessionId}` : ''
  const historyReady = Boolean(scope && loadedScope === scope)
  const [paintedScope, setPaintedScope] = useState('')
  const historyPainted = historyReady && paintedScope === scope
  const retryRef = useRef<() => void>(() => {})
  const retryHistory = useCallback(() => retryRef.current(), [])
  const pageRef = useRef<{ key: string; offset: number; hasOlder: boolean; loading: boolean; limit: number; signal?: AbortSignal }>(
    { key: '', offset: 0, hasOlder: false, loading: false, limit: getMessageHistoryPageSize() },
  )
  const { t } = useI18n()
  const callbacks = useRef({ onLoaded, onMissing })
  const preparedHistory = useRef(initialHistory)
  callbacks.current = { onLoaded, onMissing }

  useEffect(() => {
    setHistoryError('')
    setHistoryLoading(false)
    if (!sessionId || !projectId) return
    let active = true
    const controller = new AbortController()
    // Settings changes affect the next request without reloading the conversation.
    const page = { limit: getMessageHistoryPageSize(), key: scope, offset: 0, hasOlder: false, loading: true, signal: controller.signal }
    pageRef.current = page
    const store = useChatSessionStore.getState()
    store.newSession(sessionId)
    let inFlight = false
    let refreshPending = false
    const load = (refresh = false) => {
      if (inFlight) { refreshPending = true; return }
      inFlight = true
      setHistoryError('')
      setHistoryLoading(true)
      page.loading = true
      const started = runtimeStamp()
      const prepared = !refresh && preparedHistory.current?.projectId === projectId &&
        preparedHistory.current.detail.id === sessionId ? preparedHistory.current : undefined
      const unchangedMessages = prepared?.unchangedMessages ?? useChatSessionStore.getState().sessions[sessionId]?.messages ?? []
      const firstPage = prepared ? Promise.resolve(prepared.detail) : loadMessageHistoryPageSize().then(limit => {
        page.limit = limit
        if (!active) return null
        return requestHistoryPage(sessionId, projectId, page.limit, 0, page.signal)
      })
      void firstPage
        .then(async (detail) => {
          if (!active || !detail) return
          if (prepared) {
            page.limit = prepared.limit
            preparedHistory.current = undefined
          }
          useChatExecutionConfigStore.getState().receive(projectId, detail)
          const recoveredPages: ChatSessionDetail['messages'][] = []
          const seen = new Set<string>()
          const unresolved = new Set(unchangedMessages
            .filter(message => message.role === 'assistant' && message.status === 'running')
            .map(message => message.id))
          let offset = 0
          let rows = detail.messages || []
          // Recover the terminal message even when queued CLI turns pushed it past page one.
          for (;;) {
            offset += rows.length
            recoveredPages.push(rows.filter(row => !seen.has(row.id)))
            for (const row of rows) {
              seen.add(row.id)
              unresolved.delete(row.id)
            }
            if (!unresolved.size || rows.length < page.limit || offset >= detail.message_count) break
            const older = await requestHistoryPage(sessionId, projectId, page.limit, offset, page.signal)
            if (!active) return
            rows = older.messages || []
          }
          page.offset = offset
          page.hasOlder = rows.length === page.limit
          page.loading = false
          if (!refresh) callbacks.current.onLoaded(detail)
          store.newSession(detail.id)
          const mergeStart = runtimeStamp()
          store.hydrateSession(
            detail.id,
            normalizeMessages(recoveredPages.reverse().flat()),
            detail.running,
            unchangedMessages,
          )
          timeRuntimeMark('chat-history-merge', mergeStart)
          setLoadedScope(`${projectId}/${sessionId}`)
          if (!refresh && started !== undefined) requestAnimationFrame(() => timeRuntimeMark('chat-history', started))
        })
        .catch((reason) => {
          page.loading = false
          if (!active) return
          if (reason?.status === 404 && !refresh) callbacks.current.onMissing()
          else setHistoryError(`${reason?.status ? `HTTP ${reason.status}: ` : ''}${reason instanceof Error ? reason.message : t('chatSession.loadFailed')}`)
        })
        .finally(() => {
          inFlight = false
          if (active) setHistoryLoading(false)
          if (active && refreshPending) { refreshPending = false; load(true) }
        })
    }
    retryRef.current = () => load()
    const recovered = () => load(true)
    window.addEventListener('workstep:reconnected', recovered)
    load()
    return () => {
      active = false
      controller.abort()
      retryRef.current = () => {}
      window.removeEventListener('workstep:reconnected', recovered)
      pageRef.current = { key: '', offset: 0, hasOlder: false, loading: false, limit: getMessageHistoryPageSize() }
    }
  }, [sessionId, projectId, scope])

  useEffect(() => {
    if (!waitForPaint || !historyReady) return
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => setPaintedScope(scope))
    })
    return () => cancelAnimationFrame(frame)
  }, [scope, waitForPaint, historyReady])

  const loadOlderHistory = useCallback(async (beforePrepend?: () => void) => {
    const currentSessionId = messageSessionId || sessionId
    const page = pageRef.current
    if (!currentSessionId || !projectId || page.key !== `${projectId}/${currentSessionId}`
      || page.loading || !page.hasOlder) return
    page.loading = true
    try {
      page.limit = getMessageHistoryPageSize()
      const unchangedMessages = useChatSessionStore.getState().sessions[currentSessionId]?.messages ?? []
      const detail = await requestHistoryPage(currentSessionId, projectId, page.limit, page.offset, page.signal)
      if (pageRef.current !== page) return
      const messages = detail.messages || []
      page.offset += messages.length
      page.hasOlder = messages.length === page.limit
      if (messages.length) {
        beforePrepend?.()
        const mergeStart = runtimeStamp()
        useChatSessionStore.getState().hydrateSession(currentSessionId, normalizeMessages(messages), detail.running, unchangedMessages)
        timeRuntimeMark('chat-history-merge', mergeStart)
      }
    } catch {
      // Keep the offset so another upward scroll can retry this page.
    } finally {
      page.loading = false
    }
  }, [sessionId, messageSessionId, projectId])

  const loadMessageEvents = useChatMessageEvents(messageSessionId || sessionId, projectId, useChatSessionStore.getState)

  return { loadMessageEvents, loadOlderHistory, historyError, historyLoading, historyReady, historyPainted, retryHistory }
}
