import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { assistantApi } from '../../api/client'
import { taskApi } from '../../api/task'
import { ApiError } from '../../api/transport'
import { roundtableApi, type RoundtableEntry, type RoundtableMember } from '../../api/roundtable'
import { useGatewayProjectPermissions } from '../../hooks/useGatewayProjectPermissions'
import { useChatMessageEvents } from '../../hooks/useChatMessageEvents'
import { useCompactLayout } from '../../hooks/useCompactLayout'
import { useProjectProviders } from '../../hooks/useProjectProviders'
import { useI18n, localizeErrorDisplay } from '../../i18n'
import { useChatListStore } from '../../stores/chatSessionStore'
import { useUserSettingsStore } from '../../stores/userSettingsStore'
import { displayUserSender } from '../../utils/actorDisplay'
import { publishEngineCatalog, useCoordinatorEngines } from '../../stores/engineAvailabilityStore'
import { randomUuid } from '../../utils/uuid'
import { applyAssistantQuickPrompt } from '../../utils/taskQuickPrompts.js'
import AssistantChatPanel, { type AssistantChatPanelProps } from '../AssistantChatPanel'
import Button from '../Button'
import ChatSessionLinkButton from '../ChatSessionLinkButton'
import ChatSessionRenameDialog from '../ChatSessionRenameDialog'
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
import RoundtableMessageRow from './RoundtableMessageRow'
import RoundtablePlanDialog from './RoundtablePlanDialog'
import { orderRoundtableMessages } from './roundtableMessageOrder'
import { useRoundtable, useRoundtableMessages } from './useRoundtable'
import './RoundtableChat.css'

