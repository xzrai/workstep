import { finishChatStartup } from '../../webrtc/chatStartup'
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { assistantApi } from '../../api/client'
import { taskApi } from '../../api/task'
import { ApiError } from '../../api/transport'
import { roundtableApi, type RoundtableMember } from '../../api/roundtable'
import { useGatewayProjectPermissions } from '../../hooks/useGatewayProjectPermissions'
import { useChatMessageEvents } from '../../hooks/useChatMessageEvents'
import { useCompactLayout } from '../../hooks/useCompactLayout'
import { useProjectProviders } from '../../hooks/useProjectProviders'
import { usePromptEnhance } from '../../hooks/usePromptEnhance'
import { availableCommandInputItems, CUSTOM, customValue, isCustom } from '../../utils/agui'
import { useI18n, localizeErrorDisplay } from '../../i18n'
import { useChatListStore } from '../../stores/chatSessionStore'
import { useUserSettingsStore } from '../../stores/userSettingsStore'
import { displayUserSender } from '../../utils/actorDisplay'
import { publishEngineCatalog, useCoordinatorEngines } from '../../stores/engineAvailabilityStore'
import { randomUuid } from '../../utils/uuid'
import { encodePermissionSelection, permissionSelection } from '../../utils/enginePermissions'
import { applyAssistantQuickPrompt } from '../../utils/taskQuickPrompts.js'
import AssistantChatPanel, { type AssistantChatPanelProps } from '../AssistantChatPanel'
import Button from '../Button'
import ChatSessionLinkButton from '../ChatSessionLinkButton'
import ChatSessionRenameDialog from '../ChatSessionRenameDialog'
import ComposerTargetTabs from '../ComposerTargetTabs'
import ConfirmDialog from '../ConfirmDialog'
import Icon from '../Icon'
import PendingMessageInserts from '../PendingMessageInserts'
import { ProjectActionMessages } from '../ProjectActionMessages'
import { useProjectActions } from '../useActionRuns'
import Spinner from '../Spinner'
import RoundtableBoard from './RoundtableBoard'
import RoundtableAvatar, { roundtableRole } from './RoundtableAvatar'
import RoundtableHistoryAside from './RoundtableHistoryAside'
import RoundtableMemberDialog from './RoundtableMemberDialog'
import RoundtableCreateMemberDialog from './RoundtableCreateMemberDialog'
import RoundtableTeamImport from './RoundtableTeamImport'
import RoundtableMessageRow from './RoundtableMessageRow'
import RoundtableBoardTaskDialog from './RoundtableBoardTaskDialog'
import RoundtableWelcome from './RoundtableWelcome'
import { orderRoundtableMessages } from './roundtableMessageOrder'
import { useRoundtable, useRoundtableMessages } from './useRoundtable'
import './RoundtableChat.css'

type View = 'history' | 'board'
const VIEWS: View[] = ['history', 'board']
const NO_MESSAGES: AssistantChatPanelProps['messages'] = []

// Row actions keep their identity while using the latest committed draft and session.
function useRowAction<Args extends unknown[], Result>(action: (...args: Args) => Result) {
  const current = useRef(action)
  useLayoutEffect(() => { current.current = action }, [action])
  return useCallback((...args: Args) => current.current(...args), [])
}

