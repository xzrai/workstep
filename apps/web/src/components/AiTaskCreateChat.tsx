import { useProjectProviders } from '../hooks/useProjectProviders'
import { useCallback, useEffect, useRef, useState } from 'react'
import { randomUuid } from '../utils/uuid'
import type { A2uiClientAction } from '@a2ui/web_core/v0_9'

import {
  assistantApi,
  taskDraftApi,
  type AssistantConfigInfo,
} from '../api/client'
import { useI18n } from '../i18n'
import { useTaskDraftStore, type TaskDraftResult } from '../stores/taskDraftStore'
import {
  publishEngineCatalog,
  useCoordinatorEngines,
} from '../stores/engineAvailabilityStore'
import { a2uiActionMessageParams } from '../utils/a2ui'
import { applyAssistantQuickPrompt } from '../utils/taskQuickPrompts.js'
import { flushWsSubscriptionNow } from '../hooks/useWebSocket'
import { usePromptEnhance } from '../hooks/usePromptEnhance'
import AssistantChatPanel from './AssistantChatPanel'
import Button from './Button'
import TaskDraftPreview from './TaskDraftPreview'


export interface AiTaskCreateChatProps {
  projectId: string
  taskTitle: string
  taskDescription: string
  workflowId?: string
  startStepKey?: string
  initialMessage?: string
  allowGenerateTitle?: boolean
  candidateWorkflowIds?: string[]
  /** 挂载后自动发送 initialMessage（headless 预览用），默认不自动发送 */
  autoSend?: boolean
  /** Latest-result callback for automatic preview consumers such as schedules. */
  onDraft?: (draft: TaskDraftResult) => void
  /** Enables explicit application of the draft owned by each completed reply. */
  onApplyDraft?: (draft: TaskDraftResult) => void
  onBusyChange?: (busy: boolean) => void
  onClose?: () => void
}

