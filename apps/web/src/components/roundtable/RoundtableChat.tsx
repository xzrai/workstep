import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { assistantApi } from '../../api/client'
import { roundtableApi, type RoundtableEntry, type RoundtableMember } from '../../api/roundtable'
import { useGatewayProjectPermissions } from '../../hooks/useGatewayProjectPermissions'
import { useProjectProviders } from '../../hooks/useProjectProviders'
import { useI18n, localizeErrorDisplay } from '../../i18n'
import { useChatListStore } from '../../stores/chatSessionStore'
import { useUserSettingsStore } from '../../stores/userSettingsStore'
import { displayUserSender } from '../../utils/actorDisplay'
import { publishEngineCatalog, useCoordinatorEngines } from '../../stores/engineAvailabilityStore'
import { clearDraft } from '../../utils/chatDraft'
import { randomUuid } from '../../utils/uuid'
import { applyAssistantQuickPrompt } from '../../utils/taskQuickPrompts.js'
import AssistantChatPanel, { type AssistantChatPanelProps } from '../AssistantChatPanel'
import Button from '../Button'
import ChatSessionLinkButton from '../ChatSessionLinkButton'
import ChatSessionRenameDialog from '../ChatSessionRenameDialog'
import ConfirmDialog from '../ConfirmDialog'
import FloatingMenu, { useFloatingMenu } from '../FloatingMenu'
import Icon from '../Icon'
import PendingMessageInserts from '../PendingMessageInserts'
import { ProjectActionMessages } from '../ProjectActionMessages'
import { useProjectActions } from '../useActionRuns'
import Spinner from '../Spinner'
import StatusBadge from '../StatusBadge'
import RoundtableBoard from './RoundtableBoard'
import RoundtableAvatar, { roundtableRole } from './RoundtableAvatar'
import RoundtableHistoryAside from './RoundtableHistoryAside'
import RoundtableMemberDialog from './RoundtableMemberDialog'
import RoundtableMessageRow from './RoundtableMessageRow'
import RoundtablePlanDialog from './RoundtablePlanDialog'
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
  const viewId = useId()
  const [chosenView, setView] = useState<View>()
  const view = chosenView ?? (snapshot?.topic && !readOnly && !snapshot.archived ? 'history' : 'board')
  const [locateId, setLocateId] = useState('')
  const locateRequest = useRef(0)
  const [input, setInput] = useState('')
  const [recipientId, setRecipientId] = useState('')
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
  const projectProviders = useProjectProviders(canConfigure ? projectId : '')
  const providers = useMemo(() => projectProviders.filter(provider => provider.enabled
    && (provider.protocols ?? [provider.protocol]).includes('openai_responses')), [projectProviders])
  const available = useMemo(() => engines.filter(engine => engine.id === 'tau'), [engines])
  const members = snapshot?.members ?? []
  const host = members.find(member => member.role === 'host')
  const participants = members.filter(member => member.id !== host?.id)
  const selected = participants.find(member => member.id === recipientId)
  const messageHistory = useMemo(() => messages.filter(message => !(message.author_id === host?.id
    && !message.round_id && message.role === 'assistant' && message.content === '你想讨论什么问题？')), [messages, host?.id])
  const latestMessageByMember = useMemo(() => {
    const index = new Map<string, string>()
    for (const message of messageHistory) {
      if (message.role === 'assistant' && message.author_id) index.set(message.author_id, message.id)
    }
    for (const [memberId, messageId] of Object.entries(snapshot?.latest_message_by_member ?? {})) {
      index.set(memberId, messageId)
    }
    return index
  }, [messageHistory, snapshot?.latest_message_by_member])
  const member = members.find(person => person.id === memberId)
  const configuredMember = selected ?? host
  const explicitRecipientId = members.find(person => person.id === recipientId)?.id
  const activeRound = snapshot?.rounds.find(round => round.id === snapshot.active_round_id)
  const running = !!snapshot?.active_round_id || Boolean(!snapshot?.paused && snapshot?.rounds.some(round => round.status === 'queued'))
  const draftItems = snapshot?.drafts?.filter(draft => (draft.target_agent_id ?? host?.id) === configuredMember?.id) ?? []
  const screenTitle = title || snapshot?.title || t('roundtable.title')

  useEffect(() => {
    if (!readOnly) void useChatListStore.getState().fetchQuickButtons(projectId)
  }, [projectId, readOnly])

  useEffect(() => {
    if (!canConfigure) return
    let active = true
    void assistantApi.list().then(({ assistants }) => {
      const shared = assistants.find(item => item.name === 'chat_session')
      if (active && shared) publishEngineCatalog(shared.available_engines)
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
      setError(reason instanceof Error ? reason.message : t('roundtable.actionFailed'))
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
    setSidebarOpen(false)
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
  const updateMember = (target: RoundtableMember, patch: Partial<Pick<RoundtableMember, 'prompt' | 'model' | 'provider_id'>>) =>
    mutate('member', () => roundtableApi.updateMember(sessionId, projectId, target, patch))

  const send = async (contentOverride?: string, draftId?: string) => {
    if (pending.current || !canChat || snapshot?.archived || !snapshot) return false
    const entered = input
    const content = (contentOverride ?? entered).trim()
    if (!content && !draftId) return false
    const payload = draftId ? { draft_id: draftId } : { content, target_agent_id: explicitRecipientId }
    const fingerprint = JSON.stringify(payload)
    if (retry.current.payload !== fingerprint) retry.current = { payload: fingerprint, key: draftId || randomUuid() }
    const key = retry.current.key
    const sent = await mutate('send', () => roundtableApi.send(sessionId, projectId, payload, key))
    if (sent) {
      retry.current = { payload: '', key: '' }
      if (!draftId) {
        setInput(current => current === entered ? '' : current)
        clearDraft(sessionId, projectId)
      }
    }
    return sent
  }

  const addDraft = async () => {
    if (!canChat || !input.trim()) return
    const entered = input
    if (await mutate('draft', () => roundtableApi.addDraft(sessionId, projectId, entered.trim(), explicitRecipientId))) {
      setInput(current => current === entered ? '' : current)
      clearDraft(sessionId, projectId)
    }
  }

  const onInputChange = useCallback((value: string) => { setInput(value); setError('') }, [])
  const copy = useMemo(() => ({
    emptyIntro: '', thinking: t('roundtable.running'), me: t('roundtable.me'), meInitials: t('roundtable.me'),
    agent: t('roundtable.coordinator'), agentInitials: <Icon name="bot" />,
    placeholder: t('roundtable.placeholder'), fullPrompt: t('roundtable.rolePrompt'), closePrompt: t('common.close'),
  }), [t])

  const queued = snapshot?.rounds.filter(round => round.status === 'queued').length ?? 0
  const result = snapshot?.rounds.at(-1)
  const errorLabels: Record<string, string> = {
    roundtable_provider: t('roundtable.providerRequired'),
    roundtable_rate_limit: t('roundtable.rateLimit'),
    roundtable_provider_balance: t('roundtable.providerBalance'),
    roundtable_engine: t('roundtable.actionFailed'),
    roundtable_result: t('roundtable.partialResult'),
    roundtable_budget: t('roundtable.partialResult'),
  }
  const resultError = !running && result?.error ? errorLabels[result.error] ?? result.error : ''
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
  const boardProps = { projectId, topic: snapshot?.topic ?? null, members, activeAgentId: snapshot?.active_agent_id, onLocate: locate, onPlan: setPlan }
  const status = running ? 'running' : snapshot?.paused ? 'paused' : 'idle'
  const currentPlan = snapshot?.topic?.plan ?? snapshot?.topic?.entries.find(entry => entry.kind === 'plan')
  const actionsMenu = useFloatingMenu()
  const actionsButton = useRef<HTMLButtonElement>(null)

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
        <div role="tablist" aria-label={t('roundtable.title')} className="roundtable-view-tabs" onKeyDown={tabsKey}>
          {VIEWS.map(option => <button key={option} id={`${viewId}-${option}-tab`} type="button" role="tab"
            aria-label={t(`roundtable.${option}`)}
            aria-selected={view === option} aria-controls={`${viewId}-${option}-panel`}
            tabIndex={view === option ? 0 : -1} onClick={() => choose(option)}>
            <Icon name={option === 'history' ? 'messages-square' : 'clipboard-list'} />
            <span className={option === 'history' ? 'roundtable-history-label' : undefined}>{t(`roundtable.${option}`)}</span>
            {option === 'history' && <span className="roundtable-history-short" aria-hidden="true">{t('roundtable.historyShort')}</span>}
          </button>)}
        </div>
        <div className="roundtable-toolbar-actions">
          <Button size="sm" variant="ghost" className="roundtable-sidebar-toggle"
            aria-controls={`${viewId}-sidebar`} aria-expanded={sidebarOpen} onClick={() => setSidebarOpen(open => !open)}>
            {t('roundtable.members')}<Icon name="chevron-down" />
          </Button>
          {snapshot && <StatusBadge className="roundtable-toolbar-state" status={running ? 'running' : snapshot.paused ? 'waiting' : 'idle'}
            label={t(running ? 'roundtable.running' : snapshot.paused ? 'roundtable.paused' : 'roundtable.idle')} />}
          {snapshot?.paused && canChat && !snapshot.archived && <Button size="sm" aria-label={t('roundtable.resume')} loading={busy === 'resume'}
            onClick={() => void mutate('resume', () => roundtableApi.resume(sessionId, projectId))}>
            <Icon name="play" /><span className="roundtable-toolbar-text">{t('roundtable.resume')}</span></Button>}
          {running && canChat && <Button size="sm" aria-label={t('roundtable.stop')} loading={busy === 'stop'}
            onClick={() => void mutate('stop', () => roundtableApi.stop(sessionId, projectId))}>
            <Icon name="square" /><span className="roundtable-toolbar-text">{t('roundtable.stop')}</span></Button>}
          {currentPlan && <Button size="sm" variant="ghost" className="roundtable-toolbar-subtle" aria-label={t('roundtable.plan')} onClick={() => setPlan({ ...currentPlan, kind: 'plan' })}>
            <Icon name="file" /><span>{t('roundtable.plan')}</span>
          </Button>}
          {canConfigure && snapshot && !snapshot.archived && <Button ref={actionsButton} size="sm" variant="icon"
            aria-label={t('roundtable.actions')} aria-haspopup="dialog" aria-expanded={Boolean(actionsMenu.anchor)}
            onClick={() => actionsMenu.anchor ? actionsMenu.close() : actionsMenu.openFrom(actionsButton.current)}>
            <Icon name="ellipsis" />
          </Button>}
          {actionsMenu.anchor && <FloatingMenu anchor={actionsMenu.anchor} triggerRef={actionsButton} side="bottom"
            title={t('roundtable.actions')} value="" options={[{ value: 'reset', label: t('roundtable.resetAll'), disabled: running }]}
            onSelect={() => { actionsMenu.close(); setReset('all') }} onClose={actionsMenu.close} />}
        </div>
      </div>}
      historyPanel={{ id: `${viewId}-history-panel`, labelledBy: `${viewId}-history-tab` }}
      alternateHistory={view === 'board' ? <div className="roundtable-board-panel" id={`${viewId}-board-panel`}
        role="tabpanel" aria-labelledby={`${viewId}-board-tab`}>
        {snapshot ? <RoundtableBoard {...boardProps} question={messageHistory.findLast(message => message.author_id === host?.id && message.role === 'assistant')?.content}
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
        activeAgentId={snapshot?.active_agent_id} coordinator={copy.agent} status={status}
        board={view === 'history' && snapshot?.topic ? <RoundtableBoard {...boardProps} /> : undefined}
        latestMessageByMember={latestMessageByMember} onLocate={locate}
        onSettings={memberId => { setSidebarOpen(false); setMemberId(memberId) }} />}
      afterMessages={view === 'history' ? <div className="roundtable-history-end">
        {!snapshot && !readError && <div className="roundtable-loading" role="status"><Spinner />{t('roundtable.loading')}</div>}
        {running && <span className="roundtable-muted" role="status"><Spinner />{t('roundtable.running')}</span>}
      </div> : undefined}
      renderHistoryMessage={message => {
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
          projectId={projectId} sessionId={sessionId} memberRole={members.find(person => person.id === message.author_id)?.role}
          stale={round?.status === 'stale'}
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
      onStop={() => void mutate('stop', () => roundtableApi.stop(sessionId, projectId))}
      inputMentions={{
        options: members.map(person => ({
          id: person.id, label: person.role === 'host' ? copy.agent : person.name,
          icon: <RoundtableAvatar role={person.role} compact />,
        })),
        menuLabel: t('roundtable.recipients'), buttonLabel: t('roundtable.mention'), onSelect: setRecipientId,
      }}
      config={{
        projectId, engines: available, engine: 'tau', defaultEngine: 'tau',
        error: available.length && !providers.length ? t('roundtable.providerRequired') : undefined,
        model: configuredMember?.model ?? '', providerId: configuredMember?.provider_id ?? '', fastModel: '',
        providers, disabled: !canConfigure || !configuredMember || !available.length || !!busy || !!snapshot?.archived,
        allowDefault: false, requireCoordinator: true,
        onEngineChange: () => undefined,
        onModelChange: model => { if (configuredMember) void updateMember(configuredMember, { model }) },
        onProviderChange: provider_id => { if (configuredMember) void updateMember(configuredMember, { provider_id }) },
      }}
      composerStatus={<>
        <div className="roundtable-composer-heading">
          <div className="roundtable-recipients" role="group" aria-label={t('roundtable.recipients')}>
            <Button size="sm" type="button" data-role="host" aria-pressed={!selected} onClick={() => setRecipientId('')}>
              {running && host && snapshot?.active_agent_id === host.id && <Spinner />}
              {copy.agent}
            </Button>
            {participants.map(person => <Button key={person.id} size="sm" type="button" data-role={roundtableRole(person.role)}
              aria-pressed={person.id === selected?.id} onClick={() => setRecipientId(person.id)}>
              {person.id === (snapshot?.active_agent_id ?? activeRound?.target_agent_id) && running && <Spinner />}
              {person.name}
            </Button>)}
          </div>
          {running && <Button size="sm" disabled={!canChat || !input.trim() || !!busy} onClick={() => void addDraft()}>
            <Icon name="plus" />{t('roundtable.keepDraft')}</Button>}
        </div>
        {!!queued && <div className="roundtable-muted" role="status">{t('roundtable.queued', { count: queued })}</div>}
      </>}
      composerOverlay={<PendingMessageInserts projectId={projectId} items={draftItems}
        disabled={!canChat || !!busy || !!snapshot?.archived}
        title={t('roundtable.pending')} titleTooltip={t('roundtable.pending')}
        sendLabel={t('roundtable.sendDraft')}
        onSend={item => { void send(undefined, item.id) }}
        onRemove={id => void mutate('draft', () => roundtableApi.removeDraft(sessionId, projectId, id))}
      />}
    />

    {canRunActions && !snapshot?.archived && <ProjectActionMessages state={actions} />}
    {member && <RoundtableMemberDialog key={member.id} member={member.role === 'host' ? { ...member, name: copy.agent } : member} canConfigure={canConfigure && !snapshot?.archived}
      saving={busy === 'member'} onSave={(target, prompt) => updateMember(target, { prompt })}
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
