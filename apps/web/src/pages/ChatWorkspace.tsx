import { Fragment, startTransition, useCallback, useEffect, useRef, useState } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
import Button from '../components/Button'
import Icon from '../components/Icon'
import ChatWindowMenu from '../components/ChatWindowMenu'
import { useCompactLayout } from '../hooks/useCompactLayout'
import { useChatPaneResize } from '../hooks/useChatPaneResize'
import { useI18n } from '../i18n'
import { useChatListStore } from '../stores/chatSessionStore'
import { useProjectStore } from '../stores/projectStore'
import ChatPage from './ChatPage'
import RoundtableChat from '../components/roundtable/RoundtableChat'
import RoundtableTitleActions from '../components/roundtable/RoundtableTitleActions'
import { ConversationFileProvider } from '../contexts/ConversationFileContext'
import Spinner from '../components/Spinner'
import { supportsRoundtable } from '../api/roundtable'
import { randomUuid } from '../utils/uuid'
import { CHAT_SESSION_DRAG_TYPE, readChatSessionDrag } from '../utils/chatSessionDrag'
import { useRecentVisitsStore } from '../stores/recentVisitsStore'
import { useWsSubscriptionStore } from '../hooks/useWebSocket'
import { useGatewaySessionStore } from '../stores/gatewaySessionStore'
import { resolveProjectPermissions } from '../utils/projectPermissions'
import { isGatewayRemoteBrowser } from '../utils/gatewayRemote'
import { appearanceStorageKey } from '../utils/appearanceStorage'
import { useChatWorkspaceStore, type ChatWorkspacePane as Pane } from '../stores/chatWorkspaceStore'
import './ChatWorkspace.css'

const PANE_DRAG_TYPE = 'application/x-workstep-chat-pane'

interface WorkspaceState { panes: Pane[]; activeId: string; routeKey: string; navigationKey: string; revealPaneId?: string }

/** Each pane reuses the complete session UI; only selection and arrangement live here. */
export default function ChatWorkspace() {
  const [params] = useSearchParams()
  const projects = useProjectStore(s => s.projects)
  const selectedProject = useProjectStore(s => s.activeProject)
  useGatewaySessionStore(s => s.session)
  const workspaceScope = appearanceStorageKey('chat-workspace')
  const projectName = params.get('project')
  const project = projectName ? projects.find(p => p.name === projectName) : selectedProject
  useEffect(() => {
    if (project && useProjectStore.getState().activeProject?.id !== project.id) {
      useProjectStore.getState().setActiveProject(project)
    }
    const workflow = params.get('workflow')
    if (project && workflow && project.workflows?.some(item => item.id === workflow)) {
      useProjectStore.getState().setActiveWorkflow(workflow)
    }
  }, [project, params])
  if (!project) return <ChatPage />
  return <ProjectChatWorkspace key={workspaceScope} project={project} workspaceScope={workspaceScope} />
}