type View = 'history' | 'board'
const VIEWS: View[] = ['history', 'board']
const NO_MESSAGES: AssistantChatPanelProps['messages'] = []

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
  const [reset, setReset] = useState<RoundtableMember | 'all' | null>(null)
  const [plan, setPlan] = useState<RoundtableEntry | null>(null)
  const [rename, setRename] = useState(false)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const pending = useRef(false)
  const retry = useRef({ payload: '', key: '' })
  const engines = useCoordinatorEngines()
  const [defaultEngine, setDefaultEngine] = useState('')
  const projectProviders = useProjectProviders(canConfigure ? projectId : '')
  const members = snapshot?.members ?? []
  const host = members.find(member => member.role === 'host')
  const participants = members.filter(member => member.id !== host?.id)
  const selected = participants.find(member => member.id === recipientId)
  const isMemberRecipient = Boolean(selected)
  const available = useMemo(() => engines.map(engine => ({
    ...engine,
    supports_coordinator: engine.id === 'tau' || Boolean(engine.permission_modes?.includes('read-only')
      && engine.permission_modes.includes('workspace-write')),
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
      if (!history.some(message => message.id === live.id)) {
        history.push({ ...live, status: 'running', author_id: live.agent_id || live.author_id })
      }
    }
    return orderRoundtableMessages(history)
  }, [messages, host?.id, liveMessages])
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
  const configuredMember = selected ?? host
  const configuredEngine = configuredMember?.engine ?? 'tau'
  const defaultOption = available.find(item => item.id === defaultEngine && item.supports_coordinator && item.enabled !== false && item.configured && item.verified)
  const configDisabled = !canConfigure || !configuredMember || !available.length || !!busy || !!snapshot?.archived
  const saveOptions = (patch: Parameters<typeof roundtableApi.updateMember>[3]) => {
    if (!configDisabled && configuredMember) void updateMember(configuredMember, patch)
  }
  const loadMessageEvents = useChatMessageEvents(sessionId, projectId, useRoundtableMessages.getState)
  const explicitRecipientId = members.find(person => person.id === recipientId)?.id
  const running = !!snapshot?.active_round_id || Boolean(!snapshot?.paused && snapshot?.rounds.some(round => round.status === 'queued'))
  const pendingTargetMessageId = snapshot?.active_round_id && !snapshot.paused
    ? liveMessages.find(message => message.agent_id === configuredMember?.id)?.id : undefined
  const draftItems = (snapshot?.drafts ?? [])
    .filter(draft => (draft.target_agent_id ?? host?.id) === configuredMember?.id)
    .map(draft => ({ ...draft, statusLabel: draft.delivery_unconfirmed ? t('roundtable.deliveryUnconfirmed') : undefined }))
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

  const send = async (contentOverride?: string, draftId?: string) => {
    if (pending.current || !canChat || snapshot?.archived || !snapshot) return false
    const entered = input
    const content = (contentOverride ?? entered).trim()
    if (!content && !draftId) return false
    const payload = draftId ? { draft_id: draftId } : {
      content, target_agent_id: explicitRecipientId, pending_for_message_id: pendingTargetMessageId,
    }
    const fingerprint = JSON.stringify([sessionId, configuredMember?.id, draftId, content])
    if (retry.current.payload !== fingerprint) retry.current = { payload: fingerprint, key: draftId || randomUuid() }
    const key = retry.current.key
    const sent = await mutate('send', () => roundtableApi.send(sessionId, projectId, payload, key))
    if (sent) {
      retry.current = { payload: '', key: '' }
      if (!draftId && content === entered.trim()) setInput(current => current === entered ? '' : current)
    }
    return sent
  }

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

  const onInputChange = useCallback((value: string) => { setInput(value); setError('') }, [])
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
  const copy = useMemo(() => ({
    emptyIntro: '', thinking: t('bubble.thinking'), me: t('roundtable.me'), meInitials: t('roundtable.me'),
    agent: t('roundtable.coordinator'), agentInitials: <Icon name="bot" />,
    placeholder: pendingTargetMessageId ? t('taskDetail.coordinatorProcessing') : t('roundtable.placeholder'), fullPrompt: t('aiFlow.fullPrompt'), closePrompt: t('aiFlow.closePrompt'),
  }), [t, pendingTargetMessageId])

  const queued = snapshot?.rounds.filter(round => round.status === 'queued').length ?? 0
  const result = snapshot?.rounds.find(round => round.id === (snapshot.resume_from_round_id ?? snapshot.last_finished_round_id))
    ?? snapshot?.rounds.at(-1)
  const errorLabels: Record<string, string> = {
    roundtable_provider: t('roundtable.providerRequired'),
    roundtable_rate_limit: t('roundtable.rateLimit'),
    roundtable_provider_balance: t('roundtable.providerBalance'),
    roundtable_engine: t('roundtable.actionFailed'),
    roundtable_result: t('roundtable.partialResult'),
    roundtable_budget: t('roundtable.budgetReached'),
  }
  const failedAssignments = result?.status === 'partial' ? (snapshot?.topic?.assignments ?? []).flatMap(assignment => {
    if (!assignment.issue || assignment.issue.round_id !== result.id) return []
    const person = members.find(candidate => candidate.id === assignment.agent_id)
    return person ? [`${person.name} · ${t(`roundtable.assignmentIssue.${assignment.issue.reason}`)}`] : []
  }) : []
  const resultError = !running && result && (result.error || result.status === 'partial')
    ? [result.error ? errorLabels[result.error] ?? result.error : t('roundtable.partialResult'), ...failedAssignments].join(' · ')
    : ''
  const targetByMessage = new Map(snapshot?.rounds.map(round => [round.message_id, round]))
  const historicalPlans = [
    ...(snapshot?.topic?.plan ? [snapshot.topic.plan] : []),
    ...(snapshot?.topic?.past_plans ?? []),
    ...(snapshot?.topic?.entries.filter(entry => entry.kind === 'plan') ?? []),
  ]
  const quickPrompts = snapshot?.archived || readOnly ? [] : quickButtons
    .filter(button => button.enabled !== false && (button.kind === 'display' || (button.kind === 'action' ? canRunActions : canChat)))
    .map(button => ({
      id: button.id, label: button.label, prompt: button.prompt, content: button.content, kind: button.kind || 'prompt',
      disabled: !snapshot || !!quickButtonsLoading || !!quickButtonsError || (button.kind === 'action'
        ? actions.busy || actions.activeActionIds.includes(button.action_id || button.id)
        : button.kind !== 'display' && !!busy),
    }))
  const boardProps = { projectId, topic: snapshot?.topic ?? null, members, activeAgentIds, onLocate: locate, onPlan: setPlan }
  const currentPlan = snapshot?.topic?.plan ?? snapshot?.topic?.entries.find(entry => entry.kind === 'plan')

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
          {running && canChat && <Button size="sm" aria-label={t('roundtable.stop')} loading={busy === 'stop'}
            onClick={() => void mutate('stop', () => roundtableApi.stop(sessionId, projectId))}>
            <Icon name="square" /><span className="roundtable-toolbar-text">{t('roundtable.stop')}</span></Button>}
          {currentPlan && <Button size="sm" variant="ghost" className="roundtable-toolbar-subtle" aria-label={t('roundtable.plan')} onClick={() => setPlan({ ...currentPlan, kind: 'plan' })}>
            <Icon name="file" /><span>{t('roundtable.plan')}</span>
          </Button>}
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
        onSettings={setMemberId} />}
      afterMessages={view === 'history' && !snapshot && !readError ? <div className="roundtable-history-end">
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
        const published = historicalPlans.find(item => item.id === message.id)
        return <RoundtableMessageRow message={message} sender={sender} recipient={targetName} locale={locale}
          compact={compact}
          coordinatorTarget={message.role === 'user' && (!target || target.role === 'host')}
          projectId={projectId} sessionId={sessionId} memberRole={members.find(person => person.id === message.author_id)?.role}
          onLocate={id => { setSidebarOpen(false); locate(id) }}
          stale={round?.status === 'stale'}
          loadMessageEvents={loadMessageEvents}
          onViewPrompt={onViewPrompt}
          onSendToInput={canChat && !snapshot?.archived ? onSendToInput : undefined}
          onInteractionRespond={canChat && !snapshot?.archived && message.status === 'running'
            ? async (interactionId, response) => { await taskApi.respondInteraction(interactionId, response, projectId) } : undefined}
          onPlan={published ? () => setPlan({ ...published, kind: 'plan' }) : undefined} />
      }}
      textOnly
      readOnly={readOnly || !!snapshot?.archived}
      memberDrafts
      running={running}
      stopping={busy === 'stop'}
      hideHeaderStatus
      allowSendWhileRunning
      composerDisabled={!canChat || !snapshot || !!snapshot.archived || busy === 'send'}
      messages={messageHistory}
      onLoadOlderHistory={loadOlderHistory}
      input={input}
      copy={copy}
      locale={locale}
      attachmentPrefix="roundtable"
      sendError={localizeErrorDisplay(error || readError || resultError || '')}
      onSend={content => void send(content)}
      onSendContent={(content) => send(content)}
      onInputChange={onInputChange}
      composerInputRef={composerInputRef}
      onStop={() => void mutate('stop', () => roundtableApi.stop(sessionId, projectId))}
      inputMentions={{
        options: members.map(person => ({
          id: person.id, label: person.role === 'host' ? copy.agent : person.name,
          icon: <RoundtableAvatar role={person.role} name={person.name} compact />,
        })),
        menuLabel: t('roundtable.recipients'), buttonLabel: t('roundtable.mention'), onSelect: setRecipientId,
      }}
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
          model: null, fast_model: null, vision_model: null, thinking_effort: null, service_tier: null }),
      }}
      composerStatus={queued > 0 ? <div className="roundtable-muted" role="status">{t('roundtable.queued', { count: queued })}</div> : undefined}
      composerTargets={
        <div className="roundtable-composer-heading">
          <div className="roundtable-recipients" role="group" aria-label={t('roundtable.recipients')}>
            <Button size="sm" type="button" data-role="host" aria-pressed={!selected} onClick={() => setRecipientId('')}>
              {host && activeAgentIds.has(host.id) && <Spinner />}
              {copy.agent}
            </Button>
            {participants.map(person => <Button key={person.id} size="sm" type="button" data-role={roundtableRole(person.role, person.name)}
              aria-pressed={person.id === selected?.id} onClick={() => setRecipientId(person.id)}>
              {activeAgentIds.has(person.id) && <Spinner />}
              {person.name}
            </Button>)}
          </div>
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
    {member && <RoundtableMemberDialog key={member.id} projectId={projectId} member={member.role === 'host' ? { ...member, name: copy.agent } : member} canConfigure={canConfigure && !snapshot?.archived}
      saving={busy === 'member'} onSave={(target, prompt) => updateMember(target, { prompt })}
      onMention={canChat && !snapshot?.archived && busy !== 'send' ? () => mentionMember(member.id) : undefined}
      onModelSettings={canChat && canConfigure && !snapshot?.archived ? () => configureMember(member.id) : undefined}
      modelSettingsDisabled={!available.length || !!busy}
      onClose={() => setMemberId('')} onReset={setReset} />}
    {reset && <ConfirmDialog open zIndex={2001} title={t(reset === 'all' ? 'roundtable.resetAll' : 'roundtable.resetMember')}
      confirmText={t('common.confirm')} loading={busy === 'reset'} onCancel={() => { if (busy !== 'reset') setReset(null) }}
      onConfirm={() => void mutate('reset', () => roundtableApi.reset(sessionId, projectId, reset === 'all' ? undefined : reset)).then(ok => { if (ok) setReset(null) })} />}
    {plan && <RoundtablePlanDialog projectId={projectId} sessionId={sessionId} entry={plan} readOnly={readOnly || !!snapshot?.archived}
      onClose={() => setPlan(null)} />}
    {rename && <ChatSessionRenameDialog projectId={projectId} sessionId={sessionId} title={screenTitle}
      onRenamed={() => { setRename(false); void refresh() }} onClose={() => setRename(false)} />}
  </div>
}
