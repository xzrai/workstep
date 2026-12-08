import { getMessageHistoryPageSize, loadMessageHistoryPageSize } from '../stores/userSettingsStore'
import type { FileChangesQuery } from '../utils/messageFileChanges'
import { useCallback, useEffect, useLayoutEffect, useRef, useState,
  type Dispatch, type MutableRefObject, type RefObject, type SetStateAction } from 'react'
import { taskApi } from '../api/client'
import { loadTaskHistoryWithRetry, mergeLoadedTaskMessageEvents,
  mergeRefreshedTaskHistory } from '../pages/taskHistoryModel'
import { mergeSharedHistorySnapshot } from '../pages/sharedTaskMessages'

interface TaskHistoryOptions {
  snapshot?: any[]
  taskId: string
  projectId: string
  userMessageEvents: number
  reviewEventSignal: string
  chatScrollRef: RefObject<HTMLDivElement | null>
  shouldFollowMessagesRef: MutableRefObject<boolean>
  lastProgrammaticScrollTopRef: MutableRefObject<number>
}

export interface TaskHistoryState {
  historyMessages: any[]
  setHistoryMessages: Dispatch<SetStateAction<any[]>>
  historyLoading: boolean
  initialAttemptPending: boolean
  loadOlderHistory: () => Promise<void>
  loadMessageEvents: (messageId: string, query?: FileChangesQuery) => Promise<unknown>
}

