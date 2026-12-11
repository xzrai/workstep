import { useCallback } from 'react'
import { chatSessionApi } from '../api/client'
import { useI18n } from '../i18n'
import type { createAssistantStore } from '../stores/assistantStore'
import type { FileChangesQuery } from '../utils/messageFileChanges'

/** Load persisted process details into the store that owns the conversation. */
export function useChatMessageEvents(
  currentSessionId: string | null | undefined,
  projectId: string | undefined,
  getState: ReturnType<typeof createAssistantStore>['getState'],
) {
  const { t } = useI18n()
  return useCallback(async (messageId: string, query?: FileChangesQuery, preview = false) => {
    if (!currentSessionId || !projectId) return
    if (query) return chatSessionApi.messageEvents(currentSessionId, messageId, projectId, 0, undefined, query)
    const store = getState()
    const message = store.sessions[currentSessionId]?.messages.find((item) => item.id === messageId)
    if (!message?.event_detail?.available || message.event_detail.loaded || message.event_detail.loading) return
    if (preview && message.event_detail.preview_loaded) return
    store.setMessageEventLoading(currentSessionId, messageId, true)
    try {
      // Opening a running conversation only needs a recent preview. Never
      // drain its entire journal just to populate a collapsed process header.
      let cursor = 0
      let complete = false
      const events = [] as NonNullable<typeof message.events>
      while (!complete) {
        const page = await chatSessionApi.messageEvents(currentSessionId, messageId, projectId, cursor, preview ? 2 : undefined, undefined, preview)
        events.push(...page.events.map((event) => ({
          ...event,
          type: event.type || '',
          data: event.data || {},
        })))
        complete = page.complete || page.next_cursor === null
        if (preview) break
        if (!complete) {
          const nextCursor = page.next_cursor
          if (nextCursor === null || nextCursor === cursor) {
            throw new Error('Event detail cursor did not advance')
          }
          cursor = nextCursor
        }
      }
      store.setMessageEventDetails(currentSessionId, messageId, events, {
        complete: !preview,
        next_cursor: null,
        preview,
      })
    } catch (reason) {
      store.setMessageEventLoading(
        currentSessionId, messageId, false,
        reason instanceof Error ? reason.message : t('chatSession.loadFailed'),
      )
    }
  }, [currentSessionId, projectId, getState, t])
}
