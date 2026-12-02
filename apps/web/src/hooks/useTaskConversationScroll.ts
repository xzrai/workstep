import { followConversationBottom, disposeConversationFollow } from '../utils/smoothConversationFollow'
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type MutableRefObject, type RefObject, type UIEvent, type WheelEvent } from 'react'
import type { LiveMessage } from '../stores/taskStore'
import { actionConversationScrollKey, type ActionRunLike } from '../utils/actionConversation'
import {
  conversationBottomScrollTop,
  hasActiveSelectionWithin,
  isAutoShrinkClamp,
  isNearConversationBottom,
  observeContentResize,
  shouldPauseConversationFollow,
} from '../utils/conversationScroll'
import { useComposerOverlayClearance } from './useComposerOverlayClearance'

type ScrollOptions = {
  active?: boolean
  conversationKey?: string
  historyMessages: unknown[]
  liveMessages: Record<string, LiveMessage>
  events: unknown[]
  content: string
  actionRuns?: ActionRunLike[]
  chatScrollRef?: RefObject<HTMLDivElement | null>
  chatEndRef?: RefObject<HTMLDivElement | null>
  shouldFollowMessagesRef?: MutableRefObject<boolean>
  lastProgrammaticScrollTopRef?: MutableRefObject<number>
  stepLastMessageRefs?: MutableRefObject<Record<string, HTMLDivElement | null>>
  pendingStepScrollRef?: MutableRefObject<string | null>
  hasUnreadMessages?: boolean
  onUnreadMessagesChange?: (value: boolean) => void
  onLoadOlderHistory?: () => void
}

