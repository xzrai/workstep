import { followConversationBottom, disposeConversationFollow } from '../utils/smoothConversationFollow'
import Icon from './Icon'
import ConversationLayout from './ConversationLayout'
import ConversationHistory from './ConversationHistory'
import { SkinExtensionSlot } from './SkinExtensions'
import { useSkinActions } from '../skins/actions'
import type { MessageEventsLoader } from '../utils/messageFileChanges'
import ChatComposerResizeHandle from './ChatComposerResizeHandle'
import { useGatewayProjectPermissions } from '../hooks/useGatewayProjectPermissions'
import { runtimeStamp, timeRuntimeMark } from '../utils/runtimeDiagnostics'
import { HISTORY_PRELOAD_SCREENS, useInitialHistoryBatches } from '../hooks/useInitialHistoryBatches'
import { useCompactLayout } from '../hooks/useCompactLayout'
import { useChatComposerResize } from '../hooks/useChatComposerResize'
import { useAssistantPendingInserts } from '../hooks/useAssistantPendingInserts'
import {
  ComposerOverlayHostContext,
  useComposerOverlayClearance,
} from '../hooks/useComposerOverlayClearance'
import { Fragment, memo, useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type HTMLAttributes, type RefObject } from 'react'
import MobileSheet from './MobileSheet'
import type { A2uiClientAction } from '@a2ui/web_core/v0_9'

import type { AssistantChatMessage } from '../stores/assistantStore'
import { taskApi, type ActionRun, type EngineInputItem } from '../api/client'
import { a2uiActionMessageParams, stripA2uiBlocks } from '../utils/a2ui'
import { formatConversationDateTime } from '../utils/datetime'
import {
  isAutoShrinkClamp,
  isNearConversationBottom,
  conversationBottomScrollTop,
  observeContentResize,
  shouldPauseConversationFollow,
} from '../utils/conversationScroll'
import Button from './Button'
import ChatInput, {
  type ChatContextUsage,
  type ChatEngineQuota,
  type ChatInputEnhance,
  type ChatInputMentions,
  type ChatInputEngineConfig,
  type ChatInputPermission,
  type ChatInputResetStep,
  type ChatInputPlan,
  type ChatInputRoleBinding,
  type ChatInputWorkflowSkill,
} from './ChatInput'
import ChatMessageBubble from './ChatMessageBubble'
import { ChatResponseReviewRow, type ChatResponseReviewControl } from './ChatResponseReview'
import AssistantThinkingMessage from './AssistantThinkingMessage'
import ConversationNewMessagesButton from './ConversationNewMessagesButton'
import MessageMetaBar from './MessageMetaBar'
import PromptViewerDialog from './PromptViewerDialog'
import MessageResponseFooter, { usageFromEvents } from './MessageResponseFooter'
import MarqueeText from './MarqueeText'
import { useUserSettingsStore } from '../stores/userSettingsStore'
import { shouldShowAssistantThinking } from '../utils/assistantThinking'
import { displayUserDetail, displayUserSender } from '../utils/actorDisplay'
import { useI18n } from '../i18n'
import { isBudgetExhaustedError, resolveMessageError } from '../pages/taskDetailChat'
import QuickPromptButton from './QuickPromptButton'
import QuickPromptOverflow from './QuickPromptOverflow'
import ComposerQuickActionsButton from './ComposerQuickActionsButton'
import './AssistantActionBar.css'
import { ActionConversationMessage } from './TaskActionShortcuts'
import { actionConversationScrollKey, mergeActionMessages } from '../utils/actionConversation'

export interface AssistantChatCopy {
  emptyIntro: string
  thinking: string
  me: string
  meInitials: string
  agent: string
  agentInitials: ReactNode
  tag?: string
  userTagTitle?: string
  placeholder: string
  fullPrompt: string
  closePrompt: string
}

export interface AssistantQuickPrompt {
  label: string
  prompt: string
  content?: string
  id?: string
  kind?: 'prompt' | 'display' | 'action'
  disabled?: boolean
}