function ProjectChatWorkspace({ project, workspaceScope }: { project: NonNullable<ReturnType<typeof useProjectStore.getState>['activeProject']>; workspaceScope: string }) {
  const { t } = useI18n()
  const location = useLocation()
  const compact = useCompactLayout()
  const [params, setParams] = useSearchParams()
  const sessionId = params.get('session')
  const projects = useProjectStore(s => s.projects)
  const routeKey = JSON.stringify([project.id, sessionId])
  const [initial] = useState(() => {
    const saved = useChatWorkspaceStore.getState().restore(workspaceScope)
    if (!saved) return undefined
    const panes = saved.panes.filter(pane => projects.some(project => project.id === pane.projectId)
      && resolveProjectPermissions(isGatewayRemoteBrowser(), useGatewaySessionStore.getState().session, pane.projectId).can('session.read')).slice(0, 4)
    return panes.length ? { ...saved, panes } : undefined
  })
  const [layout, setLayout] = useState<'horizontal' | 'vertical'>(() => initial?.layout || 'horizontal')
  const headerControlPressed = useRef(false)
  const draggedPane = useRef<string | null>(null)
  const [dropTarget, setDropTarget] = useState<string | null>(null)
  const [dropping, setDropping] = useState(false)
  useEffect(() => {
    const clear = () => { setDropping(false); setDropTarget(null); draggedPane.current = null }
    window.addEventListener('dragend', clear)
    window.addEventListener('drop', clear)
    return () => {
      window.removeEventListener('dragend', clear)
      window.removeEventListener('drop', clear)
    }
  }, [])
  const [state, setState] = useState<WorkspaceState>(() => {
    const panes = initial?.panes || [{ id: 'initial', projectId: project.id, sessionId }]
    return {
      panes, activeId: panes[0].id, navigationKey: location.key,
      routeKey: initial && sessionId ? JSON.stringify([panes[0].projectId, panes[0].sessionId]) : routeKey,
    }
  })
  const restoreRoute = useRef(Boolean(initial && !sessionId))
  // Reconcile external navigation before children render, so a sidebar click never
  // briefly hydrates the previous pane with another session's history.
  if (state.routeKey !== routeKey || state.navigationKey !== location.key) {
    const matchesRoute = (pane: Pane) => pane.projectId === project.id && pane.sessionId === sessionId
    const existing = sessionId ? state.panes.find(p => p.id === state.activeId && matchesRoute(p)) || state.panes.find(matchesRoute) : undefined
    setState({
      panes: existing ? state.panes : state.panes.map(p => p.id === state.activeId ? { ...p, projectId: project.id, sessionId } : p),
      activeId: existing?.id || state.activeId,
      routeKey,
      navigationKey: location.key,
      revealPaneId: location.state?.revealChatPane && state.panes.length > 1 ? existing?.id : undefined,
    })
  }
  const commit = useCallback((panes: Pane[], activeId: string, replace = false, reveal = false) => {
    const activePane = panes.find(p => p.id === activeId)!
    const nextProject = projects.find(p => p.id === activePane.projectId)
    if (!nextProject) return
    const nextSession = activePane.sessionId
    const next = new URLSearchParams(params)
    if (next.get('project') !== nextProject.name) next.delete('workflow')
    next.set('project', nextProject.name)
    if (nextSession) next.set('session', nextSession)
    else next.delete('session')
    startTransition(() => {
      setState({ panes, activeId, routeKey: JSON.stringify([activePane.projectId, nextSession]), navigationKey: location.key })
      setParams(next, { replace, state: reveal ? { revealChatPane: true } : undefined })
    })
  }, [params, projects, setParams, location.key])
  const latest = useRef(state)
  latest.current = state
  useEffect(() => useChatWorkspaceStore.subscribe((next, previous) => {
    if (!next.removal || next.removal === previous.removal || next.removal.scope !== workspaceScope) return
    const { panes } = next.removal
    commit(panes, latest.current.activeId, true)
  }), [workspaceScope, commit])
  const resize = useChatPaneResize(state.panes.map(p => p.id), layout, compact, initial?.sizes)
  useEffect(() => {
    useChatWorkspaceStore.getState().save(workspaceScope, { panes: state.panes, layout, sizes: resize.sizes })
  }, [workspaceScope, state.panes, layout, resize.sizes])
  useEffect(() => {
    if (!restoreRoute.current) return
    restoreRoute.current = false
    commit(latest.current.panes, latest.current.activeId, true)
  }, [commit])
  const remotePaneIds = JSON.stringify([...new Set(state.panes.map(p => p.projectId)
    .filter(id => projects.some(project => project.id === id && project.type === 'remote')))])
  useEffect(() => {
    useWsSubscriptionStore.setState({ chatProjectIds: JSON.parse(remotePaneIds) })
    return () => { useWsSubscriptionStore.setState({ chatProjectIds: [] }) }
  }, [remotePaneIds])
  const changeSession = (id: string, nextSession: string | null) => {
    const current = latest.current
    const source = current.panes.find(p => p.id === id)
    if (!source) return
    const existing = nextSession ? current.panes.find(p => p.projectId === source.projectId && p.sessionId === nextSession) : undefined
    commit(existing ? current.panes : current.panes.map(p => p.id === id ? { ...p, sessionId: nextSession } : p), existing?.id || id)
  }
  return <div className={`chat-workspace${dropping && !compact ? ' chat-workspace--dropping' : ''}`}
    onDragOverCapture={event => {
      if (compact || !event.dataTransfer.types.includes(CHAT_SESSION_DRAG_TYPE)) return
      event.preventDefault()
      event.stopPropagation()
      event.dataTransfer.dropEffect = 'copy'
      setDropping(true)
    }}
    onDragLeave={event => {
      if (!event.relatedTarget || !event.currentTarget.contains(event.relatedTarget as Node)) setDropping(false)
    }}
    onDropCapture={event => {
      if (compact || !event.dataTransfer.types.includes(CHAT_SESSION_DRAG_TYPE)) return
      event.preventDefault()
      event.stopPropagation()
      setDropping(false)
      const dragged = readChatSessionDrag(event.dataTransfer)
      if (!dragged || !projects.some(p => p.id === dragged.projectId)) return
      const canRead = resolveProjectPermissions(isGatewayRemoteBrowser(), useGatewaySessionStore.getState().session, dragged.projectId).can('session.read')
      const listed = useChatListStore.getState().sessionsByProject[dragged.projectId]?.some(s => s.id === dragged.sessionId)
      const recent = useRecentVisitsStore.getState().entries.some(entry => entry.kind === 'session' && entry.projectId === dragged.projectId && entry.id === dragged.sessionId)
      if (!canRead || (!listed && !recent)) return
      const current = latest.current
      const existing = current.panes.find(p => p.projectId === dragged.projectId && p.sessionId === dragged.sessionId)
      if (existing) { commit(current.panes, existing.id); return }
      if (current.panes.length >= 4) return
      const pane = { id: randomUuid(), projectId: dragged.projectId, sessionId: dragged.sessionId }
      commit([...current.panes, pane], pane.id)
    }}>
    {dropping && !compact && <span className="chat-workspace-drop-hint" role="status">{t(state.panes.length >= 4 ? 'chatWorkspace.limitHint' : 'chatWorkspace.dropHint')}</span>}
    <div className="chat-workspace-panes-scroll">
    <div ref={resize.ref} style={resize.style} className={`chat-workspace-panes chat-workspace-panes--${layout} chat-workspace-panes--${state.panes.length}`}>
      {state.panes.map((pane, index) => {
        const paneProject = projects.find(p => p.id === pane.projectId)
        if (!paneProject) return null
        return <Fragment key={pane.id}><section
        className={`chat-workspace-pane${pane.id === state.activeId ? ' chat-workspace-pane--active' : ''}${dropTarget === pane.id ? ' chat-workspace-pane--drop-target' : ''}`}
        onDragOver={event => {
          if (compact || !draggedPane.current || draggedPane.current === pane.id || !event.dataTransfer.types.includes(PANE_DRAG_TYPE)) return
          event.preventDefault()
          event.stopPropagation()
          event.dataTransfer.dropEffect = 'move'
          setDropTarget(pane.id)
        }}
        onDragLeave={event => {
          if (!event.relatedTarget || !event.currentTarget.contains(event.relatedTarget as Node)) setDropTarget(null)
        }}
        onDrop={event => {
          const sourceId = draggedPane.current
          if (compact || !sourceId || !event.dataTransfer.types.includes(PANE_DRAG_TYPE)) return
          event.preventDefault()
          event.stopPropagation()
          draggedPane.current = null
          setDropTarget(null)
          const current = latest.current
          const source = current.panes.find(item => item.id === sourceId)
          const targetIndex = current.panes.findIndex(item => item.id === pane.id)
          if (!source || targetIndex < 0 || source.id === pane.id) return
          const panes = current.panes.filter(item => item.id !== sourceId)
          panes.splice(targetIndex, 0, source)
          setState({ ...current, panes })
        }}
        hidden={compact && pane.id !== state.activeId}
        aria-label={t('chatWorkspace.pane', { count: index + 1 })}
        onFocusCapture={() => { if (pane.id !== state.activeId) commit(state.panes, pane.id, true, true) }}
        onPointerDown={() => { if (pane.id !== state.activeId) commit(state.panes, pane.id, true, true) }}>
        {!compact && state.revealPaneId === pane.id && <span key={state.navigationKey} className="chat-workspace-pane-reveal" aria-hidden="true" />}
        <div className="chat-workspace-pane-content"><WorkspaceSessionPane pane={{
          project: paneProject, active: pane.id === state.activeId, sessionId: pane.sessionId,
          onSessionChange: id => changeSession(pane.id, id),
          headerDrag: !compact && state.panes.length > 1 ? {
            draggable: true,
            onPointerDownCapture: event => {
              headerControlPressed.current = Boolean((event.target as Element).closest('button, input, textarea, select, a, [role="button"], [contenteditable="true"]'))
            },
            onDragStart: event => {
              if (headerControlPressed.current || (event.target as Element).closest('button, input, textarea, select, a, [role="button"], [contenteditable="true"]')) {
                event.preventDefault()
                return
              }
              draggedPane.current = pane.id
              event.dataTransfer.setData(PANE_DRAG_TYPE, pane.id)
              event.dataTransfer.effectAllowed = 'move'
            },
            onDragEnd: () => { draggedPane.current = null; setDropTarget(null) },
          } : undefined,
          headerActions: ({ createSession, creating, canCreate }) => <ChatWindowMenu layout={layout} onChange={setLayout} creating={creating} canAdd={canCreate && state.panes.length < 4} onAdd={() => {
            if (latest.current.panes.length >= 4) return
            void createSession(sessionId => {
              const current = latest.current
              if (!current.panes.some(p => p.id === pane.id) || current.panes.length >= 4) return
              const next = { id: randomUuid(), projectId: pane.projectId, sessionId }
              commit([...current.panes, next], next.id)
            })
          }} />,
          closeAction: state.panes.length > 1 ? <Button className="chat-workspace-close" variant="ghost" size="sm" aria-label={t('chatWorkspace.close')} title={t('chatWorkspace.closeHint')} onClick={() => {
            const remaining = state.panes.filter(p => p.id !== pane.id)
            commit(remaining, remaining[0].id, true)
          }}><Icon name="x" size={14} /></Button> : undefined,
        }} /></div>
      </section>
      {!compact && index < state.panes.length - 1 && <div className="chat-workspace-separator" role="separator" tabIndex={0}
        aria-orientation={layout === 'horizontal' ? 'vertical' : 'horizontal'} aria-label={t('chatWorkspace.resize')}
        onPointerDown={event => resize.startResize(event, index)} onKeyDown={event => resize.resizeWithKeys(event, index)} />}
      </Fragment>
      })}
    </div>
    </div>
  </div>
}