/** Owns follow, unread, media resize, and scroll interaction for a task transcript. */
export function useTaskConversationScroll({
  active = true,
  conversationKey,
  historyMessages, liveMessages, events, content, actionRuns,
  chatScrollRef, chatEndRef, shouldFollowMessagesRef, lastProgrammaticScrollTopRef,
  stepLastMessageRefs, pendingStepScrollRef, hasUnreadMessages,
  onUnreadMessagesChange, onLoadOlderHistory,
}: ScrollOptions) {
  const localScrollRef = useRef<HTMLDivElement>(null)
  const localEndRef = useRef<HTMLDivElement>(null)
  const localFollowRef = useRef(true)
  const localProgrammaticRef = useRef(0)
  const localStepLastRef = useRef<Record<string, HTMLDivElement | null>>({})
  const localPendingStepRef = useRef<string | null>(null)
  const [localUnread, setLocalUnread] = useState(false)
  const [, requestStepNavigation] = useState(0)
  const scrollRef = chatScrollRef ?? localScrollRef
  const endRef = chatEndRef ?? localEndRef
  const followRef = shouldFollowMessagesRef ?? localFollowRef
  const programmaticRef = lastProgrammaticScrollTopRef ?? localProgrammaticRef
  const stepLastRef = stepLastMessageRefs ?? localStepLastRef
  const pendingScrollRef = pendingStepScrollRef ?? localPendingStepRef
  const lastScrollTopRef = useRef(0)
  const wasActiveRef = useRef(active)
  const previousConversationKeyRef = useRef(conversationKey)
  const hasPositionedHistoryRef = useRef(false)
  const lastScrollHeightRef = useRef(0)
  const contentRef = useRef<HTMLDivElement>(null)
  const liveContentRef = useRef(false)
  liveContentRef.current = Boolean(content) || Object.values(liveMessages).some(message => message.status === 'running')
    || Boolean(actionRuns?.some(run => ['preparing', 'running', 'stopping'].includes(run.status)))
  const [scrolledToBottom, setScrolledToBottom] = useState(true)
  const actionScrollKey = actionConversationScrollKey(actionRuns)
  const unreadMessages = hasUnreadMessages ?? localUnread
  const setUnreadMessages = useCallback((value: boolean) => {
    if (hasUnreadMessages === undefined) setLocalUnread(value)
    onUnreadMessagesChange?.(value)
  }, [hasUnreadMessages, onUnreadMessagesChange])

  const { registerOverlay, overlayPaddingBottom } = useComposerOverlayClearance({
    scrollRef, followRef, programmaticRef, scrollHeightRef: lastScrollHeightRef,
  })

  // Position restored history before paint; live content still uses smooth following.
  useLayoutEffect(() => {
    const conversationChanged = conversationKey !== previousConversationKeyRef.current
    previousConversationKeyRef.current = conversationKey
    if (conversationChanged) hasPositionedHistoryRef.current = false
    const returningToConversation = active && !wasActiveRef.current
    wasActiveRef.current = active
    if (!active) return
    const firstHistoryPage = historyMessages.length > 0 && !hasPositionedHistoryRef.current
    if (firstHistoryPage) hasPositionedHistoryRef.current = true
    if ((returningToConversation || conversationChanged) && !pendingScrollRef.current) followRef.current = true
    const container = scrollRef.current
    if (!returningToConversation && !conversationChanged && container && hasActiveSelectionWithin(
      container, container.ownerDocument.getSelection(),
    )) {
      followRef.current = false
      lastScrollHeightRef.current = container.scrollHeight
      setScrolledToBottom(false)
      setUnreadMessages(true)
      return
    }
    if (followRef.current) {
      if (container) {
        const target = conversationBottomScrollTop(container.scrollHeight, container.clientHeight)
        lastScrollHeightRef.current = container.scrollHeight
        // The shared animation owns programmaticRef: a future target is not a scroll echo.
        followConversationBottom(container, programmaticRef, followRef, returningToConversation || conversationChanged || firstHistoryPage)
        lastScrollTopRef.current = container.scrollTop
        setScrolledToBottom(isNearConversationBottom(container.scrollHeight, target, container.clientHeight))
      }
      setUnreadMessages(false)
    } else {
      if (container) lastScrollHeightRef.current = container.scrollHeight
      setScrolledToBottom(false)
      setUnreadMessages(true)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, conversationKey, historyMessages, liveMessages, events, content, actionScrollKey])

  // Keep step navigation in this scroll owner, including anchors loaded after the click.
  useEffect(() => {
    if (!active || !pendingScrollRef.current) return
    const frame = requestAnimationFrame(() => {
      const stepKey = pendingScrollRef.current
      const container = scrollRef.current
      const anchor = stepKey ? stepLastRef.current[stepKey] : null
      if (!container || !anchor || !container.contains(anchor)) return
      followRef.current = false
      const top = Math.max(0, Math.min(
        container.scrollTop + anchor.getBoundingClientRect().top
          - container.getBoundingClientRect().top - container.clientTop,
        conversationBottomScrollTop(container.scrollHeight, container.clientHeight),
      ))
      programmaticRef.current = top
      lastScrollTopRef.current = top
      lastScrollHeightRef.current = container.scrollHeight
      // Position immediately so content updates cannot interrupt a long smooth scroll.
      container.scrollTo({ top, behavior: 'instant' })
      pendingScrollRef.current = null
      setScrolledToBottom(isNearConversationBottom(container.scrollHeight, top, container.clientHeight))
    })
    return () => cancelAnimationFrame(frame)
  })

  const jumpToStep = (stepKey: string) => {
    followRef.current = false
    pendingScrollRef.current = stepKey
    requestStepNavigation(value => value + 1)
  }

  useEffect(() => {
    if (!active) return
    const container = scrollRef.current
    if (!container) return
    const onMediaLoad = () => {
      if (!followRef.current) return
      const target = conversationBottomScrollTop(container.scrollHeight, container.clientHeight)
      lastScrollHeightRef.current = container.scrollHeight
      followConversationBottom(container, programmaticRef, followRef, true)
      lastScrollTopRef.current = container.scrollTop
      setScrolledToBottom(isNearConversationBottom(container.scrollHeight, target, container.clientHeight))
    }
    container.addEventListener('load', onMediaLoad, true)
    return () => { container.removeEventListener('load', onMediaLoad, true); disposeConversationFollow(container) }
  }, [active, scrollRef, followRef, programmaticRef])

  useLayoutEffect(() => active ? observeContentResize({
    containerRef: scrollRef,
    contentRef,
    onResize: ({ height, viewportChanged }) => {
      const container = scrollRef.current
      if (!container || !followRef.current) return
      lastScrollHeightRef.current = height
      const target = conversationBottomScrollTop(container.scrollHeight, container.clientHeight)
      const immediate = viewportChanged || !liveContentRef.current
      followConversationBottom(container, programmaticRef, followRef, immediate)
      if (immediate) lastScrollTopRef.current = container.scrollTop
      setScrolledToBottom(isNearConversationBottom(container.scrollHeight, target, container.clientHeight))
    },
  }) : undefined, [active, scrollRef, followRef, programmaticRef])

  const onWheelCapture = (event: WheelEvent<HTMLDivElement>) => {
    if (shouldPauseConversationFollow({ type: 'wheel', deltaY: event.deltaY })) {
      pendingScrollRef.current = null
      followRef.current = false
    }
  }
  const onKeyDownCapture = (event: KeyboardEvent<HTMLDivElement>) => {
    if (shouldPauseConversationFollow({ type: 'key', key: event.key })) {
      pendingScrollRef.current = null
      followRef.current = false
    }
  }
  const onScroll = (event: UIEvent<HTMLDivElement>) => {
    const container = event.currentTarget
    const nearBottom = isNearConversationBottom(
      container.scrollHeight, container.scrollTop, container.clientHeight,
    )
    const programmaticEcho = Math.abs(container.scrollTop - programmaticRef.current) <= 1
    const autoShrinkClamp = isAutoShrinkClamp({
      scrollTop: container.scrollTop,
      prevScrollTop: lastScrollTopRef.current,
      scrollHeight: container.scrollHeight,
      prevScrollHeight: lastScrollHeightRef.current,
      clientHeight: container.clientHeight,
    })
    if (!programmaticEcho && container.scrollTop < lastScrollTopRef.current) {
      if (autoShrinkClamp) {
        programmaticRef.current = container.scrollTop
      } else if (!(
        container.scrollHeight > lastScrollHeightRef.current
        && lastScrollTopRef.current - container.scrollTop <= 2
      )) {
        followRef.current = false
      }
    }
    if (!programmaticEcho && container.scrollTop >= lastScrollTopRef.current && nearBottom && !followRef.current) {
      followRef.current = true
      setUnreadMessages(false)
    }
    if (container.scrollTop <= 40 && !programmaticEcho && !followRef.current) onLoadOlderHistory?.()
    setScrolledToBottom(nearBottom)
    lastScrollTopRef.current = container.scrollTop
    lastScrollHeightRef.current = container.scrollHeight
  }
  const jumpToLatest = () => {
    pendingScrollRef.current = null
    followRef.current = true
    setUnreadMessages(false)
    const container = scrollRef.current
    if (container) {
      followConversationBottom(container, programmaticRef, followRef)
    }
  }

  return {
    scrollRef, endRef, contentRef, stepLastRef, pendingScrollRef,
    scrolledToBottom, unreadMessages, registerOverlay, overlayPaddingBottom,
    onWheelCapture, onKeyDownCapture, onScroll, jumpToLatest, jumpToStep,
  }
}