export interface AssistantChatPanelProps {
  connectorsEnabled?: boolean
  projectId: string
  visibilityPermission?: string
  /** Stable WorkStep conversation id shown in message metadata. */
  sessionId?: string | null
  title: string
  onTitleDoubleClick?: () => void
  hideHeader?: boolean
  hideHeaderStatus?: boolean
  welcome?: boolean
  messages: AssistantChatMessage[]
  running: boolean
  composerRunning?: boolean
  stopping: boolean
  input: string
  sendError?: string
  copy: AssistantChatCopy
  locale: string
  config: ChatInputEngineConfig
  permission?: ChatInputPermission
  resetStep?: ChatInputResetStep
  enhance?: ChatInputEnhance
  context?: ChatContextUsage | null
  quota?: ChatEngineQuota | null
  quotaActive?: boolean
  onRefreshQuota?: () => void
  quotaRefreshing?: boolean
  plan?: ChatInputPlan
  responseReview?: ChatResponseReviewControl
  goal?: ChatInputPlan
  availableCommands?: EngineInputItem[]
  attachmentPrefix: string
  onInputChange: (value: string) => void
  onSend: (content?: string, facePersonIds?:string[], recentFaces?:boolean) => void
  onSendContent: (content: string, pendingInsertIds: string[]) => Promise<boolean>
  onStop?: () => void
  /** Allow messages to be inserted into the active engine turn. */
  supportsLiveInsert?: boolean
  allowSendWhileRunning?: boolean
  /** Keep drafts editable while the owning workspace cannot accept a turn. */
  composerDisabled?: boolean
  onAttachmentError?: (message: string) => void
  onClose?: () => void
  onA2uiAction?: (action: A2uiClientAction) => void
  headerDrag?: Pick<HTMLAttributes<HTMLDivElement>, 'draggable' | 'onDragStart' | 'onDragEnd' | 'onPointerDownCapture'>
  headerTitle?: ReactNode
  headerContext?: ReactNode
  /** A peer view shares the conversation space while preserving message scroll state. */
  alternateHistory?: ReactNode
  historyPanel?: { id: string; labelledBy: string }
  historyAside?: ReactNode
  historyLayout?: 'task'
  renderHistoryMessage?: (message: AssistantChatMessage, actions: {
    onViewPrompt: (prompt: string) => void
    onSendToInput: (content: string) => void
  }) => ReactNode
  inputMentions?: ChatInputMentions
  composerInputRef?: RefObject<HTMLTextAreaElement | null>
  memberDrafts?: boolean
  textOnly?: boolean
  readOnly?: boolean
  headerActions?: ReactNode
  /** Assistant-specific controls rendered in the button row above the composer. */
  composerActions?: ReactNode
  /** Floating content anchored immediately above the composer. */
  composerOverlay?: ReactNode
  composerStatus?: ReactNode
  /** Recipient or step selection below the shortcut row. */
  composerTargets?: ReactNode
  roleBinding?: ChatInputRoleBinding
  workflowSkill?: ChatInputWorkflowSkill
  afterMessages?: ReactNode
  actionRuns?: ActionRun[]
  onStopAction?: (runId: string) => void
  scrollKey?: string | number
  /** Whether the first history request for this conversation has completed. */
  historyReady?: boolean
  quickPrompts?: AssistantQuickPrompt[]
  quickPromptsLabel?: string
  onQuickPromptSelect?: (prompt: string) => void
  onQuickPromptItemSelect?: (item: AssistantQuickPrompt) => void
  /** Store 累积的 A2UI 载荷（messageId → payload[]），随消息渲染。 */
  a2uiMessages?: Record<string, Record<string, unknown>[]>
  /** 用户消息上方是否显示身份标签（默认隐藏；仅任务详情对话与分享页显示）。 */
  showUserTag?: boolean
  /** Load one persisted message's JSONL process timeline on demand. */
  onLoadMessageEvents?: MessageEventsLoader
  /** Fetch older messages; capture the scroll position immediately before prepending. */
  onLoadOlderHistory?: (beforePrepend?: () => void) => Promise<void>
  /** Optional message-level fork action, shown on completed assistant replies. */
  renderMessageActions?: (messageId: string) => ReactNode
  /** Assistant-specific content displayed above each reply footer. */
  renderMessageContent?: (message: AssistantChatMessage, canEdit: boolean) => ReactNode
  onForkMessage?: (messageId: string, preferSmart?: boolean) => void
}

interface MessageItemProps {
  visibilityPermission: string
  message: AssistantChatMessage
  copy: AssistantChatCopy
  deviceId: string
  userName: string
  locale: string
  showUserTag: boolean
  readOnly?: boolean
  projectId: string
  sessionId?: string | null
  a2uiEntry?: Record<string, unknown>[]
  respondInteraction: (
    interactionId: string,
    response: Record<string, unknown>,
  ) => Promise<void>
  onViewPrompt: (value: string | null) => void
  onLoadMessageEvents?: MessageEventsLoader
  renderMessageActions?: (messageId: string) => ReactNode
  /** Assistant-specific content displayed above each reply footer. */
  renderMessageContent?: (message: AssistantChatMessage, canEdit: boolean) => ReactNode
  onForkMessage?: (messageId: string, preferSmart?: boolean) => void
  onSendToInput: (content: string) => void
  onAsyncQuestionSubmit: (content: string) => Promise<boolean>
  canResumeQuestion: boolean
  canRestartReview: boolean
  onA2uiAction?: (action: A2uiClientAction) => void
}

/**
 * 单条消息行（memo 化）。流式输出时每个 token 都会重建 messages 数组，但只有
 * 最后一条消息的对象引用在变；历史气泡靠 memo 整体跳过重渲染（含 markdown
 * 重新解析与 ProcessTrace 时间线），否则长对话会让主线程每个 token 卡一次，
 * 侧栏点击/页面切换都要排队。
 *
 * 注意：所有 props 必须引用稳定 —— copy 由调用方 useMemo，回调由 useCallback，
 * 否则 memo 失效（功能不受影响，只是回到全量重渲染）。
 */
