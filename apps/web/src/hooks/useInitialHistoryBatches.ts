import { useEffect, useState, type RefObject } from 'react'
import { runtimeStamp, timeRuntimeMark } from '../utils/runtimeDiagnostics'
import { flushSync } from 'react-dom'

const ROWS_PER_BATCH = 4
export const HISTORY_PRELOAD_SCREENS = 3

/** Stage first paint and keep older fetched rows buffered above the viewport. */
export function useInitialHistoryBatches(scope: string, messages: readonly { id: string }[],
  list: RefObject<HTMLDivElement | null>, prependHeight: RefObject<number | null>) {
  const first = scope ? messages[0]?.id : undefined
  const initialHidden = scope ? Math.max(0, messages.length - ROWS_PER_BATCH) : 0
  const [page, setPage] = useState(() => ({ scope, first, hidden: initialHidden }))
  let current = page
  if (scope !== page.scope) {
    current = { scope, first, hidden: initialHidden }
  } else if (first !== page.first) {
    const preceding = prependHeight.current === null ? 0 : messages.findIndex(row => row.id === page.first)
    current = { scope, first, hidden: Math.max(0, preceding - ROWS_PER_BATCH) }
  }
  if (current !== page) setPage(current)
  const hidden = Math.min(current.hidden, messages.length)

  useEffect(() => {
    const container = list.current
    if (!hidden || !container) return
    let frame = 0
    const withinRange = () => container.scrollTop <= container.clientHeight * HISTORY_PRELOAD_SCREENS
    const schedule = () => {
      if (frame || !withinRange()) return
      frame = requestAnimationFrame(() => {
        frame = 0
        if (!withinRange()) return
        const start = runtimeStamp()
        prependHeight.current = container.scrollHeight
        // Commit before another scroll event can change the measured anchor.
        flushSync(() => setPage(previous => ({ ...previous, hidden: Math.max(0, hidden - ROWS_PER_BATCH) })))
        timeRuntimeMark('chat-history-batch', start)
      })
    }
    // Give the first batch a paint opportunity before doing additional work.
    frame = requestAnimationFrame(() => { frame = 0; schedule() })
    container.addEventListener('scroll', schedule, { passive: true })
    return () => {
      cancelAnimationFrame(frame)
      container.removeEventListener('scroll', schedule)
    }
  }, [scope, first, hidden, list, prependHeight])
  return hidden
}