export default function AiTaskCreateChat({
  projectId,
  taskTitle,
  taskDescription,
  workflowId,
  startStepKey,
  initialMessage,
  allowGenerateTitle = false,
  candidateWorkflowIds,
  autoSend = false,
  onDraft,
  onApplyDraft,
  onBusyChange,
  onClose,
}: AiTaskCreateChatProps) {
  const { t, locale } = useI18n()
  const [sessionId, setSessionId] = useState<string | null>(null)
  const [input, setInput] = useState(initialMessage || '')
  const [sendError, setSendError] = useState('')
  const [stopping, setStopping] = useState(false)
  const [assistantConfig, setAssistantConfig] = useState<AssistantConfigInfo | null>(null)
  // 引擎可用性（选项是否禁用）跟随共享状态，设置页改动即时生效。
  const sharedEngines = useCoordinatorEngines()
  const [coordinatorConfigError, setCoordinatorConfigError] = useState('')
  const [selectedEngine, setSelectedEngine] = useState('')
  const [selectedProvider, setSelectedProvider] = useState('')
  const [selectedModel, setSelectedModel] = useState('')
  const [selectedFastModel, setSelectedFastModel] = useState('')
  const [selectedVisionModel, setSelectedVisionModel] = useState('')
  const [selectedThinkingEffort, setSelectedThinkingEffort] = useState('')
  const providers = useProjectProviders(projectId)
  const {
    enhance,
    onInputChange: enhanceInputChanged,
    reset: resetEnhance,
  } = usePromptEnhance({
    projectId,
    getDraft: () => input,
    setDraft: setInput,
    onError: setSendError,
    errorMessage: t('chatSession.enhanceFailed'),
  })
  const deliveredResultRef = useRef<Record<string, unknown> | undefined>(undefined)
  const sessionIdRef = useRef<string | null>(null)
  const runningRef = useRef(false)
  const session = useTaskDraftStore((state) => (
    sessionId ? state.sessions[sessionId] : undefined
  ))
  const running = session?.running ?? false
  const messages = session?.messages ?? []
  const latestResult = session?.latestResult
  const autoSentRef = useRef(false)

  useEffect(() => { sessionIdRef.current = sessionId }, [sessionId])
  useEffect(() => { runningRef.current = running }, [running])

  useEffect(() => {
    onBusyChange?.(running)
    if (!running) setStopping(false)
  }, [onBusyChange, running])

  useEffect(() => {
    if (!latestResult || latestResult === deliveredResultRef.current) return
    deliveredResultRef.current = latestResult
    onDraft?.(latestResult as TaskDraftResult)
  }, [latestResult, onDraft])

  useEffect(() => {
    let active = true
    assistantApi.list()
      .then(({ assistants }) => {
        if (!active) return
        const config = assistants.find((item) => item.name === 'task_create')
        if (!config) throw new Error(t('taskList.aiConfigLoadFailed'))
        setAssistantConfig(config)
        publishEngineCatalog(config.available_engines)
        setSelectedEngine(config.configured.engine || '')
        setSelectedProvider(config.configured.provider_id || '')
        setSelectedModel(config.configured.model || '')
        setSelectedFastModel(config.configured.fast_model || '')
        setSelectedVisionModel(config.configured.vision_model || '')
        setSelectedThinkingEffort(config.configured.thinking_effort || '')
        setCoordinatorConfigError('')
      })
      .catch((reason) => {
        if (!active) return
        setCoordinatorConfigError(
          reason instanceof Error ? reason.message : t('taskList.aiConfigLoadFailed'),
        )
      })
    return () => { active = false }
  }, [projectId, t])

  useEffect(() => {
    if (initialMessage) setInput(initialMessage)
  }, [initialMessage])

  useEffect(() => () => {
    const activeSessionId = sessionIdRef.current
    if (!activeSessionId) return
    if (runningRef.current) void taskDraftApi.stop(activeSessionId, projectId).catch(() => undefined)
    useTaskDraftStore.getState().resetSession(activeSessionId)
  }, [projectId])

  const send = useCallback(async (override?: string) => {
    const content = (override ?? input).trim()
    if (!content || (running && override === undefined)) return false
    setSendError('')
    let sid = sessionId
    if (!sid) {
      sid = randomUuid()
      useTaskDraftStore.getState().newSession(sid)
      setSessionId(sid)
    }
    const optimisticId = useTaskDraftStore.getState().addUserMessage(sid, content)
    if (!running || override === undefined) setInput('')
    resetEnhance()
    // 先让服务端订阅到该会话，再发起引擎调用，避免首条事件被过滤丢弃。
    flushWsSubscriptionNow()
    try {
      const accepted = await taskDraftApi.chat(projectId, content, sid, randomUuid(), {
        title: taskTitle,
        description: taskDescription,
        workflowId,
        startStepKey,
        engine: selectedEngine || undefined,
        providerId: selectedProvider || undefined,
        model: selectedModel || undefined,
        fastModel: selectedFastModel || undefined,
        visionModel: selectedVisionModel || undefined,
        thinkingEffort: selectedThinkingEffort || undefined,
        allowGenerateTitle,
        candidateWorkflowIds,
      })
      useTaskDraftStore.getState().confirmUserMessage(sid, optimisticId, accepted.turn_id)
      if (accepted.session_id && accepted.session_id !== sid) {
        const oldSession = useTaskDraftStore.getState().sessions[sid]
        if (oldSession) {
          useTaskDraftStore.getState().newSession(accepted.session_id)
          useTaskDraftStore.setState((state) => ({
            sessions: { ...state.sessions, [accepted.session_id]: oldSession },
          }))
          useTaskDraftStore.getState().resetSession(sid)
        }
        setSessionId(accepted.session_id)
      }
      useTaskDraftStore.getState().acceptAssistantReply(accepted.session_id || sid, accepted.assistant_message_id, {
        engine: selectedEngine || assistantConfig?.configured.engine,
        model: selectedModel || assistantConfig?.configured.model,
        status: accepted.status,
      })
      return true
    } catch (reason) {
      setSendError(reason instanceof Error ? reason.message : t('taskList.aiSendFailed'))
      return false
    }
  }, [allowGenerateTitle, candidateWorkflowIds, input, projectId, running, selectedEngine, selectedProvider, selectedFastModel, selectedVisionModel, selectedModel, selectedThinkingEffort, sessionId, startStepKey, t, taskDescription, taskTitle, workflowId, resetEnhance, assistantConfig])

  useEffect(() => {
    if (!autoSend || autoSentRef.current) return
    if (!initialMessage?.trim()) return
    autoSentRef.current = true
    void send(initialMessage)
  }, [autoSend, initialMessage, send])

  const stop = useCallback(async () => {
    if (!sessionId || stopping) return
    setStopping(true)
    setSendError('')
    try {
      const result = await taskDraftApi.stop(sessionId, projectId)
      if (!result.stopped) {
        setSendError(t('taskList.aiStopFailed'))
      } else {
        useTaskDraftStore.getState().markStopped(sessionId)
      }
    } catch (reason) {
      setSendError(reason instanceof Error ? reason.message : t('taskList.aiStopFailed'))
    } finally {
      setStopping(false)
    }
  }, [sessionId, stopping, projectId, t])

  const handleA2uiAction = useCallback((action: A2uiClientAction) => {
    void send(t('taskDetail.a2uiActionMessage', a2uiActionMessageParams(action)))
  }, [send, t])

  return (
    <AssistantChatPanel visibilityPermission="task.ai_create"
      projectId={projectId}
      title={t('taskList.aiTaskAgent')}
      messages={messages}
      availableCommands={session?.availableCommands}
      running={running}
      stopping={stopping}
      input={input}
      sendError={sendError}
      locale={locale}
      attachmentPrefix="task-create"
      onInputChange={(value) => { enhanceInputChanged(value); setInput(value); setSendError('') }}
      onSend={content => void send(content)}
      supportsLiveInsert
      onSendContent={(content) => send(content)}
      onStop={() => void stop()}
      enhance={enhance}
      onAttachmentError={setSendError}
      onClose={onClose}
      onA2uiAction={handleA2uiAction}
      renderMessageContent={onApplyDraft ? (message, canEdit) => {
        const result = message.result
        if (!result || typeof result.description !== 'string' || !result.description.trim()) return null
        const draft = result as TaskDraftResult
        return <TaskDraftPreview draft={draft} projectId={projectId}>
          <Button variant="primary" className="chat-message-action task-draft-apply"
            disabled={!canEdit || message.status === 'running'}
            onClick={() => onApplyDraft(draft)}>{t('taskList.aiApplyToContent')}</Button>
        </TaskDraftPreview>
      } : undefined}
      afterMessages={!onApplyDraft && latestResult ? (
        <div style={{ marginTop: 2 }}>
          <div style={{ fontSize: 'calc(13px * var(--font-scale))', fontWeight: 600, color: 'var(--meta)', margin: '2px 2px 8px' }}>
            {t('taskList.aiDraftTitle')}
          </div>
          {((latestResult as TaskDraftResult).task_drafts || [latestResult as TaskDraftResult]).map((draft, index) => (
            <TaskDraftPreview key={index} draft={draft} projectId={projectId} />
          ))}
        </div>
      ) : undefined}
      quickPromptsLabel={t('taskList.aiQuickPromptsLabel')}
      quickPrompts={[
        { label: t('taskList.aiQuickDescribe'), prompt: t('taskList.aiQuickDescribePrompt') },
        { label: t('taskList.aiQuickAcceptance'), prompt: t('taskList.aiQuickAcceptancePrompt') },
        { label: t('taskList.aiQuickSteps'), prompt: t('taskList.aiQuickStepsPrompt') },
        { label: t('taskList.aiQuickRisks'), prompt: t('taskList.aiQuickRisksPrompt') },
      ]}
      onQuickPromptSelect={(prompt) => {
        setInput((current) => applyAssistantQuickPrompt(current, prompt))
        setSendError('')
      }}
      copy={{
        emptyIntro: t('taskList.aiEmptyIntro'),
        thinking: t('taskList.aiThinking'),
        me: t('aiFlow.me'),
        meInitials: t('aiFlow.meInitials'),
        agent: t('taskList.aiTaskAgent'),
        agentInitials: t('taskList.aiAgentInitials'),
        placeholder: t('taskList.aiPlaceholder'),
        fullPrompt: t('aiFlow.fullPrompt'),
        closePrompt: t('common.close'),
      }}
      config={{
        projectId,
        engines: sharedEngines,
        engine: selectedEngine,
        providers,
        providerId: selectedProvider,
        defaultEngine: assistantConfig?.configured.engine || assistantConfig?.resolved?.engine || 'pydantic_ai',
        model: selectedModel,
        fastModel: selectedFastModel,
        visionModel: selectedVisionModel,
        showVision: true,
        thinkingEffort: selectedThinkingEffort,
        defaultThinkingEffort: assistantConfig?.configured.thinking_effort
          || assistantConfig?.resolved?.thinking_effort
          || '',
        disabled: !assistantConfig || coordinatorConfigError !== '' || running,
        error: coordinatorConfigError,
        hint: assistantConfig ? t('aiFlow.sessionHint') : '',
        engineTitle: t('taskList.aiEngineTitle'),
        onEngineChange: (engineId) => {
          setSelectedEngine(engineId)
          setSelectedProvider('')
          setSelectedModel('')
          setSelectedFastModel('')
          setSelectedVisionModel('')
          setSelectedThinkingEffort('')
        },
        onProviderChange: (providerId) => {
          setSelectedProvider(providerId)
          setSelectedModel('')
          setSelectedFastModel('')
          setSelectedVisionModel('')
          setSelectedThinkingEffort('')
        },
        onModelChange: setSelectedModel,
        onFastModelChange: setSelectedFastModel,
        onVisionModelChange: setSelectedVisionModel,
        onThinkingEffortChange: setSelectedThinkingEffort,
        onReset: () => {
          setSelectedEngine('')
          setSelectedProvider('')
          setSelectedModel('')
          setSelectedFastModel('')
          setSelectedVisionModel('')
          setSelectedThinkingEffort('')
        },
      }}
    />
  )
}