const MessageItem = memo(function MessageItem({
  message, copy, deviceId, userName, locale, showUserTag, projectId, sessionId, visibilityPermission, readOnly,
  a2uiEntry, respondInteraction, onViewPrompt, onLoadMessageEvents,
  renderMessageActions, renderMessageContent, onForkMessage, onSendToInput, onAsyncQuestionSubmit, canResumeQuestion, canRestartReview, onA2uiAction,
}: MessageItemProps) {
  const { t } = useI18n()
  const { can } = useGatewayProjectPermissions(projectId)
  const canEdit = !readOnly && can(visibilityPermission)
  const ownUserMessage = !message.author_device_id || message.author_device_id === deviceId
  const userSender = displayUserSender(
    message.author_name, userName, copy.me, t('aiFlow.historicalUser'),
  )
  if (message.response_review?.kind === 'review') {
    return <ChatResponseReviewRow message={message} projectId={projectId} sessionId={sessionId} onViewPrompt={onViewPrompt}
      canRestart={canEdit && canRestartReview} onLoadMessageEvents={onLoadMessageEvents}/>
  }
  const revision = message.response_review?.kind === 'revision'
  // 错误文案在气泡和恢复操作卡之间共用同一份解析结果，避免两处判定不一致。
  const resolvedError = message.role === 'assistant'
    ? (message.response_review?.error || message.error || resolveMessageError(message.events)
      || (revision && message.status === 'error' ? t('chatResponseReview.revisionFailed') : undefined))
    : undefined
  // 只读/无权限时输入框根本不渲染，预填「继续」没有落点，这里一并隐藏。
  const budgetExhausted = canEdit && isBudgetExhaustedError(resolvedError)
  return (
    <ChatMessageBubble
      rootProps={{'data-message-id':message.id,tabIndex:-1}}
      animatedAvatar
      role={message.role}
      sender={message.role === 'user' ? userSender : copy.agent}
      senderTitle={
        message.role === 'user'
          ? displayUserDetail(
              message.author_name, message.author_device_name,
              t('aiFlow.historicalUser'), message.author_username,
            )
          : undefined
      }
      initials={message.role === 'user' ? (ownUserMessage ? copy.meInitials : userSender.slice(0, 2)) : copy.agentInitials}
      color={message.role === 'user' ? 'var(--accent)' : 'var(--ai-assistant)'}
      content={message.content}
      events={message.events}
      eventDetail={message.event_detail}
      onLoadEventDetails={onLoadMessageEvents ? query => onLoadMessageEvents(message.id, query) : undefined}
      interactionsEnabled={canEdit && message.status === 'running'}
      onInterruptedQuestionSubmit={canEdit && canResumeQuestion ? onAsyncQuestionSubmit : undefined}
      a2uiMessages={a2uiEntry}
      onInteractionRespond={canEdit ? respondInteraction : undefined}
      streaming={message.status === 'running'}
      status={message.status === 'stopped' ? 'stopped' : message.status === 'error' ? 'failed' : undefined}
      projectId={projectId}
      error={resolvedError}
      errorActions={budgetExhausted ? (
        <div className="chat-message-budget-exhausted">
          <span className="chat-message-budget-exhausted-hint">
            {t('taskDetail.budgetExhaustedHint')}
          </span>
          <div>
            <Button
              size="sm"
              onClick={() => onSendToInput(t('taskDetail.budgetExhaustedContinuePrompt'))}
            >
              {t('taskDetail.budgetExhaustedContinue')}
            </Button>
          </div>
        </div>
      ) : undefined}
      showLoading={message.role === 'assistant' && message.status === 'running'}
      header={message.role === 'user' ? (
        <>
          {showUserTag && copy.tag && (
            <span
              title={copy.userTagTitle}
              style={{
                padding: '1px 6px', borderRadius: 999, fontSize: 'calc(11px * var(--font-scale))',
                border: '1px solid var(--border-soft)',
                background: 'rgba(124,58,237,0.08)', color: 'var(--ai-assistant)',
              }}
            >{copy.tag}</span>
          )}
          {userSender !== copy.me && (
            <MarqueeText text={userSender} className="user-sender-marquee" />
          )}
          {formatConversationDateTime(message.created_at, Date.now(), locale)}
        </>
      ) : (
        <MessageMetaBar
          createdAt={message.created_at}
          endedAt={message.ended_at}
          sessionId={sessionId}
          messageId={message.id}
          running={message.status === 'running'}
          status={message.status === 'stopped' ? 'stopped' : message.status === 'error' ? 'failed' : undefined}
          events={message.events}
          eventSummary={message.event_summary}
          eventDetail={message.event_detail}
          onLoadEventDetails={onLoadMessageEvents
            ? preview => onLoadMessageEvents(message.id, undefined, preview)
            : undefined}
          prompt={message.prompt}
          onViewPrompt={onViewPrompt}
          projectId={projectId}
        />
      )}
      footer={
        // 无正文、失败或停止的助手回复也保留元信息与分叉操作。
        message.role === 'assistant' ? (
          <>
            {renderMessageContent?.(message, canEdit)}
            <MessageResponseFooter
              projectId={projectId}
              content={stripA2uiBlocks(message.content)}
              usage={usageFromEvents(message.events ?? [])}
              events={message.events ?? []}
              eventSummary={message.event_summary}
              engine={message.engine}
              model={message.model}
              orchestration={message.orchestration}
              showDefaultModel={!message.response_review}
              startedAt={message.created_at}
              running={message.status === 'running'}
              stopped={message.status === 'stopped'}
              onFork={message.status !== 'running' && onForkMessage
                ? () => onForkMessage(message.id, message.status === 'error')
                : undefined}
              actions={message.status !== 'running' && canEdit ? renderMessageActions?.(message.id) : undefined}
            />
          </>
        ) : undefined
      }
      onSendToInput={canEdit ? onSendToInput : undefined}
      onAsyncQuestionSubmit={canEdit ? onAsyncQuestionSubmit : undefined}
      onA2uiAction={canEdit ? onA2uiAction : undefined}
    />
  )
})

