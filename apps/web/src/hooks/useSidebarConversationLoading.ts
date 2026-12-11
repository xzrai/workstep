import { useEffect, useRef } from 'react'
import { useChatListStore } from '../stores/chatSessionStore'

/** Reuse loaded lists on drawer open; expanding a conversation section refreshes it. */
export function useSidebarConversationLoading(visible: boolean, projectIds: string[]) {
  const attempted = useRef(new Set<string>())
  const wasVisible = useRef(false)
  const projectKey = JSON.stringify(projectIds)
  useEffect(() => {
    const opening = visible && !wasVisible.current
    wasVisible.current = visible
    if (!visible) {
      attempted.current.clear()
      return
    }
    const ids = JSON.parse(projectKey) as string[]
    const current = new Set(ids)
    for (const id of attempted.current) {
      if (!current.has(id)) attempted.current.delete(id)
    }
    for (const id of ids) {
      if (attempted.current.has(id)) continue
      attempted.current.add(id)
      const store = useChatListStore.getState()
      // Local inserts can populate sessionsByProject before the first list fetch.
      if (opening && store.listLoadingByProject[id] === false && !store.listErrorByProject[id]
        && id in store.sessionsByProject) continue
      void store.fetchSessions(id, true)
    }
  }, [visible, projectKey])
}
