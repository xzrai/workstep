import type { TaskWorkflowConfiguration } from '../api/taskWorkflow'
import ConversationLayout from './ConversationLayout'
import ConversationHistory from './ConversationHistory'
import { SkinExtensionSlot } from './SkinExtensions'
import { useSkinActions } from '../skins/actions'
import type { MessageEventsLoader } from '../utils/messageFileChanges'
import { useChatComposerResize } from '../hooks/useChatComposerResize'
import ChatComposerResizeHandle from './ChatComposerResizeHandle'
import { useGatewayProjectPermissions } from '../hooks/useGatewayProjectPermissions'
import { useCompactLayout } from '../hooks/useCompactLayout'
import { buildTaskConversationTimeline, lastEventTimestamp } from './taskConversationFeed'
import { useTaskConversationScroll } from '../hooks/useTaskConversationScroll'
import { ComposerOverlayHostContext } from '../hooks/useComposerOverlayClearance'
import {
  useRef,
  useState,
  useMemo,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react'
import type { A2uiClientAction } from '@a2ui/web_core/v0_9'
import type { LiveMessage } from '../stores/taskStore'
import { useCoordinatorEngines } from '../stores/engineAvailabilityStore'
import { usePromptEnhance } from '../hooks/usePromptEnhance'
import {
  type ActionProposal,
  type CoordinatorConfig,
  type EngineInputItem,
  type ProviderInfo,
  type ReviewRun,
  type Task,
  type TaskArtifact,
  type TaskArtifactInputSnapshot,
  type TaskExecutionReport,
  type TaskStepState,
} from '../api/client'
import Button from './Button'
import ChatMessageBubble from './ChatMessageBubble'
import StreamingStatusText from './StreamingStatusText'
import ConversationNewMessagesButton from './ConversationNewMessagesButton'
import ChatInput, {
  type ChatInputEngineConfig,
  type ChatInputImageAttach,
} from './ChatInput'
import MessageResponseFooter, {
  usageFromEvents,
} from './MessageResponseFooter'
import { stripA2uiBlocks } from '../utils/a2ui'
import type { ReviewDecisionAction } from './ReviewDecisionActions'
import ProcessTrace from './ProcessTrace'
import PendingMessageInserts from './PendingMessageInserts'
import TaskStepProgressGraph from './TaskStepProgressGraph'
import { TaskDetailStart } from './TaskStartControls'
import TaskManualStartControls, { TaskManualStartProvider } from './TaskManualStartControls'
import TaskMobileStatusEntry from './TaskMobileStatusEntry'
import TaskStepIoPanel from './TaskStepIoPanel'
import TaskDetailHeader from './TaskDetailHeader'
import TaskDetailDescription from './TaskDetailDescription'
import TaskStepPrompt from './TaskStepPrompt'
import TaskDetailTabs from './TaskDetailTabs'
import TaskDetailSplitLayout from './TaskDetailSplitLayout'
import TaskChatTargetTabs from './TaskChatTargetTabs'
import TaskConversationMessage from './TaskConversationMessage'
import TaskReviewConfigPanel from './TaskReviewConfigPanel'
import TaskReviewResult from './TaskReviewResult'
import TaskExecutionAnalysis from './TaskExecutionAnalysis'
import TaskArtifactBrowser from './TaskArtifactBrowser'
import TaskGitWorkspace from './git/TaskGitWorkspace'
import {
  canStartUnstartedTask,
  isStepResumableWithMessage,
  isSelectedStepRunning,
  resolveTaskComposerState,
  shouldRenderLegacyExecution,
  stepAvatarText,
  taskTargetStepsInWorkflowOrder,
} from '../pages/taskDetailChat'
import { findActionablePendingReview, isReviewActionable } from '../pages/taskReviewRules'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { ActionConversationMessage, TaskActionButtons } from './TaskActionShortcuts'
import { useTaskActions } from './useActionRuns'

// ─── Types ───────────────────────────────────────────────────────────────

export type StepVisualState =
  | 'completed'
  | 'current'
  | 'reviewing'
  | 'awaiting_review'
  | 'awaiting_start'
  | 'tool_approval'
  | 'user_input'
  | 'retrying'
  | 'rework'
  | 'rework_waiting'
  | 'failed'
  | 'cancelled'
  | 'skipped'
  | 'pending'

export interface StepData {
  key: string
  label: string
  color: string
  kind?: 'llm' | 'task_dispatch'
  dispatch?: {
    targetProjectId?: string
    targetWorkflowId?: string
    targetStartStepKey?: string
  }
  nodeId?: string | number
  dependsOn?: string[]
  reworkDependsOn?: string[]
  engine?: string
  model?: string
  config?: Record<string, string>
  review?: Record<string, any> | null
  prompt: string
  inputs: Array<{
    name: string
    type: string
    outputs?: Array<{ name: string; type: string; template?: string; global?: boolean }>
  }>
  outputs: Array<{ name: string; type: string; template?: string; global?: boolean }>
}

export interface StepProgress extends Partial<TaskStepState> {
  visualState: StepVisualState
}

const PROCESS_EVENT_TYPES = new Set([
  'thinking_delta',
  'tool_use',
  'tool_input_delta',
  'tool_result',
])

function hasProcessEvents(events: any[]) {
  return events.some((event) => PROCESS_EVENT_TYPES.has(event.type))
}

// ─── Props ───────────────────────────────────────────────────────────────

export interface TaskDetailViewProps {
  schedulesControl?: React.ReactNode
  /** The URL access context only decides whether the shared composer is present. */
  actionEnabled?: boolean
  chatEnabled?: boolean
  scheduledStopEnabled?: boolean

  // ── Task data ──
  task: {
    id: string
    title: string
    description?: string | null
    status: string
    is_debug?: Task['is_debug']
    status_reason?: string | null
    pending_confirmations?: Task['pending_confirmations']
    steps: TaskStepState[]
    creator_id?: string | null
    creator_name?: string | null
    creator_device_id?: string | null
    creator_device_name?: string | null
    created_at: string
    scheduled_start_at?: string | null
    scheduled_start_state?: string | null
    updated_at?: string
    run_round?: number
    engine?: string
    model?: string | null
    restart_from_step_key?: string | null
    coordinator_engine?: string | null
    coordinator_session_id?: string | null
    active_workflow_run_id?: string | null
    review_overrides?: Record<string, any> | null
    recovered_count?: number
  } | null | undefined

  // ── Step definitions & progress ──
  steps: StepData[]
  workflowConnections?: Array<{
    from: string | number
    fromPort?: number
    to: string | number
    toPort?: number
    kind?: string
  }>
  stepProgress: StepProgress[]
  selectedStep: number
  onStepClick: (index: number) => void

  // ── Messages ──
  historyMessages: any[]
  onLoadOlderHistory?: () => void
  onLoadMessageEvents?: MessageEventsLoader
  liveMessages: Record<string, LiveMessage>
  /** 实时消息缺失 prompt 时从历史接口回填的覆盖表（失败消息也要能「查看提示词」）。 */
  livePromptOverrides?: Record<string, string>
  events: any[]
  content: string
  availableCommands?: Record<string, EngineInputItem[]>

  // ── Reviews ──
  reviews: ReviewRun[]
  reviewCanCompleteStep?: boolean
  reviewActionPending?: boolean
  reviewComment?: string
  getReviewComment?: (review?: ReviewRun) => string
  onReviewCommentChange?: (value: string, review?: ReviewRun) => void
  onReviewAction?: (
    action: ReviewDecisionAction,
    review?: any,
    stepKey?: string,
  ) => void

  templateConfiguration?: TaskWorkflowConfiguration
  onTemplateSaved?: (value: TaskWorkflowConfiguration) => void
  // ── Artifacts ──
  artifacts: TaskArtifact[]
  onOpenArtifacts?: () => void
  loadTaskActions?: boolean
  artifactDirectory?: string
  artifactInputSnapshots?: TaskArtifactInputSnapshot[]
  onOpenArtifact: (name: string, stepKey?: string, round?: number, path?: string) => void

  // ── Chat (edit mode only) ──
  chatTarget?: string | 'coordinator'
  onChatTargetChange?: (target: string | 'coordinator') => void
  coordinatorRunning?: boolean
  coordinatorConfig?: CoordinatorConfig | null
  stepEngineConfig?: ChatInputEngineConfig | null
  stepEngineConfigLoading?: boolean
  stepEngineConfigError?: string
  chatError?: string
  onChatError?: (message: string) => void
  prompt?: string
  onPromptChange?: (value: string) => void
  onSend?: () => void
  onSendPrompt?: (value: string) => void
  onActionChanged?: () => void
  onStop?: () => void
  stoppingStepKeys?: string[]
  stepResuming?: boolean
  resetStep?: boolean
  onResetStepChange?: (active: boolean) => void
  onStopStep?: (stepKey: string) => void
  /** 引擎会话丢失时，清空会话并用完整步骤提示词重跑。 */
  onRestartStepWithFreshSession?: (stepKey: string) => void
  onStartTask?: () => Promise<void>
  preferConversation?: boolean
  onStartStep?: (stepKey: string) => Promise<void>
  /** 正在重建会话重跑的步骤 key，用于禁用重复点击。 */
  restartingStepKeys?: string[]
  onRetryFailedMessage?: (messageId: string) => void
  onSetFailedExecutionComplete?: (messageId: string, artifactRound: number) => void
  retryingFailedMessageIds?: string[]
  chatInputRef?: React.RefObject<HTMLTextAreaElement | null>
  /** Alternate attachment transport for public interactive shares. */
  chatAttachment?: ChatInputImageAttach

  // ── Pending inserts for the active step/coordinator message (edit mode only) ──
  stepInserts?: Array<{ id: string; content: string }>
  stepInsertSendingIds?: string[]
  onStepInsertRemove?: (id: string) => void
  onStepInsertSend?: (insert: { id: string; content: string }) => void
  onStepInsertEditStart?: (insert: { id: string; content: string }) => void
  onStepInsertEditSave?: (id: string) => void
  onStepInsertEditCancel?: () => void
  editingInsertId?: string | null
  editingInsertContent?: string
  onEditingInsertContentChange?: (value: string) => void
  onSendAllInserts?: () => void
  onClearInserts?: () => void
  /** 拖动排序插入队列；不传则禁用拖动。 */
  onStepInsertReorder?: (fromIndex: number, toIndex: number) => void

  // ── Coordinator config (edit mode only) ──
  onCoordinatorEngineChange?: (engineId: string) => void
  onCoordinatorProviderChange?: (providerId: string) => void
  providers?: ProviderInfo[]
  onCoordinatorModelChange?: (model: string) => void
  onCoordinatorFastModelChange?: (fastModel: string) => void
  onCoordinatorVisionModelChange?: (visionModel: string) => void
  onCoordinatorThinkingEffortChange?: (effort: string) => void
  coordinatorModelSource?: string
  onCoordinatorModelSourceChange?: (value: string) => void
  coordinatorConfigSaving?: boolean
  coordinatorConfigError?: string
  coordinatorConfigNotice?: string
  coordinatorStopping?: boolean

  // ── Description editing (owner mode only) ──
  titleEditable?: boolean
  descriptionEditable?: boolean

  // ── Prompt editing (edit mode only) ──
  onOpenPromptEditor?: () => void
  workflowTools?: React.ReactNode
  debugWorkflowTools?: React.ReactNode

  // ── Review config (edit mode only) ──
  reviewConfigEditable?: boolean

  // ── A2UI (edit mode only) ──
  onA2uiAction?: (action: A2uiClientAction) => void
  onInteractionRespond?: (
    id: string,
    response: Record<string, unknown>,
  ) => Promise<void>

  // ── Proposals (edit mode only) ──
  proposalOverrides?: Record<string, ActionProposal>
  onProposalOverride?: (proposal: ActionProposal) => void

  // ── Header / layout ──
  headerActions?: React.ReactNode
  navigationActions?: React.ReactNode
  taskHeaderExtra?: React.ReactNode
  onClose?: () => void
  onHeaderPointerDown?: (event: ReactPointerEvent<HTMLDivElement>) => void
  onHeaderKeyDown?: (event: ReactKeyboardEvent<HTMLDivElement>) => void
  onHeaderDoubleClick?: () => void

  // ── Scroll refs (conversation) ──
  chatScrollRef?: React.RefObject<HTMLDivElement | null>
  chatEndRef?: React.RefObject<HTMLDivElement | null>
  shouldFollowMessagesRef?: React.MutableRefObject<boolean>
  lastProgrammaticScrollTopRef?: React.MutableRefObject<number>
  stepLastMessageRefs?: React.MutableRefObject<
    Record<string, HTMLDivElement | null>
  >
  pendingStepScrollRef?: React.MutableRefObject<string | null>
  hasUnreadMessages?: boolean
  onUnreadMessagesChange?: (hasUnreadMessages: boolean) => void

  // ── Derived helpers ──
  locale: string
  durationNowMs: number
  currentStep: StepData
  activeStep: StepData
  currentStepColor: string
  activeStepColor: string
  taskCompleted: boolean
  runningSteps: StepData[]
  executionStepModel: string
  sessionIdForStep: (stepKey?: string | null) => string | null
  onViewingPromptChange: (value: string | null) => void
  running?: boolean

  // ── Project ──
  projectId?: string
  gitEnabled?: boolean
  gitProjectId?: string
  /** Public shares inject their session-scoped report loader instead of a project id. */
  executionReportLoader?: () => Promise<TaskExecutionReport>
}

// ─── Component ───────────────────────────────────────────────────────────

export default function TaskDetailView({
  actionEnabled,
  chatEnabled,
  schedulesControl,
  scheduledStopEnabled,
  task,
  steps,
  workflowConnections = [],
  stepProgress,
  selectedStep,
  onStepClick,
  historyMessages,
  onLoadOlderHistory,
  onLoadMessageEvents,
  liveMessages,
  livePromptOverrides,
  events,
  content,
  availableCommands,
  reviews,
  reviewCanCompleteStep,
  reviewActionPending,
  reviewComment,
  getReviewComment,
  onReviewCommentChange,
  onReviewAction,
  artifacts,
  onOpenArtifacts,
  loadTaskActions = true,
  artifactDirectory,
  artifactInputSnapshots = [],
  templateConfiguration,
  onTemplateSaved,
  onOpenArtifact,
  // Chat
  chatTarget,
  onChatTargetChange,
  coordinatorRunning,
  coordinatorConfig,
  stepEngineConfig,
  stepEngineConfigLoading = false,
  stepEngineConfigError = '',
  chatError,
  prompt,
  onPromptChange,
  onSend,
  onSendPrompt,
  onActionChanged,
  onStop,
  stoppingStepKeys,
  stepResuming,
  resetStep,
  onResetStepChange,
  onStopStep,
  onRestartStepWithFreshSession,
  onStartTask,
  preferConversation,
  onStartStep,
  restartingStepKeys,
  onRetryFailedMessage,
  onSetFailedExecutionComplete,
  retryingFailedMessageIds,
  chatInputRef,
  chatAttachment,
  // Step inserts
  stepInserts,
  stepInsertSendingIds,
  onStepInsertRemove,
  onStepInsertSend,
  onStepInsertEditStart,
  onStepInsertEditSave,
  onStepInsertEditCancel,
  editingInsertId,
  editingInsertContent,
  onEditingInsertContentChange,
  onSendAllInserts,
  onClearInserts,
  onStepInsertReorder,
  // Coordinator
  onCoordinatorEngineChange,
  onCoordinatorProviderChange,
  providers = [],
  onCoordinatorModelChange,
  onCoordinatorFastModelChange,
  onCoordinatorVisionModelChange,
  onCoordinatorThinkingEffortChange,
  coordinatorModelSource,
  onCoordinatorModelSourceChange,
  coordinatorConfigSaving,
  coordinatorConfigError,
  coordinatorConfigNotice,
  coordinatorStopping,
  // Description
  titleEditable,
  descriptionEditable,
  // Prompt
  onOpenPromptEditor,
  workflowTools,
  debugWorkflowTools,
  // Review config
  reviewConfigEditable,
  // A2UI
  onA2uiAction,
  onInteractionRespond,
  // Proposals
  proposalOverrides,
  onProposalOverride,
  // Header
  headerActions,
  navigationActions,
  taskHeaderExtra,
  onClose,
  onHeaderPointerDown,
  onHeaderKeyDown,
  onHeaderDoubleClick,
  // Scroll
  chatScrollRef,
  chatEndRef,
  shouldFollowMessagesRef,
  lastProgrammaticScrollTopRef,
  stepLastMessageRefs,
  pendingStepScrollRef,
  hasUnreadMessages,
  onUnreadMessagesChange,
  // Derived
  locale,
  durationNowMs,
  currentStep,
  currentStepColor,
  activeStep,
  activeStepColor,
  taskCompleted,
  runningSteps,
  executionStepModel,
  sessionIdForStep,
  onViewingPromptChange,
  running,
  projectId,
  gitEnabled = false,
  gitProjectId,
  executionReportLoader,
  onChatError,
}: TaskDetailViewProps) {
  const { t } = useI18n()
  const { can } = useGatewayProjectPermissions(projectId)
  const canChat = (chatEnabled ?? true) && can('task.chat')
  const canRunActions = (actionEnabled ?? (chatEnabled ?? true)) && can('action.run')
  const taskActions = useTaskActions(
    loadTaskActions && (canRunActions || (canChat && onSendPrompt)) ? projectId : undefined,
    task?.id,
    steps[selectedStep]?.key,
    onActionChanged,
  )
  const canShowAnalysis = Boolean(projectId || executionReportLoader)
  // 协调引擎下拉的可用性走共享状态，设置页改动后即时跟随（由 TaskDetail 拉取时播种）。
  const sharedCoordinatorEngines = useCoordinatorEngines()
  const {
    enhance,
    onInputChange: enhanceInputChanged,
  } = usePromptEnhance({
    projectId: projectId && onPromptChange ? projectId : undefined,
    getDraft: () => prompt ?? '',
    setDraft: (value) => onPromptChange?.(value),
    onError: (message) => onChatError?.(message),
    errorMessage: t('chatSession.enhanceFailed'),
  })

  // 未在运行的步骤（等待审核 / 手动停止 / 失败 / 审核驳回）仍保留在「发给谁」选择中，
  // 选中后输入消息可带提示重新执行该步骤。
  const resumableSteps = steps.filter((step) => (
    stepProgress.some((progress) => (
      progress.step_key === step.key
      && isStepResumableWithMessage(progress.status, progress.has_history)
    ))
  ))
  const resumableTarget = chatTarget !== 'coordinator'
    ? resumableSteps.find((step) => step.key === chatTarget) ?? null
    : null
  const targetSteps = taskTargetStepsInWorkflowOrder(
    steps,
    runningSteps.map((step) => step.key),
    resumableSteps.map((step) => step.key),
  )
  const selectedStepRunning = isSelectedStepRunning(
    chatTarget ?? 'coordinator',
    runningSteps.map((step) => step.key),
  )
  const composerState = resolveTaskComposerState({
    target: chatTarget === 'coordinator' ? 'coordinator' : 'step',
    stepRunning: selectedStepRunning,
    stepResuming: Boolean(resumableTarget && stepResuming),
    coordinatorRunning: coordinatorRunning ?? false,
    prompt: prompt ?? '',
  })

  // ── Split ratio (draggable divider between left panel & conversation) ──
  const compact = useCompactLayout()
  const composerResize = useChatComposerResize()
  useSkinActions({
    'input.set': { enabled: () => canChat && !!onPromptChange, run: args => { onPromptChange?.(String(args?.text ?? '')); chatInputRef?.current?.focus() } },
    'chat.send': { enabled: () => canChat && !!onSend && !!prompt?.trim() && !composerState.disabled && !(projectId && chatTarget !== 'coordinator' && (stepEngineConfigLoading || !stepEngineConfig || stepEngineConfig.saving)), run: () => onSend?.() },
    'chat.stop': { enabled: () => can('task.stop') && composerState.running && (chatTarget !== 'coordinator' ? !!onStopStep && selectedStepRunning : !!onStop), run: () => chatTarget !== 'coordinator' && selectedStepRunning ? onStopStep?.(chatTarget ?? '') : onStop?.() },
    'action.run': { enabled: () => canRunActions && !taskActions.busy, run: args => {
      const button = taskActions.buttons.find(button => button.id === args?.id)
      if (!button) throw new Error('Quick actions unavailable')
      return taskActions.run(button)
    } },
  }, { projectId, taskId: task?.id, readOnly: !canChat })
  const mobileReviewRef = useRef<HTMLDivElement>(null)
  const startAvailable = Boolean(task && onStartTask && canStartUnstartedTask(task))
  const [mobileTab, setMobileTab] = useState<'conversation' | 'steps' | 'artifacts'>(
    () => startAvailable && !preferConversation ? 'steps' : 'conversation',
  )
  const [detailMode, setDetailMode] = useState<'detail' | 'artifacts' | 'analysis' | 'git'>('detail')
  const {
    scrollRef, endRef, contentRef, stepLastRef,
    scrolledToBottom, unreadMessages, registerOverlay, overlayPaddingBottom,
    onWheelCapture, onKeyDownCapture, onScroll, jumpToLatest, jumpToStep,
  } = useTaskConversationScroll({
    active: !!task && detailMode === 'detail' && (!compact || mobileTab === 'conversation'),
    conversationKey: task?.id,
    historyMessages, liveMessages, events, content,
    actionRuns: taskActions.runs,
    chatScrollRef, chatEndRef, shouldFollowMessagesRef, lastProgrammaticScrollTopRef,
    stepLastMessageRefs, pendingStepScrollRef, hasUnreadMessages,
    onUnreadMessagesChange, onLoadOlderHistory,
  })
  // ── Helpers ──

  const {
    liveCoordinatorMessages,
    hasStructuredExecutionMessage,
    orderedMessages,
    latestStepMessageIds,
    latestExecutionMessageIds,
  } = useMemo(
    () => buildTaskConversationTimeline({
      historyMessages, liveMessages, actionRuns: taskActions.runs,
      coordinatorRunning: coordinatorRunning ?? false,
      coordinatorEngine: coordinatorConfig?.resolved.engine || task?.coordinator_engine,
      coordinatorModel: coordinatorConfig?.resolved.model,
      actionTitle: (title) => t('actionShortcuts.runTitle', { title }),
    }),
    [historyMessages, liveMessages, taskActions.runs, coordinatorRunning,
      coordinatorConfig?.resolved.engine, coordinatorConfig?.resolved.model,
      task?.coordinator_engine, t],
  )

  const selectedReview = reviews.find(
    (review) => review.step_key === currentStep.key,
  )
  const actionablePendingReview = useMemo(
    () => findActionablePendingReview(reviews, stepProgress),
    [reviews, stepProgress],
  )
  const selectedReviewActionable = isReviewActionable(
    selectedReview,
    reviews,
    stepProgress[selectedStep]?.status,
  )
  const renderArtifactPanel = () => (
    <TaskArtifactBrowser
      artifacts={artifacts}
      artifactDirectory={artifactDirectory}
      projectId={projectId}
      steps={steps}
      onOpenArtifact={onOpenArtifact}
    />
  )

  const handleStepClick = (stepIndex: number) => {
    onStepClick(stepIndex)
    const stepKey = steps[stepIndex]?.key
    if (!stepKey) return
    jumpToStep(stepKey)
  }

  // ── Render: Left panel ──

  const renderLeftPanel = () => {
    if (!task) return null
    return (
      <div className="task-detail-step-panel">
        <TaskDetailDescription key={task.id} task={task} projectId={projectId} editable={descriptionEditable} />

        <TaskStepProgressGraph
          taskStatus={task?.status ?? 'ready'}
          runRound={task?.run_round ?? 1}
          restartFromStepKey={task?.restart_from_step_key ?? undefined}
          steps={steps}
          stepProgress={stepProgress}
          artifacts={artifacts}
          selectedStep={selectedStep}
          durationNowMs={durationNowMs}
          onStepClick={handleStepClick}
        />
        <div className="task-step-toolbar">
          {compact && startAvailable && onStartTask && <TaskDetailStart key={task.id} title={task.title} onStart={onStartTask} />}
          {workflowTools}
          <TaskManualStartControls steps={steps} stepProgress={stepProgress}
            onStart={['waiting', 'running'].includes(task.status) ? onStartStep : undefined} />
        </div>

        <TaskStepIoPanel currentStep={currentStep} steps={steps}
          taskId={task.id} projectId={projectId} templateConfiguration={templateConfiguration}
          onTemplateSaved={onTemplateSaved}
          workflowConnections={workflowConnections} progress={stepProgress[selectedStep]}
          artifacts={artifacts} artifactInputSnapshots={artifactInputSnapshots}
          canChat={canChat} restartingStepKeys={restartingStepKeys}
          onRestartStepWithFreshSession={onRestartStepWithFreshSession}
          onOpenArtifact={onOpenArtifact} locale={locale} />

        <TaskStepPrompt label={currentStep.label} color={currentStepColor}
          prompt={currentStep.prompt} projectId={projectId} onEdit={onOpenPromptEditor} />

        {/* Review results */}
        {selectedReview && <TaskReviewResult review={selectedReview} projectId={projectId}
          canCompleteStep={reviewCanCompleteStep} actionable={selectedReviewActionable} pending={reviewActionPending}
          comment={getReviewComment?.(selectedReview) ?? reviewComment}
          onCommentChange={(value) => onReviewCommentChange?.(value, selectedReview)}
          onAction={onReviewAction} containerRef={mobileReviewRef} />}

        {/* Review config drawer (edit mode only) */}
        {reviewConfigEditable && currentStep.review != null && task && projectId && <TaskReviewConfigPanel
          key={`${task.id}:${currentStep.key}`} taskId={task.id} stepKey={currentStep.key}
          projectId={projectId} workflowReview={currentStep.review} reviewOverrides={task.review_overrides} />}

      </div>
    )
  }

  // ── Render: Right panel (conversation) ──

  const renderConversation = () => {
    return (
      <div className="task-conversation-body" ref={composerResize.rootRef} data-ui="conversation">
        {/* Chat header */}
        <div className="task-conversation-header" data-ui="chat-header">
          <span className="task-conversation-heading">
            {t('taskDetail.conversation')}
          </span>
          <span className="task-conversation-step-badge"
            style={{ '--task-conversation-step-color': currentStepColor } as CSSProperties}>
            {currentStep.label}
          </span>
        </div>

        <SkinExtensionSlot name="chat-header" />
        <ConversationLayout position={composerResize.position} editable={canChat}>
        {/* Chat messages */}
        <div
          className="task-chat-history-wrapper"
          data-ui="messages" style={{ paddingBottom: composerResize.position === 'bottom' ? overlayPaddingBottom(1) : 1 }}
        >
          <ConversationHistory
            className="task-chat-history-scroll"
            scrollRef={scrollRef}
            contentRef={contentRef}
            contentClassName="task-conversation-content"
            onWheelCapture={onWheelCapture}
            onKeyDownCapture={onKeyDownCapture}
            onScroll={onScroll}
          >
            {historyMessages.length === 0 &&
              taskActions.runs.length === 0 &&
              events.length === 0 &&
              !content &&
              liveCoordinatorMessages.length === 0 &&
              !running && (
                <div className="task-conversation-empty">
                  {t('taskDetail.conversationEmpty')}
                </div>
              )}

            {(() => {
              return orderedMessages.map((message: any) => {
                if (message.channel === 'action') {
                  return <ActionConversationMessage
                    key={message.id}
                    message={message}
                    run={message.actionRun}
                    onStop={canRunActions ? (runId) => { void taskActions.stop(runId) } : undefined}
                  />
                }
                return <TaskConversationMessage
                  key={message.id}
                  compact={compact}
                  message={message}
                  canChat={canChat}
                      scheduledStopEnabled={scheduledStopEnabled}
                  latestStepMessageIds={latestStepMessageIds}
                  latestExecutionMessageIds={latestExecutionMessageIds}
                  stepLastRef={stepLastRef}
                    task={task}
                    steps={steps}
                    stepProgress={stepProgress}
                    reviews={reviews}
                    artifacts={artifacts}
                    locale={locale}
                    onOpenArtifact={onOpenArtifact}
                    sessionIdForStep={sessionIdForStep}
                    onSetFailedExecutionComplete={onSetFailedExecutionComplete}
                    onRestartStepWithFreshSession={onRestartStepWithFreshSession}
                    restartingStepKeys={restartingStepKeys}
                    onPromptChange={onPromptChange}
                    onSend={onSend}
                    chatInputRef={chatInputRef}
                    onA2uiAction={onA2uiAction}
                    onInteractionRespond={onInteractionRespond}
                    onLoadMessageEvents={onLoadMessageEvents}
                    stepInserts={stepInserts}
                    livePromptOverrides={livePromptOverrides}
                    onViewingPromptChange={onViewingPromptChange}
                    onRetryFailedMessage={onRetryFailedMessage}
                    retryingFailedMessageIds={retryingFailedMessageIds}
                    reviewCanCompleteStep={reviewCanCompleteStep}
                    reviewActionPending={reviewActionPending}
                    onReviewAction={onReviewAction}
                    getReviewComment={getReviewComment}
                    reviewComment={reviewComment}
                    onReviewCommentChange={onReviewCommentChange}
                    projectId={projectId}
                    executionStepModel={executionStepModel}
                    activeStep={activeStep}
                    onProposalOverride={onProposalOverride}
                    proposalOverrides={proposalOverrides}
                />
              })
            })()}

            {/* Legacy execution */}
            {shouldRenderLegacyExecution(
              running ?? false,
              hasProcessEvents(events),
              content,
              hasStructuredExecutionMessage,
            ) && (
              <ChatMessageBubble
                role="assistant"
                sender={activeStep.label}
                initials={stepAvatarText(
                  activeStep.label,
                  t,
                )}
                color={activeStepColor}
                content={content}
                projectId={projectId}
                streaming={running}
                variant="bg"
                onA2uiAction={onA2uiAction}
                events={events}
                interactionsEnabled={Boolean(running)}
                onInteractionRespond={onInteractionRespond}
                header={
                  <ProcessTrace
                    events={events}
                    running={running ?? false}
                    projectId={projectId}
                  />
                }
                showLoading={
                  (running ?? false) &&
                  !content &&
                  !hasProcessEvents(events)
                }
                loading={
                  <StreamingStatusText label={t('chat.processing')} />
                }
                footer={
                  content || running ? (
                    <MessageResponseFooter
                      projectId={projectId}
                      content={stripA2uiBlocks(
                        content,
                      )}
                      usage={usageFromEvents(
                        events,
                      )}
                      events={events}
                      engine={
                        task?.engine
                      }
                      model={
                        task?.model
                      }
                      executionModel={
                        executionStepModel
                      }
                      endedAt={
                        running
                          ? undefined
                          : lastEventTimestamp(
                              events,
                            )
                      }
                      running={running}
                    />
                  ) : undefined
                }
              />
            )}

            <div ref={endRef} />
          </ConversationHistory>

          <ConversationNewMessagesButton
            visible={!scrolledToBottom}
            hasNewMessages={unreadMessages}
            label={t('taskDetail.newMessages')}
            ariaLabel={t('taskDetail.viewNewMessagesAria')}
            onClick={jumpToLatest}
          />
        </div>

        {!canChat && canRunActions && <TaskActionButtons state={taskActions} actionsOnly />}
        {/* Chat input (edit mode only) */}
        {canChat && (<>
          <ChatComposerResizeHandle {...composerResize} />
          <div ref={composerResize.composerRef} className="chat-composer-outer"
            data-ui="composer" style={composerResize.composerStyle}>
          <div
            ref={composerResize.composerInnerRef}
            className={`task-detail-composer${!compact && composerResize.height !== null ? ' is-resized' : ''}`}
          >
            {onSendPrompt && !compact && <TaskActionButtons actionsAllowed={canRunActions} state={taskActions} onFillPrompt={onPromptChange} onSendPrompt={onSendPrompt} />}
            {onSendPrompt && compact && taskActions.error && <span role="alert" className="task-conversation-action-error">{localizeErrorDisplay(taskActions.error)}</span>}
            {composerState.running && (
              <ComposerOverlayHostContext.Provider value={registerOverlay}>
              <PendingMessageInserts
                projectId={projectId}
                items={stepInserts ?? []}
                title={t('taskDetail.insertMessages')}
                titleTooltip={t('taskDetail.insertMessagesTitle', {
                  step: runningSteps[0]?.label ?? '',
                })}
                editingId={editingInsertId}
                editingContent={editingInsertContent}
                sendingIds={stepInsertSendingIds}
                onEditingContentChange={onEditingInsertContentChange}
                onEditStart={onStepInsertEditStart}
                onEditSave={onStepInsertEditSave}
                onEditCancel={onStepInsertEditCancel}
                onSend={onStepInsertSend}
                onRemove={onStepInsertRemove}
                onSendAll={onSendAllInserts}
                onClear={onClearInserts}
                onReorder={onStepInsertReorder}
                reorderHint={t('taskDetail.insertReorderHint')}
              />
              </ComposerOverlayHostContext.Provider>
            )}
            <TaskManualStartControls placement="composer" steps={steps} stepProgress={stepProgress}
              onStart={['waiting', 'running'].includes(task?.status ?? '') ? onStartStep : undefined} />
            <TaskChatTargetTabs target={chatTarget} steps={targetSteps}
              stepProgress={stepProgress} runningStepKeys={runningSteps.map((step) => step.key)}
              resumableTarget={resumableTarget} onSelect={onChatTargetChange} />

            {(chatError || stepEngineConfigError) && (
              <div role="alert" className="task-conversation-chat-error">
                {chatError || stepEngineConfigError}
              </div>
            )}

            <SkinExtensionSlot name="composer-before" />
            <ChatInput
              connectorsEnabled={Boolean(onSendPrompt) && chatTarget !== 'coordinator'}
              projectId={projectId}
              taskId={task?.id}
              left={onSendPrompt && compact ? <TaskActionButtons actionsAllowed={canRunActions} state={taskActions} onFillPrompt={onPromptChange} onSendPrompt={onSendPrompt} compact /> : undefined}
              mentions={{
                options: [
                  {
                    id: 'coordinator',
                    label: t('aiFlow.agent'),
                    color: 'var(--accent)',
                  },
                  ...targetSteps.map((step) => ({
                    id: step.key,
                    label: step.label,
                    color: step.color,
                  })),
                ],
                menuLabel: t('taskDetail.stepMentionMenu'),
                onSelect: (stepKey) => onChatTargetChange?.(stepKey),
              }}
              availableCommands={availableCommands?.[
                chatTarget === 'coordinator'
                  ? 'coordinator:'
                  : `execution:${chatTarget}`
              ]}
              skillEngine={chatTarget === 'coordinator'
                ? coordinatorConfig?.resolved.engine
                : stepEngineConfig?.engine
                  || steps.find((step) => step.key === chatTarget)?.engine
                  || task?.engine
                  || coordinatorConfig?.resolved.engine}
              value={prompt ?? ''}
              onChange={
                (value) => {
                  enhanceInputChanged(value)
                  onPromptChange?.(value)
                }
              }
              onSend={content => content === undefined ? onSend?.() : onSendPrompt?.(content)}
              enhance={enhance}
              inputRef={chatInputRef}
              imageAttach={
                chatAttachment ?? (projectId
                  ? {
                      projectId,
                      prefix:
                        task?.id?.slice(0, 8) ??
                        '',
                      onError: () => {
                        /* handled by parent */
                      },
                    }
                  : undefined)
              }
              resetStep={can('task.restart') && (resumableTarget || chatTarget === 'coordinator') && onResetStepChange
                ? {
                    active: Boolean(resetStep),
                    onChange: onResetStepChange,
                    disabled: Boolean(stepResuming || (chatTarget === 'coordinator' && coordinatorRunning)),
                    label: chatTarget === 'coordinator'
                      ? t('chatInput.resetSession')
                      : t('chatInput.resetStep'),
                    title: chatTarget === 'coordinator'
                      ? t('chatInput.resetSessionTitle')
                      : t('chatInput.resetStepTitle'),
                  }
                : undefined}
              stopTitle={
                chatTarget !== 'coordinator'
                  ? t('taskDetail.stopStepTitle')
                  : t('chatInput.stopGenerating')
              }
              config={
                !can('task.config') ? undefined : chatTarget !== 'coordinator'
                  ? stepEngineConfig || undefined
                  : {
                  projectId,
                  engines:
                    sharedCoordinatorEngines.length > 0
                      ? sharedCoordinatorEngines
                      : coordinatorConfig
                        ?.available_engines ||
                    [],
                  engine:
                    coordinatorConfig
                      ?.configured.engine || '',
                  providers,
                  providerId:
                    coordinatorConfig
                      ?.configured.provider_id || '',
                  defaultEngine:
                    coordinatorConfig?.resolved
                      .engine ||
                    task?.coordinator_engine ||
                    task?.engine ||
                    'claude',
                  model:
                    coordinatorConfig
                      ?.configured.model || '',
                  fastModel:
                    coordinatorConfig
                      ?.configured.fast_model ||
                    '',
                  visionModel:
                    coordinatorConfig
                      ?.configured.vision_model ||
                    '',
                  thinkingEffort:
                    coordinatorConfig
                      ?.configured
                      .thinking_effort || '',
                  defaultThinkingEffort:
                    coordinatorConfig
                      ?.resolved
                      .thinking_effort || '',
                  showVision: true,
                  disabled:
                    !coordinatorConfig ||
                    (coordinatorRunning ??
                      false),
                  saving:
                    coordinatorConfigSaving,
                  error: coordinatorConfigError,
                  notice:
                    coordinatorConfigNotice,
                  hint: coordinatorConfig
                    ? t(
                        'taskDetail.hintFromNextMessage',
                      )
                    : '',
                  engineTitle: t(
                    'taskDetail.engineTitle',
                  ),
                  onEngineChange:
                    onCoordinatorEngineChange ??
                    (() => {}),
                  onProviderChange:
                    onCoordinatorProviderChange ??
                    (() => {}),
                  onModelChange:
                    onCoordinatorModelChange ??
                    (() => {}),
                  onFastModelChange:
                    onCoordinatorFastModelChange ??
                    (() => {}),
                  onVisionModelChange:
                    onCoordinatorVisionModelChange ??
                    (() => {}),
                  onThinkingEffortChange:
                    onCoordinatorThinkingEffortChange ??
                    (() => {}),
                  modelSource: coordinatorModelSource,
                  onModelSourceChange: onCoordinatorModelSourceChange,
                  onReset: () =>
                    onCoordinatorEngineChange?.(
                      '',
                    ),
                      } as ChatInputEngineConfig
              }
              disabled={composerState.disabled || (
                Boolean(projectId)
                && chatTarget !== 'coordinator'
                && (stepEngineConfigLoading || !stepEngineConfig || Boolean(stepEngineConfig.saving))
              )}
              running={composerState.running}
              allowSendWhileRunning={composerState.running}
              stopping={
                (chatTarget !== 'coordinator' &&
                  (stoppingStepKeys ?? []).includes(chatTarget ?? '')) ||
                (chatTarget === 'coordinator' &&
                  (coordinatorStopping ??
                    false))
              }
              onStop={
                !can('task.stop') ? undefined : chatTarget !== 'coordinator' && selectedStepRunning
                  ? () =>
                      onStopStep?.(
                        chatTarget ?? '',
                      )
                  : onStop ?? (() => {})
              }
              placeholder={
                resumableTarget
                  ? t('taskDetail.resumeStepPlaceholder', {
                      step: resumableTarget.label,
                    })
                  : chatTarget !== 'coordinator' &&
                      runningSteps[0]
                    ? t('taskDetail.stepPlaceholder', {
                        step: runningSteps[0].label,
                      })
                    : coordinatorRunning
                      ? t(
                          'taskDetail.coordinatorProcessing',
                        )
                      : t(
                          'taskDetail.coordinatorPlaceholder',
                        )
              }
              title={
                resumableTarget
                  ? t('taskDetail.resumeStepTitle', {
                      step: resumableTarget.label,
                    })
                  : chatTarget !== 'coordinator'
                    ? t(
                        'taskDetail.stepInputTitle',
                      )
                    : coordinatorRunning
                      ? t(
                          'taskDetail.stopCoordinatorTitle',
                        )
                      : t(
                          'taskDetail.sendToCoordinator',
                        )
              }
            />
            <SkinExtensionSlot name="composer-after" />
          </div>
          </div>
        </>)}
        </ConversationLayout>
      </div>
    )
  }

  // ── Render: Main layout ──

  if (!task) {
    return (
      <div className="task-detail-not-found">
        {t('taskDetail.taskNotFound')}
        {onClose && (
          <>
            <br />
            <Button
              variant="ghost"
              className="task-detail-back"
              onClick={onClose}
            >
              ← {t('common.back')}
            </Button>
          </>
        )}
      </div>
    )
  }

  const toolbarActions = (schedulesControl || navigationActions) && <div className="task-detail-toolbar-actions">
    {schedulesControl}{navigationActions}
  </div>

  return (
    <TaskManualStartProvider taskId={task.id} onStart={['waiting', 'running'].includes(task.status) ? onStartStep : undefined}>
      {/* Header */}
      {task && <TaskDetailHeader task={task} projectId={projectId} titleEditable={titleEditable} locale={locale} activeStep={activeStep}
        activeStepColor={activeStepColor} taskCompleted={taskCompleted}
        headerActions={<>{!compact && toolbarActions}{headerActions}</>} taskHeaderExtra={taskHeaderExtra} onClose={onClose}
        onHeaderPointerDown={onHeaderPointerDown} onHeaderKeyDown={onHeaderKeyDown}
        onHeaderDoubleClick={onHeaderDoubleClick} />}

      {(!compact || canShowAnalysis || gitEnabled || navigationActions || schedulesControl || debugWorkflowTools) && <TaskDetailTabs
        className="task-detail-primary-tabs" ariaLabel={t('executionAnalysis.title')}
        actions={compact ? <>{toolbarActions}{debugWorkflowTools}</> : debugWorkflowTools}
        selected={detailMode} onSelect={setDetailMode}
        tabs={[
          { id: 'detail', label: t('taskDetail.detailTab') },
          ...(gitEnabled && (gitProjectId || projectId) ? [{ id: 'git', label: t('git.taskWorkspace') }] : []),
          ...(!compact ? [{ id: 'artifacts', label: t('mobile.artifacts') }] : []),
          ...(canShowAnalysis ? [{ id: 'analysis', label: t('executionAnalysis.title') }] : []),
        ] as Array<{ id: typeof detailMode; label: string }>} />}

      {detailMode === 'git' && gitEnabled && (gitProjectId || projectId) ? (
        <TaskGitWorkspace projectId={(gitProjectId || projectId)!} taskId={task.id} />
      ) : detailMode === 'analysis' && canShowAnalysis ? (
        <TaskExecutionAnalysis
          taskId={task.id}
          projectId={projectId}
          loadReport={executionReportLoader}
        />
      ) : detailMode === 'artifacts' && !compact ? (
        renderArtifactPanel()
      ) : <>
      {compact && <TaskDetailTabs className="mobile-detail-tabs"
        selected={mobileTab} onSelect={(tab) => {
          setMobileTab(tab)
          if (tab === 'artifacts') onOpenArtifacts?.()
        }}
        tabs={(['conversation', 'steps', 'artifacts'] as const).map(id => ({ id, label: t(`mobile.${id}`) }))} />}

      {compact && canChat && onStartStep && ['waiting', 'running'].includes(task.status)
        && stepProgress.some(progress => progress.status === 'awaiting_start') && <TaskMobileStatusEntry kind="start" onClick={() => {
          setMobileTab('conversation')
          requestAnimationFrame(() => composerResize.composerRef.current?.scrollIntoView({ block: 'nearest' }))
        }} />}

      {compact && actionablePendingReview && <TaskMobileStatusEntry kind="review" onClick={() => {
        const index = steps.findIndex(step => step.key === actionablePendingReview.step_key)
        if (index >= 0) onStepClick(index)
        setMobileTab('steps')
        requestAnimationFrame(() => mobileReviewRef.current?.scrollIntoView({ block: 'center' }))
      }} />}
      {/* Content split */}
      <TaskDetailSplitLayout mobileTab={mobileTab} left={renderLeftPanel()}
        right={renderConversation()} artifacts={compact ? renderArtifactPanel() : undefined} />
      </>}
    </TaskManualStartProvider>
  )
}