function WorkspaceSessionPane({ pane }: { pane: NonNullable<NonNullable<Parameters<typeof ChatPage>[0]>['pane']> }) {
  const { t } = useI18n()
  const projectId = pane.project.id
  const sessionId = pane.sessionId
  const supports = supportsRoundtable(projectId)
  const sessions = useChatListStore(state => state.sessionsByProject[projectId])
  const listError = useChatListStore(state => state.listErrorByProject[projectId])
  const waitForType = supports && sessionId && !sessions && !listError
  useEffect(() => {
    if (waitForType) void useChatListStore.getState().fetchSessions(projectId, true)
  }, [waitForType, projectId])

  if (waitForType) return <div className="chat-session-empty" role="status">
    <Spinner />{t('common.loading')}
    {pane.closeAction}
  </div>
  const session = sessions?.find(row => row.id === sessionId)
  if (sessionId && supports && session?.kind === 'roundtable') {
    return <ConversationFileProvider projectId={projectId} worktreePath={session.worktree_path}>
      <RoundtableChat key={JSON.stringify([projectId, sessionId])}
      projectId={projectId} sessionId={sessionId} title={session.title}
      headerActions={<RoundtableTitleActions project={pane.project} sessionId={sessionId} title={session.title} active={pane.active !== false}
        onSessionChange={id => pane.onSessionChange?.(id)} windowActions={pane.headerActions} closeAction={pane.closeAction} />}
      headerDrag={pane.headerDrag} />
    </ConversationFileProvider>
  }
  return <ChatPage pane={pane} />
}