/** Shared visual shell for session-scoped assistant chats. */
export default function AssistantChatPanel({
  connectorsEnabled = false, projectId, visibilityPermission = 'session.chat', sessionId, title, onTitleDoubleClick, hideHeader = false, hideHeaderStatus = false, welcome = false, messages, running, composerRunning = running, stopping, input, sendError, copy,
  locale, config, permission, resetStep, enhance, context, quota, quotaActive, onRefreshQuota, quotaRefreshing, plan, responseReview, goal, availableCommands, attachmentPrefix, onInputChange, onSend, onSendContent, onStop, onAttachmentError, onClose,
  onA2uiAction, headerDrag, headerTitle, headerContext, headerActions, composerActions, composerStatus, composerTargets, composerOverlay, roleBinding, workflowSkill, afterMessages, actionRuns, onStopAction, scrollKey, quickPrompts, quickPromptsLabel,
  onQuickPromptSelect, onQuickPromptItemSelect, a2uiMessages, showUserTag = false, historyReady = true,
  onLoadMessageEvents, onLoadOlderHistory, renderMessageActions, renderMessageContent, onForkMessage, supportsLiveInsert = false, allowSendWhileRunning = false, composerDisabled = false,
  alternateHistory, historyPanel, historyAside, historyLayout, renderHistoryMessage, inputMentions, composerInputRef, memberDrafts = false, textOnly = false, readOnly = false,
}: AssistantChatPanelProps) {
  const renderStart = runtimeStamp()
  const taskHistory = historyLayout === 'task'
  const historyBottomInset = taskHistory ? 1 : 5
  const deviceId = useUserSettingsStore((state) => state.deviceId)
  const userName = useUserSettingsStore((state) => state.userName)
  const { t } = useI18n()
  const { can } = useGatewayProjectPermissions(projectId)
  const canEdit = !readOnly && can(visibilityPermission)
  quickPrompts = quickPrompts?.filter(item => item.kind !== 'action' || can('action.run'))
  const engineMessages = messages.filter((message) => message.engine !== 'action')
  const { panel: pendingPanel, error: pendingError, queueEnabled, queueCurrentInput } = useAssistantPendingInserts({
    projectId, sessionId: memberDrafts ? undefined : sessionId,
    messages: memberDrafts ? [] : messages, input, onInputChange, onSendContent, supportsLiveInsert,
  })

  const effectiveAllowSendWhileRunning = Boolean(allowSendWhileRunning || queueEnabled)
  const compactLayout = useCompactLayout()
  const [quickPromptsOpen, setQuickPromptsOpen] = useState(false)
  const [viewingPrompt, setViewingPrompt] = useState<string | null>(null)
  const [awaitingReply, setAwaitingReply] = useState(false)
  const [hasUnreadMessages, setHasUnreadMessages] = useState(false)
  const [scrolledToBottom, setScrolledToBottom] = useState(true)
  const listRef = useRef<HTMLDivElement>(null)
  const contentRef = useRef<HTMLDivElement>(null)
  const localInputRef = useRef<HTMLTextAreaElement>(null)
  const inputRef = composerInputRef ?? localInputRef
  const followRef = useRef(true)
  const lastProgrammaticScrollTopRef = useRef(0)
  const lastScrollTopRef = useRef(0)
  const lastScrollHeightRef = useRef(0)
  const prependHeightRef = useRef<number | null>(null)
  const prependedRef = useRef(false)
  const previousScopeRef = useRef({ projectId, sessionId })
  const hasPositionedMessagesRef = useRef(false)
  const wasHistoryVisibleRef = useRef(false)
  const historyVisible = !alternateHistory
  const liveContentRef = useRef(false)
  liveContentRef.current = running || Boolean(actionRuns?.some(run => ['preparing', 'running', 'stopping'].includes(run.status)))
  const {
    rootRef, composerRef, composerInnerRef, height: composerHeight, position: composerPosition, horizontal: composerHorizontal, composerStyle,
    startResize: startComposerResize, resetHeight: resetComposerHeight,
    handleResizeKey: handleComposerResizeKey,
  } = useChatComposerResize()
  const lastContent = messages.at(-1)?.content ?? ''
  const lastEventsCount = messages.at(-1)?.events?.length ?? 0
  const actionScrollKey = actionConversationScrollKey(actionRuns)
  // 输入区上方的悬浮面板（如「待插入消息」）会遮住会话底部：
  // 留白与跟随钉底走共用 hook，面板经插槽透传也能自行注册。
  const { registerOverlay, overlayPaddingBottom } = useComposerOverlayClearance({
    scrollRef: listRef,
    followRef,
    programmaticRef: lastProgrammaticScrollTopRef,
    scrollHeightRef: lastScrollHeightRef,
  })
  const showThinkingReply = shouldShowAssistantThinking(
    awaitingReply || running,
    engineMessages,
  )
  const respondInteraction = useCallback(async (
    interactionId: string,
    response: Record<string, unknown>,
  ) => {
    await taskApi.respondInteraction(interactionId, response, projectId)
  }, [projectId])
  // MessageItem 是 memo 化的：这里的回调必须引用稳定，否则每个 token 都会击穿 memo。
  const handleSendToInput = useCallback((content: string) => {
    onInputChange(content)
    requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }))
  }, [onInputChange, inputRef])
  const handleAsyncQuestionSubmit = useCallback((content: string) => (
    onSendContent(content, [])
  ), [onSendContent])
  const handleA2uiAction = useCallback((action: A2uiClientAction) => {
    if (onA2uiAction) {
      onA2uiAction(action)
      return
    }
    void onSendContent(t('taskDetail.a2uiActionMessage', a2uiActionMessageParams(action)), [])
      .catch((reason) => onAttachmentError?.(
        reason instanceof Error ? reason.message : t('chatSession.sendFailed'),
      ))
  }, [onA2uiAction, onSendContent, onAttachmentError, t])

  const conversationMessages = actionRuns
    ? mergeActionMessages(
      messages,
      actionRuns,
      (message) => message.engine === 'action',
      (run, role): AssistantChatMessage => ({
        id: role === 'user' ? run.user_message_id : run.reply_message_id,
        role,
        engine: 'action',
        content: role === 'user' ? t('actionShortcuts.runTitle', { title: run.title }) : run.output,
        status: role === 'user' ? 'succeeded' : ['preparing', 'running', 'stopping'].includes(run.status) ? 'running' : run.status === 'succeeded' ? 'succeeded' : run.status === 'stopped' ? 'stopped' : 'error',
        created_at: run.started_at,
        ended_at: role === 'assistant' ? run.ended_at || undefined : run.started_at,
      }),
    )
    : messages

  const batchedHistory = compactLayout && Boolean(onLoadOlderHistory) && !renderHistoryMessage
  const historyScope = batchedHistory && conversationMessages.length ? JSON.stringify([projectId, sessionId]) : ''
  const hiddenRows = useInitialHistoryBatches(historyScope, conversationMessages, listRef, prependHeightRef)

  useLayoutEffect(() => {
    const list = listRef.current
    const previousHeight = prependHeightRef.current
    if (!list || previousHeight === null) return
    const start = runtimeStamp()
    const height = list.scrollHeight
    const target = followRef.current ? conversationBottomScrollTop(height, list.clientHeight)
      : list.scrollTop + height - previousHeight
    list.scrollTop = target
    lastProgrammaticScrollTopRef.current = target
    lastScrollTopRef.current = target
    lastScrollHeightRef.current = height
    prependHeightRef.current = null
    prependedRef.current = true
    timeRuntimeMark('chat-history-position', start)
  }, [messages, hiddenRows])

  useLayoutEffect(() => {
    followRef.current = true
    setHasUnreadMessages(false)
  }, [scrollKey])

  useLayoutEffect(() => {
    const previousScope = previousScopeRef.current
    const scopeChanged = previousScope.projectId !== projectId || previousScope.sessionId !== sessionId
    if (scopeChanged) {
      previousScopeRef.current = { projectId, sessionId }
      hasPositionedMessagesRef.current = false
      followRef.current = true
    }
    const historyOpened = historyVisible && !wasHistoryVisibleRef.current
    wasHistoryVisibleRef.current = historyVisible
    if (prependedRef.current) {
      prependedRef.current = false
      return
    }
    if (!historyVisible) return
    const list = listRef.current
    const firstMessages = messages.length > 0 && !hasPositionedMessagesRef.current
    if (firstMessages && historyReady) hasPositionedMessagesRef.current = true
    if (!followRef.current) {
      if (list) lastScrollHeightRef.current = list.scrollHeight
      setHasUnreadMessages(true)
      return
    }
    if (!list) return
    const initialPosition = scopeChanged || historyOpened || firstMessages
    if (initialPosition && messages.length) timeRuntimeMark('chat-history-first-layout', renderStart)
    const start = initialPosition ? runtimeStamp() : undefined
    if (initialPosition) {
      const height = list.scrollHeight
      lastScrollHeightRef.current = height
      followConversationBottom(list, lastProgrammaticScrollTopRef, followRef, true, conversationBottomScrollTop(height, list.clientHeight))
      lastScrollTopRef.current = list.scrollTop
      timeRuntimeMark('chat-history-position', start)
    } else {
      followConversationBottom(list, lastProgrammaticScrollTopRef, followRef)
    }
    setScrolledToBottom(true)
    setHasUnreadMessages(false)
  }, [hiddenRows, historyVisible, historyReady, projectId, sessionId, messages.length, lastContent, lastEventsCount, scrollKey, a2uiMessages, actionScrollKey])

  useEffect(() => {
    if (memberDrafts || engineMessages.at(-1)?.role === 'assistant' || sendError) {
      setAwaitingReply(false)
    }
  }, [messages, sendError, memberDrafts])

  // 图片/媒体异步加载会撑高内容且不触发上面的跟随 effect，
  // 跟随中时在 capture 阶段监听 load 重新钉底。
  useEffect(() => {
    const list = listRef.current
    if (!list) return
    const onMediaLoad = () => {
      if (list.hidden || !followRef.current) return
      const height = list.scrollHeight
      lastScrollHeightRef.current = height
      followConversationBottom(list, lastProgrammaticScrollTopRef, followRef, true, conversationBottomScrollTop(height, list.clientHeight))
      lastScrollTopRef.current = list.scrollTop
    }
    list.addEventListener('load', onMediaLoad, true)
    return () => { list.removeEventListener('load', onMediaLoad, true); disposeConversationFollow(list) }
  }, [])

  // 展开、折叠思考块 / 过程追踪等只改变内容高度，不会触发上面的消息数据
  // effect；用 ResizeObserver 监测内容高度变化，跟随中时重新钉底，
  // 避免运行中展开块后用户被顶出底部且无法滚回。
  useLayoutEffect(() => {
    return observeContentResize({
      containerRef: listRef,
      contentRef,
      onResize: ({ height, viewportHeight, viewportChanged }) => {
        const list = listRef.current
        if (!list || list.hidden || !followRef.current) return
        lastScrollHeightRef.current = height
        const immediate = viewportChanged || !liveContentRef.current
        followConversationBottom(list, lastProgrammaticScrollTopRef, followRef, immediate, Math.max(0, height - viewportHeight))
        if (immediate) lastScrollTopRef.current = list.scrollTop
        setScrolledToBottom(true)
      },
    })
  }, [])

  const sendFromComposer = (content?: string, facePersonIds?:string[], recentFaces?:boolean) => {
    if (!(content ?? input).trim() || !canEdit || (running && !effectiveAllowSendWhileRunning)) return
    followRef.current = true
    setHasUnreadMessages(false)
    if (running && queueEnabled && !facePersonIds?.length) void queueCurrentInput(content)
    else { if (!memberDrafts) setAwaitingReply(true); onSend(content,facePersonIds,recentFaces) }
  }
  useSkinActions({
    'input.set': { enabled: () => canEdit, run: args => { onInputChange(String(args?.text ?? '')); inputRef.current?.focus() } },
    'chat.send': { enabled: () => canEdit && !!input.trim() && (!running || effectiveAllowSendWhileRunning), run: () => sendFromComposer() },
    'chat.stop': { enabled: () => canEdit && running && !!onStop && !stopping, run: () => onStop?.() },
    'action.run': { enabled: () => can('action.run') && !!onQuickPromptItemSelect, run: args => {
      const item = quickPrompts?.find(item => item.kind === 'action' && item.id === args?.id && !item.disabled)
      if (!item) throw new Error('Quick actions unavailable')
      onQuickPromptItemSelect?.(item)
    } },
  }, { projectId, sessionId: sessionId ?? undefined, readOnly: !canEdit })
  return (
    <div className="assistant-chat-panel" ref={rootRef} data-ui="conversation">
      {!hideHeader && <div className="assistant-chat-header" data-ui="chat-header" {...headerDrag}>
        <div className="assistant-chat-header-title" title={title} onDoubleClick={onTitleDoubleClick}>{headerTitle || title}</div>
        {running && !hideHeaderStatus && (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 'calc(11px * var(--font-scale))', color: 'var(--meta)' }}>
            <span className="task-status-spinner" aria-hidden="true" /> {copy.thinking}
          </span>
        )}
        <div style={{ flex: 1 }} />
        {headerActions}
        {onClose && <Button variant="icon" aria-label={copy.closePrompt} onClick={onClose}>✕</Button>}
      </div>}

      <SkinExtensionSlot name="chat-header" />
      {headerContext}
      <ConversationLayout position={composerPosition} editable={canEdit} aside={historyAside}>

      {/* 输入区上方的悬浮面板（如「待插入消息」）会遮住会话底部：
          由包裹层留出「面板高度 + 10px」，滚动容器随之整体变矮。 */}
      <div className={taskHistory ? 'task-chat-history-wrapper' : `chat-history-wrapper${scrolledToBottom ? ' is-at-bottom' : ''}`} data-ui="messages" style={{ paddingBottom: composerPosition === 'bottom' ? overlayPaddingBottom(historyBottomInset) : historyBottomInset }}>
        {alternateHistory}
        <ConversationHistory
          id={historyPanel?.id}
          role={historyPanel ? 'tabpanel' : undefined}
          aria-labelledby={historyPanel?.labelledBy} hidden={Boolean(alternateHistory)}
          className={`${taskHistory ? 'task-chat-history-scroll' : 'chat-history-scroll--assistant'}${onLoadOlderHistory ? ' chat-history-scroll--paged' : ''}`}
          scrollRef={listRef} contentRef={contentRef} contentClassName={taskHistory ? 'task-conversation-content' : 'chat-history-content--assistant'}
          onWheelCapture={(event) => {
            if (shouldPauseConversationFollow({ type: 'wheel', deltaY: event.deltaY })) {
              followRef.current = false
            }
          }}
          onKeyDownCapture={(event) => {
            if (shouldPauseConversationFollow({ type: 'key', key: event.key })) {
              followRef.current = false
            }
          }}
          onScroll={(event) => {
            const list = event.currentTarget
            const nearBottom = isNearConversationBottom(
              list.scrollHeight,
              list.scrollTop,
              list.clientHeight,
            )
            // 编程滚动（跟随钉底）会触发 scroll 回显；此时内容可能又长高，
            // nearBottom 会误判为 false。只有位置偏离编程目标才算用户滚动。
            const programmaticEcho = Math.abs(
              list.scrollTop - lastProgrammaticScrollTopRef.current,
            ) <= 1
            // 内容变矮（思考块折叠等）时浏览器自动把 scrollTop 钳制到新的底部，
            // 同样触发 scroll 事件；不能把它误判为用户上滚而取消跟随。
            const autoShrinkClamp = isAutoShrinkClamp({
              scrollTop: list.scrollTop,
              prevScrollTop: lastScrollTopRef.current,
              scrollHeight: list.scrollHeight,
              prevScrollHeight: lastScrollHeightRef.current,
              clientHeight: list.clientHeight,
            })
            if (!programmaticEcho) {
              // 用户向上滚动（scrollTop 减小）立即取消跟随：
              // 流式输出期间内容持续增长，等滚出阈值就永远滚不动。
              if (list.scrollTop < lastScrollTopRef.current) {
                if (autoShrinkClamp) {
                  // 自动钳制落底：同步基准值，后续回显仍按程序滚动识别。
                  lastProgrammaticScrollTopRef.current = list.scrollTop
                } else if (
                  // 内容变高（展开折叠项 / 思考块等）时浏览器的 scroll anchoring
                  // 可能做微小的向上锚定调整，不应误判为用户主动上滚而取消跟随。
                  list.scrollHeight > lastScrollHeightRef.current &&
                  lastScrollTopRef.current - list.scrollTop <= 2
                ) {
                  // 忽略内容变高时的微小锚定调整，保持跟随状态。
                } else {
                  followRef.current = false
                }
              }
            }
            // 接近底部时恢复跟随：必须放在 programmaticEcho 判断之外。
            // 展开折叠项导致内容高度变化后，用户向下滚回底部时，scrollTop
            // 可能恰好等于上一次程序钉底的位置（programmaticEcho=true），
            // 若在此分支内判断会被跳过，导致跟随永远无法恢复、自动滚动失效。
            if (list.scrollTop >= lastScrollTopRef.current && nearBottom) {
              if (!followRef.current) {
                followRef.current = true
                setHasUnreadMessages(false)
              }
            }
            const scrollingUp = !programmaticEcho && list.scrollTop < lastScrollTopRef.current
            setScrolledToBottom(nearBottom)
            lastScrollTopRef.current = list.scrollTop
            lastScrollHeightRef.current = list.scrollHeight
            // Start mobile history requests early, only while browsing upward.
            const historyThreshold = compactLayout ? list.clientHeight * HISTORY_PRELOAD_SCREENS : 40
            if (!hiddenRows && list.scrollTop <= historyThreshold && (!compactLayout || scrollingUp) && onLoadOlderHistory) {
              void onLoadOlderHistory(() => {
                followRef.current = false
                prependHeightRef.current = list.scrollHeight
              })
            }
          }}
        >
          {conversationMessages.length === 0 && copy.emptyIntro && !(welcome && running) && (
            <div className={welcome ? 'chat-session-welcome' : 'assistant-empty-intro'}>
              {welcome && <span className="chat-session-welcome-icon" aria-hidden="true"><Icon name="bot" size={40} /></span>}
              {welcome ? <h2>{copy.emptyIntro}</h2> : copy.emptyIntro}
            </div>
          )}
          {(hiddenRows ? conversationMessages.slice(hiddenRows) : conversationMessages).map((message) => message.engine === 'action' ? (
            <ActionConversationMessage
              key={message.id}
              message={message}
              run={(message as AssistantChatMessage & { actionRun?: ActionRun }).actionRun}
              onStop={can('action.run') ? onStopAction : undefined}
            />
          ) : renderHistoryMessage ? (
            <Fragment key={message.id}>{renderHistoryMessage(message, { onViewPrompt: setViewingPrompt, onSendToInput: handleSendToInput })}</Fragment>
          ) : (
            <MessageItem
              visibilityPermission={visibilityPermission}
              key={message.id}
              message={message}
              copy={copy}
              deviceId={deviceId}
              userName={userName}
              locale={locale}
              showUserTag={showUserTag}
              readOnly={readOnly}
              projectId={projectId}
              sessionId={sessionId}
              a2uiEntry={a2uiMessages?.[message.id]}
              respondInteraction={respondInteraction}
              onViewPrompt={setViewingPrompt}
              onLoadMessageEvents={onLoadMessageEvents}
              renderMessageActions={renderMessageActions}
              renderMessageContent={renderMessageContent}
              onForkMessage={canEdit && can('session.create') ? onForkMessage : undefined}
              onSendToInput={handleSendToInput}
              onAsyncQuestionSubmit={handleAsyncQuestionSubmit}
              canResumeQuestion={!running && message.status === 'stopped' && message.id === engineMessages.at(-1)?.id}
              canRestartReview={!running && Boolean(responseReview?.enabled) && message.id === engineMessages.at(-1)?.id}
              onA2uiAction={canEdit ? handleA2uiAction : undefined}
            />
          ))}
          {showThinkingReply && !renderHistoryMessage && (
            <AssistantThinkingMessage
              animatedAvatar
              sender={copy.agent}
              initials={copy.agentInitials}
              startedAt={engineMessages.at(-1)?.created_at}
              footer={config.engine || config.defaultEngine || config.model ? (
                <MessageResponseFooter
                  projectId={projectId}
                  content=""
                  engine={config.engine || config.defaultEngine || null}
                  model={config.model || null}
                  running
                />
              ) : undefined}
            />
          )}
          {afterMessages}
        </ConversationHistory>
        <ConversationNewMessagesButton
          visible={!alternateHistory && !scrolledToBottom}
          hasNewMessages={hasUnreadMessages}
          label={t('taskDetail.newMessages')}
          ariaLabel={t('taskDetail.viewNewMessagesAria')}
          onClick={() => {
            followRef.current = true
            setHasUnreadMessages(false)
            const list = listRef.current
            if (!list) return
            const target = conversationBottomScrollTop(list.scrollHeight, list.clientHeight)
            lastProgrammaticScrollTopRef.current = target
            followConversationBottom(list, lastProgrammaticScrollTopRef, followRef)
          }}
        />
      </div>

      {(sendError || pendingError) && <div className="assistant-chat-error">{sendError || pendingError}</div>}
      {!canEdit && can('action.run') && quickPrompts?.some(item => item.kind === 'action') && <div className="assistant-action-only-bar" role="group" aria-label={quickPromptsLabel}>
        {quickPrompts.filter(item => item.kind === 'action').map(item => <QuickPromptButton key={item.id || item.label}
          label={item.label} prompt={item.id || ''} disabled={item.disabled}
          onSelect={() => { if (can('action.run')) onQuickPromptItemSelect?.(item) }} />)}
      </div>}
      {canEdit && <>
      <ChatComposerResizeHandle horizontal={composerHorizontal} startResize={startComposerResize} resetHeight={resetComposerHeight} handleResizeKey={handleComposerResizeKey} />

      <div
        ref={composerRef}
        className="chat-composer-outer"
        data-ui="composer" style={composerStyle}
      >
        <ComposerOverlayHostContext.Provider value={registerOverlay}>
          {pendingPanel}
          {composerOverlay}
        </ComposerOverlayHostContext.Provider>
        <div
          ref={composerInnerRef}
          className={`${taskHistory ? 'task-detail-composer' : 'chat-composer-inner'}${!compactLayout && composerHeight !== null ? ' is-resized' : ''}${compactLayout ? ' is-compact' : ''}`}
        >
          {composerStatus}
          {(composerActions || (quickPrompts && quickPrompts.length > 0)) && !compactLayout && (
              <QuickPromptOverflow label={quickPromptsLabel} prefix={composerActions}
                items={(quickPrompts || []).map((item) => (
                  <QuickPromptButton
                    key={item.id || item.label}
                    disabled={item.disabled}
                    label={item.label}
                    prompt={item.kind === 'action' ? item.id || '' : item.prompt}
                    displayOnly={item.kind === 'display'}
                    displayContent={item.content}
                    onSelect={(prompt) => {
                      if (onQuickPromptItemSelect) onQuickPromptItemSelect(item)
                      else onQuickPromptSelect?.(prompt)
                      if (item.kind !== 'action') requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }))
                    }}
                  />
                ))}
              />
            )}
          {composerTargets}
          <SkinExtensionSlot name="composer-before" />
          <ChatInput
            connectorsEnabled={connectorsEnabled && can('session.config')}
            roleBinding={roleBinding}
            projectId={projectId}
            sessionId={sessionId}
            availableCommands={availableCommands}
            quotaActive={quotaActive}
            inputRef={inputRef}
            value={input}
            onChange={onInputChange}
            onSend={sendFromComposer}
            onStop={onStop}
            disabled={composerDisabled}
            running={composerRunning}
            allowSendWhileRunning={effectiveAllowSendWhileRunning}
            stopping={stopping}
            placeholder={copy.placeholder}
            imageAttach={textOnly ? undefined : { projectId, prefix: attachmentPrefix, onError: onAttachmentError }}
            mentions={inputMentions}
            config={can(visibilityPermission === 'session.chat' ? 'session.config' : visibilityPermission === 'workflow.ai_edit' ? 'workflow.ai_edit' : 'task.config') ? config : undefined}
            permission={can('session.config') ? permission : undefined}
            resetStep={resetStep}
            voicePermission={visibilityPermission === 'session.chat' ? 'session.chat' : undefined}
            enhance={enhance}
            context={context}
            quota={quota}
            onRefreshQuota={onRefreshQuota}
            quotaRefreshing={quotaRefreshing}
            plan={plan}
            responseReview={responseReview}
            workflowSkill={workflowSkill}
            goal={goal}
            left={compactLayout && quickPrompts && quickPrompts.length > 0 ? (
              <>
                <ComposerQuickActionsButton
                  disabled={quickPrompts.every((item) => item.disabled)}
                  onClick={() => setQuickPromptsOpen(true)} label={quickPromptsLabel || t('chatSession.quickPromptsLabel')} />
                <MobileSheet open={quickPromptsOpen} title={quickPromptsLabel || t('chatSession.quickPromptsLabel')} onClose={() => setQuickPromptsOpen(false)}>
                  {quickPrompts.map((item) => (
                    <QuickPromptButton
                      key={item.id || item.label}
                      label={item.label}
                      prompt={item.kind === 'action' ? item.id || '' : item.prompt}
                      displayOnly={item.kind === 'display'}
                      displayContent={item.content}
                      disabled={item.disabled}
                      onSelect={(prompt) => {
                        setQuickPromptsOpen(false)
                        if (onQuickPromptItemSelect) onQuickPromptItemSelect(item)
                        else onQuickPromptSelect?.(prompt)
                        if (item.kind !== 'action') requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }))
                      }}
                      style={{ justifyContent: 'flex-start', width: '100%' }}
                    />
                  ))}
                </MobileSheet>
              </>
            ) : undefined}
          />
          <SkinExtensionSlot name="composer-after" />
        </div>
      </div>

      </>}
      </ConversationLayout>

      {viewingPrompt && (
        <PromptViewerDialog
          prompt={viewingPrompt}
          projectId={projectId}
          title={copy.fullPrompt}
          closeLabel={copy.closePrompt}
          zIndex={1450}
          onClose={() => setViewingPrompt(null)}
        />
      )}
    </div>
  )
}