export default function RoundtableChat({ projectId, sessionId, title, projectName, readOnly = false, headerActions, headerDrag }: {
  projectId: string
  sessionId: string
  title?: string
  projectName?: string
  readOnly?: boolean
  headerActions?: ReactNode
  headerDrag?: AssistantChatPanelProps['headerDrag']
}) {
  const { t, locale } = useI18n()
  const compact = useCompactLayout()
  const userName = useUserSettingsStore(state => state.userName)
  const quickButtons = useChatListStore(state => state.quickButtonsByProject[projectId]) ?? []
  const quickButtonsLoading = useChatListStore(state => state.quickButtonsLoadingByProject[projectId])
  const quickButtonsError = useChatListStore(state => state.quickButtonsErrorByProject[projectId])
  const { can } = useGatewayProjectPermissions(projectId)
  const canConfigure = !readOnly && can('session.config')
  const canChat = !readOnly && can('session.chat')
  const canRunActions = !readOnly && can('action.run')
  const actions = useProjectActions(canRunActions ? projectId : undefined, sessionId)
  const canManage = !readOnly && can('session.manage')
  const { snapshot, readError, refresh, loadOlderHistory, loadHistoryMessage } = useRoundtable(projectId, sessionId, () => {
    useChatListStore.getState().refreshSessions(projectId)
  })
  useLayoutEffect(() => {
    if (snapshot || readError) finishChatStartup(sessionId)
  }, [sessionId, snapshot, readError])
  const messages = useRoundtableMessages(state => state.sessions[sessionId]?.messages) ?? NO_MESSAGES
  const rootRef = useRef<HTMLDivElement>(null)
  const composerInputRef = useRef<HTMLTextAreaElement>(null)
  const viewId = useId()
  const [view, setView] = useState<View>('history')
  const [locateId, setLocateId] = useState('')
  const locateRequest = useRef(0)
  const [input, setInput] = useState('')
  const [editingInsert, setEditingInsert] = useState<{ id: string; content: string } | null>(null)
  const [recipientId, setRecipientId] = useState('')
  const [configReopenSignal, setConfigReopenSignal] = useState(0)
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [memberId, setMemberId] = useState('')
  const [addingMember, setAddingMember] = useState(false)
  const [reset, setReset] = useState<RoundtableMember | 'all' | null>(null)
  const [resetRecipient, setResetRecipient] = useState<string | null>(null)
  const [taskTopicId, setTaskTopicId] = useState<string | null>(null)
  const [rename, setRename] = useState(false)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const { enhance, onInputChange: enhanceInputChanged, reset: resetEnhance } = usePromptEnhance({
    projectId: canChat ? projectId : undefined,
    getDraft: () => input, setDraft: setInput, onError: setError, errorMessage: t('chatSession.enhanceFailed'),
  })
  const pending = useRef(false)
  const retry = useRef({ payload: '', key: '' })
  const engines = useCoordinatorEngines()
  const [defaultEngine, setDefaultEngine] = useState('')
  const projectProviders = useProjectProviders(canConfigure ? projectId : '')
  const members = snapshot?.members ?? []
  const host = members.find(member => member.role === 'host')
  const participants = members.filter(member => member.id !== host?.id)
  const enabledHost = host?.enabled === false ? undefined : host
  const enabledParticipants = participants.filter(member => member.enabled !== false)
  const selected = enabledParticipants.find(member => member.id === recipientId)
    ?? (!enabledHost ? enabledParticipants[0] : undefined)
  const isMemberRecipient = Boolean(selected)
  const available = useMemo(() => engines.map(engine => ({
    ...engine,
    provider_protocols: engine.id === 'tau' && !isMemberRecipient ? ['openai_responses'] : engine.provider_protocols,
  })), [engines, isMemberRecipient])
  const liveMessages = useMemo(() => snapshot?.active_messages ?? (snapshot?.active_message ? [snapshot.active_message] : []),
    [snapshot?.active_messages, snapshot?.active_message])
  const activeAgentIds = new Set(liveMessages.flatMap(message => message.agent_id ? [message.agent_id] : []))
  if (snapshot?.active_agent_id) activeAgentIds.add(snapshot.active_agent_id)
  const messageHistory = useMemo(() => {
    const history = messages.filter(message => !(message.author_id === host?.id && !message.round_id
      && message.role === 'assistant' && message.content === '你想讨论什么问题？'))
    for (const live of liveMessages) {
      const index = history.findIndex(message => message.id === live.id)
      if (index !== -1) {
        history[index] = { ...live, ...history[index] }
      } else {
        const started = Date.parse(live.started_at || live.created_at || '')
        const next = history.findIndex(item => Date.parse(item.created_at || '') > started)
        history.splice(next < 0 ? history.length : next, 0, { ...live, status: 'running', author_id: live.agent_id || live.author_id })
      }
    }
    return orderRoundtableMessages(history, snapshot?.members)
  }, [messages, host?.id, liveMessages, snapshot?.members])
  const latestMessageByMember = useMemo(() => {
    const index = new Map<string, string>()
    for (const message of messages) {
      if (message.role === 'assistant' && message.author_id && !(message.author_id === host?.id && !message.round_id
        && message.content === '你想讨论什么问题？')) index.set(message.author_id, message.id)
    }
    for (const [memberId, messageId] of Object.entries(snapshot?.latest_message_by_member ?? {})) {
      index.set(memberId, messageId)
    }
    for (const live of liveMessages) {
      const memberId = live.agent_id ?? live.author_id
      if (memberId) index.set(memberId, live.id)
    }
    return index
  }, [messages, host?.id, snapshot?.latest_message_by_member, liveMessages])
  const member = members.find(person => person.id === memberId)
  const configuredMember = selected ?? enabledHost
  const configuredEngine = configuredMember?.engine ?? 'tau'
  const availableCommands = useMemo(() => {
    for (let index = messageHistory.length - 1; index >= 0; index--) {
      const message = messageHistory[index]
      if (message.author_id !== configuredMember?.id || (message.engine && message.engine !== configuredEngine)) continue
      const event = message.events?.findLast(event => isCustom(event, CUSTOM.availableCommandsUpdate))
      if (event) return availableCommandInputItems(customValue(event))
    }
    return undefined
  }, [messageHistory, configuredMember?.id, configuredEngine])
  const configuredPermission = configuredMember?.permission_mode ?? ''
  const permissionOptions = available.find(engine => engine.id === configuredEngine)?.permission_config_options ?? []
  const permissionFields = permissionOptions.map(field => ({
    key: field.id, label: field.name, category: 'mode',
    type: field.type === 'boolean' ? 'checkbox' as const : 'select' as const,
    options: field.options?.filter(option => option.value).map(option => ({ value: option.value, label: option.name })) ?? null,
    placeholder: '', help: field.description ?? '', default: field.currentValue, required: false, sensitive: false, confirm_values: [],
  }))
  const savedPermissions = permissionSelection(configuredEngine, configuredPermission)
  const permissionValues = Object.fromEntries(permissionOptions.flatMap(field => {
    const value = savedPermissions?.[field.id] ?? field.options?.find(option => option.value === configuredPermission)?.value
    return value === undefined ? [] : [[field.id, String(value)]]
  }))
  const defaultOption = available.find(item => item.id === defaultEngine && item.supports_coordinator && item.enabled !== false && item.configured && item.verified)
  const configDisabled = !canConfigure || !configuredMember || !available.length || !!busy || !!snapshot?.archived
  const saveOptions = (patch: Parameters<typeof roundtableApi.updateMember>[3]) => {
    if (!configDisabled && configuredMember) void updateMember(configuredMember, patch)
  }
  const loadMessageEvents = useChatMessageEvents(sessionId, projectId, useRoundtableMessages.getState)
  const explicitRecipientId = selected?.id
  const running = !!snapshot?.active_round_id || Boolean(!snapshot?.paused && snapshot?.rounds.some(round => round.status === 'queued'))
  const resetOnSend = canConfigure && !!configuredMember && resetRecipient === configuredMember.id
  const resetUnavailable = running || Boolean(snapshot?.rounds.some(round => round.status === 'queued')) || !!busy
  const showWelcome = view === 'history' && canChat && snapshot && !snapshot.archived && !readError &&
    !running && !snapshot.topic && !snapshot.rounds.length && !messageHistory.length
  const pendingTargetMessageId = !snapshot?.paused
    ? liveMessages.find(message => (message.agent_id ?? message.author_id) === configuredMember?.id)?.id : undefined
  const stopAction = pendingTargetMessageId ? `stop:${pendingTargetMessageId}` : ''
  const stopping = !!stopAction && busy === stopAction
  const stopSelected = canChat && !snapshot?.archived && pendingTargetMessageId
    ? () => void mutate(stopAction, () => roundtableApi.stop(sessionId, projectId, pendingTargetMessageId)) : undefined
  const draftItems = (snapshot?.drafts ?? [])
    .filter(draft => (draft.target_agent_id ?? host?.id) === configuredMember?.id)
    .map(draft => ({ ...draft, statusLabel: draft.processing ? t('roundtable.deliverySending')
      : draft.delivery_unconfirmed ? t('roundtable.deliveryUnconfirmed') : undefined }))
  const screenTitle = title || snapshot?.title || t('chatSession.title')

  useEffect(() => {
    if (!readOnly) void useChatListStore.getState().fetchQuickButtons(projectId)
  }, [projectId, readOnly])

  useEffect(() => {
    if (!canConfigure) return
    let active = true
    void assistantApi.list(projectId).then(({ assistants }) => {
      const shared = assistants.find(item => item.name === 'chat_session')
      if (active && shared) {
        publishEngineCatalog(shared.available_engines)
        setDefaultEngine(shared.configured?.engine || shared.resolved?.engine || '')
      }
    }).catch(() => undefined)
    return () => { active = false }
  }, [canConfigure, projectId])

  useEffect(() => {
    if (view !== 'history' || !locateId) return
    const nodes = rootRef.current?.querySelectorAll<HTMLElement>('[data-message-id]')
    const message = nodes && [...nodes].find(node => node.dataset.messageId === locateId)
    if (!message) return
    message.scrollIntoView({ block: 'center' })
    message.focus({ preventScroll: true })
    setLocateId('')
  }, [view, locateId, messages])

  const mutate = async (action: string, operation: () => Promise<unknown>) => {
    if (pending.current) return false
    pending.current = true
    setBusy(action)
    setError('')
    try {
      await operation()
      await refresh()
      return true
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) await refresh()
      const message = reason instanceof ApiError ? reason.rawMessage : ''
      if (message === 'Roundtable active message changed' || message === 'Roundtable draft selection changed') setError(t('roundtable.executionChanged'))
      else if (message === 'Roundtable engine does not support live insertion') setError(t('roundtable.liveInsertUnavailable'))
      else if (message === 'Roundtable member has spoken') setError(t('roundtable.memberHasSpoken'))
      else if (message === 'Roundtable member is in use') setError(t('roundtable.memberInUse'))
      else setError(reason instanceof Error ? reason.message : t('roundtable.actionFailed'))
      return false
    } finally {
      pending.current = false
      setBusy('')
    }
  }

  const choose = (next: View) => {
    setSidebarOpen(false)
    if (next === 'board') locateRequest.current += 1
    setView(next)
    rootRef.current?.querySelector<HTMLButtonElement>(`[id="${viewId}-${next}-tab"]`)?.focus()
  }
  const tabsKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
    event.preventDefault()
    choose(event.key === 'Home' ? 'history' : event.key === 'End' ? 'board' : view === 'board' ? 'history' : 'board')
  }
  const locate = (id: string) => {
    const request = ++locateRequest.current
    if (messageHistory.some(message => message.id === id)) {
      setLocateId(id)
      setView('history')
      return
    }
    void loadHistoryMessage(id).then(found => {
      if (found && request === locateRequest.current) {
        setLocateId(id)
        setView('history')
      }
    })
  }
  const updateMember = (target: RoundtableMember, patch: Parameters<typeof roundtableApi.updateMember>[3]) =>
    mutate('member', () => roundtableApi.updateMember(sessionId, projectId, target, patch))

  const send = async (contentOverride?: string, draftId?: string, targetAgentId?: string) => {
    if (pending.current || !canChat || snapshot?.archived || !snapshot || !configuredMember) return false
    if (targetAgentId && !members.some(member => member.id === targetAgentId && member.enabled !== false)) return false
    const entered = input
    const content = contentOverride ?? entered
    if (!content.trim() && !draftId) return false
    const shouldReset = !draftId && !targetAgentId && resetOnSend
    if (shouldReset && resetUnavailable) return false
    const payload = draftId ? { draft_id: draftId } : {
      content, target_agent_id: targetAgentId ?? explicitRecipientId, immediate: true as const,
      ...(shouldReset ? { reset_session: true } : {}),
    }
    const fingerprint = JSON.stringify([sessionId, payload])
    if (retry.current.payload !== fingerprint) retry.current = { payload: fingerprint, key: draftId || randomUuid() }
    const key = retry.current.key
    const sent = await mutate('send', () => roundtableApi.send(sessionId, projectId, payload, key))
    if (sent) {
      retry.current = { payload: '', key: '' }
      if (shouldReset) setResetRecipient(current => current === configuredMember.id ? null : current)
      if (!draftId && content === entered) setInput(current => current === entered ? '' : current)
      resetEnhance()
    }
    return sent
  }

  const locateFromRow = useRowAction((id: string) => { setSidebarOpen(false); locate(id) })
  const sendFromRow = useRowAction((content: string, authorId?: string) => send(content, undefined, authorId))
  const recoverFromRow = useRowAction((id: string, roundId?: string | null) => {
    void mutate(`resume:${id}`, () => roundtableApi.resume(sessionId, projectId, roundId))
  })
  const respondFromRow = useCallback(async (interactionId: string, response: Record<string, unknown>) => {
    await taskApi.respondInteraction(interactionId, response, projectId)
  }, [projectId])

  const changeVisibleDrafts = (action: 'send' | 'clear' | 'reorder', from?: number, to?: number) => {
    if (!configuredMember || !canChat || snapshot?.archived || !draftItems.length) return
    const ids = draftItems.map(item => item.id)
    if (action === 'send') {
      const payload = { draft_ids: ids, target_agent_id: configuredMember.id }
      const fingerprint = JSON.stringify([sessionId, payload])
      if (retry.current.payload !== fingerprint) retry.current = { payload: fingerprint, key: randomUuid() }
      const key = retry.current.key
      void mutate('send', () => roundtableApi.send(sessionId, projectId, payload, key)).then(sent => {
        if (sent && retry.current.key === key) retry.current = { payload: '', key: '' }
      })
      return
    }
    if (from !== undefined && to !== undefined) ids.splice(to, 0, ids.splice(from, 1)[0])
    void mutate('draft', () => roundtableApi.changeDrafts(sessionId, projectId, action, configuredMember.id, ids))
  }

  const onInputChange = useCallback((value: string) => { setInput(value); enhanceInputChanged(value); setError('') }, [setInput, enhanceInputChanged, setError])
  const activateMemberComposer = (id: string) => {
    setRecipientId(id)
    setMemberId('')
    setSidebarOpen(false)
  }
  const mentionMember = (id: string) => {
    activateMemberComposer(id)
    setView('history')
    requestAnimationFrame(() => composerInputRef.current?.focus({ preventScroll: true }))
  }
  const configureMember = (id: string) => {
    activateMemberComposer(id)
    setConfigReopenSignal(signal => signal + 1)
  }
  const placeholder = pendingTargetMessageId ? t('roundtable.livePlaceholder')
    : showWelcome && !selected ? t('roundtable.welcomePlaceholder') : t('roundtable.placeholder')
  const copy = useMemo(() => ({
    emptyIntro: '', thinking: t('bubble.thinking'), me: t('roundtable.me'), meInitials: t('roundtable.me'),
    agent: t('roundtable.coordinator'), agentInitials: <Icon name="bot" />,
    placeholder, fullPrompt: t('aiFlow.fullPrompt'), closePrompt: t('aiFlow.closePrompt'),
  }), [t, placeholder])

  const result = snapshot?.rounds.find(round => round.id === snapshot.last_finished_round_id)
    ?? snapshot?.rounds.at(-1)
  const legacyErrorLabels: Record<string, string> = {
    roundtable_provider: t('roundtable.providerRequired'),
    roundtable_rate_limit: t('roundtable.rateLimit'),
    roundtable_provider_balance: t('roundtable.providerBalance'),
    roundtable_engine: t('roundtable.actionFailed'),
    roundtable_result: '',
    roundtable_coordinator_reply_format: t('roundtable.replyFormatError'),
    roundtable_budget: t('roundtable.budgetReached'),
    roundtable_member_disabled: t('roundtable.disabled'),
  }
  const roundIssues = result?.status === 'partial' ? (snapshot?.topic?.assignments ?? [])
    .filter(assignment => assignment.issue?.round_id === result.id) : []
  const unresolvedIssues = roundIssues.filter(assignment =>
    !assignment.resolved_by_reassignment || assignment.issue?.reason !== 'interrupted')
  const failedAssignments = unresolvedIssues.flatMap(assignment => {
    if (!assignment.issue) return []
    const person = members.find(candidate => candidate.id === assignment.agent_id)
    return person ? [`${person.name} · ${t(`roundtable.assignmentIssue.${assignment.issue.reason}`)}`] : []
  })
  const errorCode = result?.error
  const resultError = running ? '' : errorCode && !Object.hasOwn(legacyErrorLabels, errorCode)
    ? errorCode
    : [errorCode && legacyErrorLabels[errorCode], ...failedAssignments].filter(Boolean).join(' · ')
  const targetByMessage = new Map(snapshot?.rounds.map(round => [round.message_id, round]))
  const quickPrompts = snapshot?.archived || readOnly ? [] : quickButtons
    .filter(button => button.enabled !== false && (button.kind === 'display' || (button.kind === 'action' ? canRunActions : canChat)))
    .map(button => ({
      id: button.id, label: button.label, prompt: button.prompt, content: button.content, kind: button.kind || 'prompt',
      disabled: !snapshot || !!quickButtonsLoading || !!quickButtonsError || (button.kind === 'action'
        ? actions.busy || actions.activeActionIds.includes(button.action_id || button.id)
        : button.kind !== 'display' && !!busy),
    }))
  const topic = snapshot?.topic
  const boardContent = topic?.board || topic?.summary || ''
  const canCreateTask = !readOnly && !snapshot?.archived && can('task.create') && !!boardContent.trim()
  const boardProps = { execution: snapshot, projectId, topic: topic ?? null, members, onLocate: locate,
    onCreateTask: canCreateTask && topic ? () => setTaskTopicId(topic.id) : undefined }


  return <div ref={rootRef} className="roundtable-chat">
    <AssistantChatPanel
      projectId={projectId}
      sessionId={sessionId}
      title={screenTitle}
      headerDrag={headerDrag}
      onTitleDoubleClick={canManage ? () => setRename(true) : undefined}
      headerActions={<div className="roundtable-header-actions">
        {projectName && <ChatSessionLinkButton projectName={projectName} sessionId={sessionId} />}
        {headerActions}
      </div>}
      headerContext={<div className="roundtable-toolbar" onKeyDown={event => { if (event.key === 'Escape') setSidebarOpen(false) }}>
        <div className="roundtable-toolbar-navigation">
          <div role="tablist" aria-label={t('roundtable.title')} className="roundtable-view-tabs" onKeyDown={tabsKey}>
            {VIEWS.map(option => <button key={option} id={`${viewId}-${option}-tab`} type="button" role="tab"
              aria-label={t(`roundtable.${option}`)}
              aria-selected={view === option} aria-controls={`${viewId}-${option}-panel`}
              tabIndex={view === option ? 0 : -1} onClick={() => choose(option)}>
              <Icon name={option === 'history' ? 'messages-square' : 'clipboard-list'} />
              <span>{t(`roundtable.${option}`)}</span>
            </button>)}
          </div>
          <Button size="sm" variant="ghost" className="roundtable-sidebar-toggle"
            aria-controls={`${viewId}-sidebar`} aria-expanded={sidebarOpen} onClick={() => setSidebarOpen(open => !open)}>
            {t('roundtable.members')}<Icon name="chevron-down" />
          </Button>
        </div>
        <div className="roundtable-toolbar-actions">
          {snapshot && (snapshot.paused || snapshot.resume_from_round_id) && !running && canChat && !snapshot.archived && <Button size="sm" aria-label={t('roundtable.resume')} loading={busy === 'resume'}
            onClick={() => void mutate('resume', () => roundtableApi.resume(sessionId, projectId, snapshot.resume_from_round_id))}>
            <Icon name="play" /><span className="roundtable-toolbar-text">{t('roundtable.resume')}</span></Button>}
          {stopSelected && <Button size="sm" aria-label={t('roundtable.stop')} loading={stopping} onClick={stopSelected}>
            <Icon name="square" /><span className="roundtable-toolbar-text">{t('roundtable.stop')}</span></Button>}
          {canConfigure && snapshot && !snapshot.archived && <Button size="sm" variant="ghost"
            aria-label={t('roundtable.resetAll')} title={t('roundtable.resetAll')}
            aria-haspopup="dialog" disabled={running} onClick={() => setReset('all')}>
            <Icon name="eraser" /><span className="roundtable-toolbar-text">{t('roundtable.resetAll')}</span>
          </Button>}
        </div>
      </div>}
      historyPanel={{ id: `${viewId}-history-panel`, labelledBy: `${viewId}-history-tab` }}
      alternateHistory={view === 'board' ? <div className="roundtable-board-panel" id={`${viewId}-board-panel`}
        role="tabpanel" aria-labelledby={`${viewId}-board-tab`}>
        {snapshot ? <RoundtableBoard {...boardProps} question={messages.findLast(message => message.author_id === host?.id && message.role === 'assistant')?.content}
          onExample={canChat && !snapshot.archived && !running && !busy ? text => { setView('history'); void send(text) } : undefined} /> : !readError && <div className="roundtable-loading" role="status"><Spinner />{t('roundtable.loading')}</div>}
      </div> : undefined}
      actionRuns={actions.runs}
      onStopAction={runId => { void actions.stop(runId) }}
      quickPromptsLabel={t('chatSession.quickPromptsLabel')}
      quickPrompts={quickPrompts}
      onQuickPromptItemSelect={item => {
        const button = quickButtons.find(candidate => candidate.id === item.id)
        if (!button || item.disabled || button.kind === 'display') return
        if (button.kind === 'action') { setView('history'); void actions.run(button); return }
        if (button.immediate_send) { setView('history'); void send(button.prompt); return }
        onInputChange(applyAssistantQuickPrompt(input, button.prompt))
      }}
      historyAside={<RoundtableHistoryAside id={`${viewId}-sidebar`} expanded={sidebarOpen} members={members}
        activeAgentIds={activeAgentIds} coordinator={copy.agent}
        board={view === 'history' && snapshot?.topic ? <RoundtableBoard {...boardProps} /> : undefined}
        latestMessageByMember={latestMessageByMember} onLocate={locate}
        onAdd={canConfigure && host && !snapshot?.archived && members.length < 12 && !busy ? () => setAddingMember(true) : undefined}
        memberActions={canConfigure && host && !snapshot?.archived ? <RoundtableTeamImport key={sessionId}
          projectId={projectId} sessionId={sessionId} disabled={!!busy || members.length >= 12} onImported={refresh} /> : undefined}
        onSettings={setMemberId} />}
      afterMessages={showWelcome ? <RoundtableWelcome key={sessionId} disabled={busy === 'send'} onPick={prompt => {
        onInputChange(applyAssistantQuickPrompt(input, prompt))
        composerInputRef.current?.focus()
      }} /> : view === 'history' && !snapshot && !readError ? <div className="roundtable-history-end">
        <div className="roundtable-loading" role="status"><Spinner />{t('roundtable.loading')}</div>
      </div> : undefined}
      historyLayout="task"
      renderHistoryMessage={(message, { onViewPrompt, onSendToInput }) => {
        const round = targetByMessage.get(message.id)
        const target = members.find(person => person.id === (message.target_agent_id ?? round?.target_agent_id))
        const targetName = (target?.role === 'host' ? copy.agent : target?.name) ?? (message.target_user_name != null
          ? displayUserSender(message.target_user_name, userName, copy.me, copy.me)
          : undefined)
        const sender = message.role === 'user'
          ? displayUserSender(message.author_name, userName, copy.me, t('aiFlow.historicalUser'))
          : message.author_id === host?.id ? copy.agent : message.author_name || copy.agent
        const canRespond = canChat && !snapshot?.archived && members.some(member => member.id === message.author_id && member.enabled !== false)
        const canRecover = canRespond && !running && (!busy || busy === `resume:${message.id}`) && message.round_id === snapshot?.resume_from_round_id
          && latestMessageByMember.get(message.author_id!) === message.id
        return <RoundtableMessageRow message={message} sender={sender} recipient={targetName} locale={locale}
          compact={compact}
          coordinatorTarget={message.role === 'user' && (!target || target.role === 'host')}
          projectId={projectId} sessionId={sessionId} appearance={members.find(person => person.id === message.author_id)} memberRole={members.find(person => person.id === message.author_id)?.role}
          onLocate={locateFromRow}
          replyFormatError={message.role === 'user' && !round?.target_agent_id && round?.status === 'partial' &&
            (round.error === 'roundtable_coordinator_reply_format' || /^1 validation error for ModelResult\s+Invalid JSON:/.test(round.error ?? ''))}
          stale={round?.status === 'stale'}
          loadMessageEvents={loadMessageEvents}
          onViewPrompt={onViewPrompt}
          onSendToInput={canChat && !snapshot?.archived ? onSendToInput : undefined}
          onMemberReply={canRespond ? sendFromRow : undefined}
          onRecover={canRecover ? recoverFromRow : undefined}
          recovering={busy === `resume:${message.id}`}
          onInteractionRespond={canRespond && (message.status === 'running' || message.status === 'stopped')
            ? respondFromRow : undefined} />
      }}
      readOnly={readOnly || !!snapshot?.archived}
      connectorsEnabled={canConfigure}
      enhance={enhance}
      availableCommands={availableCommands}
      memberDrafts
      running={running}
      composerRunning={!!pendingTargetMessageId}
      stopping={stopping}
      hideHeaderStatus
      allowSendWhileRunning
      composerDisabled={!canChat || !snapshot || !configuredMember || !!snapshot.archived || busy === 'send' || (resetOnSend && resetUnavailable)}
      messages={messageHistory}
      onLoadOlderHistory={loadOlderHistory}
      input={input}
      copy={copy}
      locale={locale}
      attachmentPrefix="roundtable"
      onAttachmentError={setError}
      sendError={localizeErrorDisplay(error || readError || '') || resultError}
      onSend={content => void send(content)}
      onSendContent={(content) => send(content)}
      onInputChange={onInputChange}
      composerInputRef={composerInputRef}
      onStop={stopSelected}
      inputMentions={{
        options: members.filter(person => person.enabled !== false).map(person => ({
          id: person.id, label: person.role === 'host' ? copy.agent : person.name,
          icon: <RoundtableAvatar appearance={person} role={person.role} name={person.name} compact />,
        })),
        menuLabel: t('roundtable.recipients'), onSelect: setRecipientId,
      }}
      resetStep={canConfigure && configuredMember && !snapshot?.archived ? {
        active: resetOnSend,
        disabled: !resetOnSend && resetUnavailable,
        label: t('chatInput.resetSession'),
        title: isMemberRecipient ? t('roundtable.resetMember') : t('chatInput.resetSessionTitle'),
        onChange: active => setResetRecipient(active ? configuredMember.id : null),
      } : undefined}
      config={{
        projectId, engines: available, engine: configuredEngine, defaultEngine: defaultOption?.id || configuredEngine,
        error: configuredEngine === 'tau' && !isMemberRecipient && available.some(engine => engine.id === 'tau')
          && !projectProviders.some(provider => provider.enabled && (provider.protocols ?? [provider.protocol]).includes('openai_responses'))
          ? t('roundtable.providerRequired') : undefined,
        model: configuredMember?.model ?? '', providerId: configuredMember?.provider_id ?? '', fastModel: configuredMember?.fast_model ?? '',
        visionModel: configuredMember?.vision_model ?? '', showVision: true,
        thinkingEffort: configuredMember?.thinking_effort ?? '', serviceTier: configuredMember?.service_tier ?? '',
        providers: projectProviders, disabled: configDisabled, reopenSignal: configReopenSignal,
        allowDefault: Boolean(defaultOption), requireCoordinator: true, saving: busy === 'member',
        permissionFields, stepValues: permissionValues,
        onStepFieldChange: (key, value) => {
          const values: Record<string, string | boolean> = {}
          for (const field of permissionOptions) {
            const next = field.id === key ? value : permissionValues[field.id]
            if (next !== undefined && next !== '') values[field.id] = field.type === 'boolean' ? next === 'true' : next
          }
          saveOptions({ permission_mode: Object.keys(values).length ? encodePermissionSelection(configuredEngine, values) : null })
        },
        onEngineChange: value => {
          const engine = value || defaultOption?.id
          if (engine && engine !== configuredEngine) saveOptions({ engine })
        },
        onModelChange: model => saveOptions({ model: model || null }),
        onProviderChange: provider_id => saveOptions({ provider_id: provider_id || null }),
        onFastModelChange: value => saveOptions({ fast_model: value || null }),
        onVisionModelChange: value => saveOptions({ vision_model: value || null }),
        onThinkingEffortChange: value => saveOptions({ thinking_effort: value || null }),
        onServiceTierChange: value => saveOptions({ service_tier: value || null }),
        onReset: configDisabled ? undefined : () => saveOptions({ engine: defaultOption?.id || configuredEngine, provider_id: null,
          model: null, fast_model: null, vision_model: null, thinking_effort: null, service_tier: null, permission_mode: null }),
      }}
      composerTargets={
        <div className="task-chat-target-picker">
          <ComposerTargetTabs className="roundtable-recipients" label={t('roundtable.recipients')}
            selectedId={selected?.id ?? ''} onSelect={setRecipientId} targets={[
              ...(enabledHost ? [{
                id: '', label: copy.agent, coordinator: true, status: host && activeAgentIds.has(host.id) && <Spinner />,
              }] : []),
              ...enabledParticipants.map(person => ({
                id: person.id, label: person.name, title: person.name, role: roundtableRole(person.role, person.name),
                color: 'var(--roundtable-role-color, var(--accent))', status: activeAgentIds.has(person.id) && <Spinner />,
              })),
            ]} />
        </div>
      }
      composerOverlay={<PendingMessageInserts projectId={projectId} items={draftItems}
        sendingIds={draftItems.filter(draft => draft.processing).map(draft => draft.id)}
        editingId={editingInsert?.id} editingContent={editingInsert?.content}
        onEditStart={item => setEditingInsert({ id: item.id, content: item.content })}
        onEditingContentChange={content => setEditingInsert(current => current && { ...current, content })}
        onEditCancel={() => setEditingInsert(null)}
        onEditSave={async id => {
          const content = editingInsert?.content.trim()
          if (content && await mutate('draft', () => roundtableApi.editDraft(sessionId, projectId, id, content))) {
            setEditingInsert(null)
          }
        }}
        disabled={!canChat || !!busy || !!snapshot?.archived}
        title={t('taskDetail.insertMessages')} titleTooltip={t('taskDetail.insertMessages')}
        sendLabel={t('chatInput.send')}
        onSend={item => { void send(undefined, item.id) }}
        onSendAll={() => changeVisibleDrafts('send')}
        onClear={() => changeVisibleDrafts('clear')}
        onReorder={(from, to) => changeVisibleDrafts('reorder', from, to)}
        reorderHint={t('taskDetail.insertReorderHint')}
        onRemove={id => void mutate('draft', () => roundtableApi.removeDraft(sessionId, projectId, id))}
      />}
    />

    {canRunActions && !snapshot?.archived && <ProjectActionMessages state={actions} />}
    {addingMember && canConfigure && host && !snapshot?.archived && <RoundtableCreateMemberDialog
      projectId={projectId} sessionId={sessionId} defaults={host} memberNames={members.map(member => member.name)} engines={engines} providers={projectProviders}
      onClose={() => setAddingMember(false)} onCreated={async id => { await refresh(); setAddingMember(false); setRecipientId(id) }} />}
    {member && <RoundtableMemberDialog key={member.id} projectId={projectId} member={member.role === 'host' ? { ...member, name: copy.agent } : member} canConfigure={canConfigure && !snapshot?.archived}
      otherNames={members.filter(person => person.id !== member.id).map(person => person.name)}
      saving={busy === 'member'} onSave={(target, patch) => updateMember(target, patch)}
      onDelete={canConfigure && !snapshot?.archived && member.can_delete ? () => mutate('member', () => roundtableApi.deleteMember(sessionId, projectId, member.id)) : undefined}
      onMention={member.enabled !== false && canChat && !snapshot?.archived && busy !== 'send' ? () => mentionMember(member.id) : undefined}
      onModelSettings={canChat && canConfigure && !snapshot?.archived ? () => configureMember(member.id) : undefined}
      modelSettingsDisabled={!available.length || !!busy}
      onClose={() => setMemberId('')} onReset={setReset} />}
    {reset && <ConfirmDialog open zIndex={2001} title={t(reset === 'all' ? 'roundtable.resetAll' : 'roundtable.resetMember')}
      confirmText={t('common.confirm')} loading={busy === 'reset'} onCancel={() => { if (busy !== 'reset') setReset(null) }}
      onConfirm={() => void mutate('reset', () => roundtableApi.reset(sessionId, projectId, reset === 'all' ? undefined : reset)).then(ok => { if (ok) setReset(null) })} />}
    {canCreateTask && topic && taskTopicId === topic.id && <RoundtableBoardTaskDialog
      projectId={projectId} sessionId={sessionId} topicId={topic.id} title={topic.title}
      content={boardContent} onClose={() => setTaskTopicId(null)} />}
    {rename && <ChatSessionRenameDialog projectId={projectId} sessionId={sessionId} title={screenTitle}
      onRenamed={() => { setRename(false); void refresh() }} onClose={() => setRename(false)} />}
  </div>
}
