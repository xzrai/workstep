import { useCallback, useEffect, useRef, useState } from 'react'
import { chatSessionApi, type WorkflowGenHistoryMessage } from '../../api/client'
import { roundtableApi, type RoundtableMessage, type RoundtableSnapshot } from '../../api/roundtable'
import { createAssistantStore, type AssistantChatEvent, type AssistantChatMessage } from '../../stores/assistantStore'
import { getMessageHistoryPageSize, loadMessageHistoryPageSize } from '../../stores/userSettingsStore'

export const ROUNDTABLE_CHANNEL = 'roundtable'
export const ROUNDTABLE_CHANGED = 'roundtable.changed'
export const useRoundtableMessages = createAssistantStore({ channel: ROUNDTABLE_CHANNEL })

const listeners = new Map<string, () => void>()
const scope = (projectId: string, sessionId: string) => JSON.stringify([projectId, sessionId])

export function refreshRoundtable(projectId: string, sessionId: string) {
  listeners.get(scope(projectId, sessionId))?.()
}

export function handleRoundtableEvent(event: AssistantChatEvent & { project_id?: string }) {
  if (event.channel !== ROUNDTABLE_CHANNEL || !event.project_id || !event.session_id
    || !listeners.has(scope(event.project_id, event.session_id))) return
  if (event.type === 'CUSTOM' && event.name === ROUNDTABLE_CHANGED) {
    refreshRoundtable(event.project_id, event.session_id)
  } else {
    useRoundtableMessages.getState().handleWsEvent(event)
  }
}

const statuses: Record<string, AssistantChatMessage['status']> = {
  running: 'running', failed: 'error', error: 'error', stopped: 'stopped', interrupted: 'stopped',
}

function normalizeRoundtableMessage(message: RoundtableMessage | WorkflowGenHistoryMessage): AssistantChatMessage {
  return {
    ...message,
    author_id: message.author_id ?? ('agent_id' in message ? message.agent_id ?? undefined : undefined),
    status: (message.status && statuses[message.status]) || 'succeeded',
    events: message.events?.map(event => ({ ...event, type: event.type || '', data: event.data || {} })),
  }
}

export function useRoundtable(projectId: string, sessionId: string, refreshSidebar: () => void) {
  const [snapshot, setSnapshot] = useState<RoundtableSnapshot>()
  const [readError, setReadError] = useState('')
  const reload = useRef<() => Promise<void>>(async () => {})
  const history = useRef({
    older: async (_beforePrepend?: () => void) => {},
    message: async (_id: string) => false,
  })
  const refresh = useCallback(() => reload.current(), [])
  const loadOlderHistory = useCallback((beforePrepend?: () => void) => history.current.older(beforePrepend), [])
  const loadHistoryMessage = useCallback((id: string) => history.current.message(id), [])
  const sidebarRefresh = useRef(refreshSidebar)
  sidebarRefresh.current = refreshSidebar
  useEffect(() => {
    let active = true
    let requested = false
    let inFlight: Promise<void> | null = null
    let latest: RoundtableSnapshot | undefined
    let timer: ReturnType<typeof setTimeout> | undefined
    const messageStore = useRoundtableMessages.getState()
    const contiguous = new Set<string>()
    let paging = false
    let hasOlder = true
    const mergeHistory = (messages: AssistantChatMessage[], running: boolean, unchanged = useRoundtableMessages.getState().sessions[sessionId]?.messages) => {
      const loaded = new Map((unchanged ?? []).map(message => [message.id, message]))
      for (const message of messages) loaded.set(message.id, message)
      const sorted = [...loaded.values()].sort((a, b) => a.id.localeCompare(b.id))
      messageStore.hydrateSession(sessionId, sorted, running, unchanged)
    }
    history.current = {
      older: async (beforePrepend) => {
        if (!active || !latest || paging || !hasOlder) return
        paging = true
        try {
          const pageSize = getMessageHistoryPageSize()
          const detail = await chatSessionApi.get(sessionId, projectId, pageSize, contiguous.size)
          if (!active) return
          hasOlder = detail.messages.length === pageSize
          const next = detail.messages.filter(message => !contiguous.has(message.id))
          next.forEach(message => contiguous.add(message.id))
          if (next.length) {
            beforePrepend?.()
            mergeHistory(next.map(normalizeRoundtableMessage), !!latest.active_round_id)
          }
        } catch (error) {
          if (active) setReadError(error instanceof Error ? error.message : String(error))
        } finally {
          paging = false
        }
      },
      message: async id => {
        if (!active || !latest) return false
        try {
          const message = await roundtableApi.getMessage(sessionId, projectId, id)
          if (!active) return false
          mergeHistory([normalizeRoundtableMessage(message)], !!latest.active_round_id)
          return true
        } catch (error) {
          if (active) setReadError(error instanceof Error ? error.message : String(error))
          return false
        }
      },
    }
    const load = () => {
      requested = true
      if (inFlight) return inFlight
      clearTimeout(timer)
      inFlight = (async () => {
        while (active && requested) {
          requested = false
          try {
            const unchanged = useRoundtableMessages.getState().sessions[sessionId]?.messages
            await loadMessageHistoryPageSize()
            if (!active) return
            const current = await roundtableApi.get(sessionId, projectId)
            if (!active || requested) continue
            const messages = current.messages.map(normalizeRoundtableMessage)
            if (!latest) hasOlder = current.has_older_messages ?? current.messages.length === getMessageHistoryPageSize()
            for (const message of messages) contiguous.add(message.id)
            const persisted = new Set(messages.map(message => message.id))
            for (const live of current.active_messages ?? (current.active_message ? [current.active_message] : [])) {
              if (!persisted.has(live.id)) messages.push(normalizeRoundtableMessage(live))
            }
            // A failed member may have no persisted reply. Keep any stream updated during this request.
            if (!current.active_round_id && !current.active_round_ids?.length && !current.active_messages?.length && !current.active_message) {
              const cached = useRoundtableMessages.getState().sessions[sessionId]?.messages
              for (const row of unchanged ?? []) {
                if (row.role === 'assistant' && row.status === 'running' && !persisted.has(row.id) && cached?.includes(row)) {
                  messageStore.removeMessage(sessionId, row.id)
                }
              }
            }
            setSnapshot(current)
            setReadError('')
            messageStore.hydrateSession(sessionId, messages, !!current.active_round_id, unchanged)
            if (latest && (latest.active_round_id !== current.active_round_id || latest.title !== current.title)) {
              sidebarRefresh.current()
            }
            latest = current
          } catch (error) {
            if (active) setReadError(error instanceof Error ? error.message : String(error))
          }
        }
      })().finally(() => {
        inFlight = null
        if (active && !latest?.paused && (latest?.active_round_id || latest?.rounds.some(round => round.status === 'queued'))) {
          timer = setTimeout(load, 15000)
        }
      })
      return inFlight
    }
    const key = scope(projectId, sessionId)
    const listener = () => { void load() }
    listeners.set(key, listener)
    reload.current = load
    window.addEventListener('focus', listener)
    window.addEventListener('workstep:reconnected', listener)
    listener()
    return () => {
      active = false
      clearTimeout(timer)
      window.removeEventListener('focus', listener)
      window.removeEventListener('workstep:reconnected', listener)
      if (listeners.get(key) === listener) listeners.delete(key)
      messageStore.resetSession(sessionId)
    }
  }, [projectId, sessionId])
  return { snapshot, readError, refresh, loadOlderHistory, loadHistoryMessage }
}