/** Owns persisted task messages, older pages, detail events, and refresh signals. */
export function useTaskHistory({ taskId, projectId, userMessageEvents,
  reviewEventSignal, chatScrollRef, shouldFollowMessagesRef,
  lastProgrammaticScrollTopRef, snapshot }: TaskHistoryOptions): TaskHistoryState {
  const [historyMessages, setHistoryMessages] = useState<any[]>([])
  const [historyLoading, setHistoryLoading] = useState(() => Boolean(taskId && projectId && !snapshot))
  const [initialAttemptPending, setInitialAttemptPending] = useState(historyLoading)
  const offsetRef = useRef(0)
  const hasOlderRef = useRef(true)
  const olderLoadingRef = useRef(false)
  const prependScrollHeightRef = useRef<number | null>(null)
  const refreshHistoryRef = useRef<(() => void) | null>(null)
  const refreshSeenRef = useRef<{ key: string; user: number; review: string } | null>(null)
  const eventDetailInFlightRef = useRef(new Set<string>())
  useEffect(() => {
    if (snapshot) setHistoryMessages(current => mergeSharedHistorySnapshot(current, snapshot))
  }, [snapshot])

  useEffect(() => {
    if (!taskId || !projectId || snapshot) {
      return
    }
    const controller = new AbortController()
    let inFlight = false
    let refreshPending = false
    let timer: number | undefined
    setHistoryLoading(true)
    setInitialAttemptPending(true)
    offsetRef.current = 0
    hasOlderRef.current = true
    olderLoadingRef.current = false
    setHistoryMessages([])
    const refresh = () => {
      if (controller.signal.aborted) return
      if (inFlight) { refreshPending = true; return }
      window.clearTimeout(timer)
      timer = window.setTimeout(() => { void load(false) }, 50)
    }
    const load = async (initial: boolean) => {
      inFlight = true
      try {
        const pageSize = initial ? await loadMessageHistoryPageSize() : getMessageHistoryPageSize()
        if (controller.signal.aborted) return
        const response = await loadTaskHistoryWithRetry(
          async () => {
            try {
              return await taskApi.history(taskId, projectId, pageSize, 0, controller.signal)
            } catch (error) {
              if (initial && !controller.signal.aborted) setInitialAttemptPending(false)
              throw error
            }
          }, controller.signal,
        )
        if (controller.signal.aborted || !response) return
        const messages = response.messages || []
        if (initial) {
          offsetRef.current = messages.length
          hasOlderRef.current = messages.length === pageSize
        }
        setHistoryMessages((current) => mergeRefreshedTaskHistory(current, messages))
      } catch {
        // Keep the current timeline; the next recovery or message signal retries.
      } finally {
        inFlight = false
        if (!controller.signal.aborted) {
          if (initial) {
            setHistoryLoading(false)
            setInitialAttemptPending(false)
          }
          if (refreshPending) { refreshPending = false; refresh() }
        }
      }
    }
    refreshHistoryRef.current = refresh
    window.addEventListener('workstep:reconnected', refresh)
    void load(true)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      window.removeEventListener('workstep:reconnected', refresh)
      if (refreshHistoryRef.current === refresh) refreshHistoryRef.current = null
    }
  }, [taskId, projectId, Boolean(snapshot)])

  const loadOlderHistory = useCallback(async () => {
    if (!taskId || !projectId || historyLoading || olderLoadingRef.current || !hasOlderRef.current) return
    olderLoadingRef.current = true
    shouldFollowMessagesRef.current = false
    const container = chatScrollRef.current
    prependScrollHeightRef.current = container?.scrollHeight ?? null
    const offset = offsetRef.current
    try {
      const pageSize = getMessageHistoryPageSize()
      const response = await taskApi.history(taskId, projectId, pageSize, offset)
      const olderMessages = response.messages || []
      offsetRef.current += olderMessages.length
      hasOlderRef.current = olderMessages.length === pageSize
      setHistoryMessages((current) => {
        const currentIds = new Set(current.map((message) => String(message.id)))
        return [...olderMessages.filter((message: any) => !currentIds.has(String(message.id))), ...current]
      })
    } catch {
      prependScrollHeightRef.current = null
    } finally {
      olderLoadingRef.current = false
    }
  }, [historyLoading, projectId, taskId, chatScrollRef, shouldFollowMessagesRef])

  useLayoutEffect(() => {
    const previousHeight = prependScrollHeightRef.current
    const container = chatScrollRef.current
    if (previousHeight === null || !container) return
    const nextTop = container.scrollTop + container.scrollHeight - previousHeight
    container.scrollTop = nextTop
    lastProgrammaticScrollTopRef.current = nextTop
    prependScrollHeightRef.current = null
  }, [historyMessages, chatScrollRef, lastProgrammaticScrollTopRef])

  const loadMessageEvents = useCallback(async (messageId: string, query?: FileChangesQuery) => {
    if (!taskId || !projectId) return
    if (query) return taskApi.messageEvents(taskId, messageId, projectId, 0, undefined, query)
    if (eventDetailInFlightRef.current.has(messageId)) return
    const message = historyMessages.find((item) => item.id === messageId)
    if (!message?.event_detail?.available || message.event_detail.loaded || message.event_detail.loading) return
    eventDetailInFlightRef.current.add(messageId)
    setHistoryMessages((current) => current.map((item) => item.id === messageId
      ? { ...item, event_detail: { ...item.event_detail, loading: true, error: '' } } : item))
    try {
      let cursor = 0
      let complete = false
      const loadedEvents: any[] = []
      let nextCursor: number | null = null
      while (!complete) {
        const page = await taskApi.messageEvents(taskId, messageId, projectId, cursor)
        loadedEvents.push(...page.events)
        complete = page.complete || page.next_cursor === null
        nextCursor = page.next_cursor
        if (!complete) {
          if (nextCursor === null || nextCursor === cursor) throw new Error('Event detail cursor did not advance')
          cursor = nextCursor
        }
      }
      setHistoryMessages((current) => mergeLoadedTaskMessageEvents(
        current, messageId, loadedEvents, { complete, next_cursor: nextCursor },
      ))
    } catch (reason) {
      const error = reason instanceof Error ? reason.message : String(reason)
      setHistoryMessages((current) => current.map((item) => item.id === messageId
        ? { ...item, event_detail: { ...item.event_detail, loading: false, error } } : item))
    } finally {
      eventDetailInFlightRef.current.delete(messageId)
    }
  }, [historyMessages, projectId, taskId])

  // Remote user messages and review events both request the first page.
  useEffect(() => {
    if (!taskId || !projectId) {
      refreshSeenRef.current = null
      return
    }
    const key = `${taskId}-${projectId}`
    const previous = refreshSeenRef.current
    refreshSeenRef.current = { key, user: userMessageEvents, review: reviewEventSignal }
    // The initial history request already includes signals present when the panel opens.
    if (!previous || previous.key !== key
      || (previous.user === userMessageEvents && previous.review === reviewEventSignal)) return
    refreshHistoryRef.current?.()
  }, [projectId, taskId, userMessageEvents, reviewEventSignal])

  return { historyMessages, setHistoryMessages, historyLoading, initialAttemptPending, loadOlderHistory, loadMessageEvents }
}
