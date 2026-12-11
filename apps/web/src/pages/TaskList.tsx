import WorkflowDetailLoadStatus from '../components/WorkflowDetailLoadStatus'
import WorkflowNameEditor from '../components/WorkflowNameEditor'
import { useGatewayProjectPermissions } from '../hooks/useGatewayProjectPermissions'
import ResizablePanel from '../components/ResizablePanel'
import ProjectGitButton from '../components/git/ProjectGitButton'
import Select from '../components/Select'
import { copyText } from '../utils/clipboard'
import { useCompactLayout } from '../hooks/useCompactLayout'
import { useTaskRoute } from '../hooks/useTaskRoute'
import { useManagedMode } from '../hooks/useManagedMode'
import MobileSheet from '../components/MobileSheet'
import MobileTaskRow from '../components/MobileTaskRow'
import MobileTaskSelection from '../components/MobileTaskSelection'
import { canStartUnstartedTask } from './taskDetailChat'
import StatusBadge from '../components/StatusBadge'
import Icon from '../components/Icon'
import React, { useState, useEffect, useMemo, useCallback, useRef } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useTaskStore, selectWorkflowTasks } from '../stores/taskStore'
import { useShallow } from 'zustand/react/shallow'
import { useProjectStore } from '../stores/projectStore'
import { setDetailTaskIds } from '../hooks/useWebSocket'
import { scheduleApi } from '../api/client'
import TaskDetail from './TaskDetail'
import TaskDetailFirstFrame from '../components/TaskDetailFirstFrame'
import Button from '../components/Button'
import { TaskStartConfirmation } from '../components/TaskStartControls'
import DeleteTaskConfirmation from '../components/DeleteTaskConfirmation'
import EmptyState from '../components/EmptyState'
import OpenLocationButton from '../components/OpenLocationButton'
import MobileOpenLocationButton from '../components/MobileOpenLocationButton'
import ProjectDirectoryBrowserDialog from '../components/ProjectDirectoryBrowserDialog'
import ProjectShareDialog from '../components/ProjectShareDialog'
import ProjectSettingsPanel from '../components/ProjectSettingsPanel'
import WorkflowHookManagerDialog from '../components/WorkflowHookManagerDialog'
import WorkflowShortcutSettingsDialog from '../components/WorkflowShortcutSettingsDialog'
import ArchiveExperienceDialog from '../components/ArchiveExperienceDialog'
import TaskCreatePanel from '../components/TaskCreatePanel'
import ProjectMemoryPanel from '../components/ProjectMemoryPanel'
import TaskTableView from '../components/TaskTableView'
import TaskBoardCard from '../components/TaskBoardCard'
import TaskBoardMotion from '../components/TaskBoardMotion'
import TaskBoardViewToggle, { type TaskBoardView } from '../components/TaskBoardViewToggle'
import { compareCompletedTasks, getTaskStatusLanes, taskStatusLane } from './taskStatusLanes'
import { useI18n, type TFunction } from '../i18n'
import SchedulePage from './SchedulePage'
import { deriveTaskLane, orderTaskLanes, type TaskLane } from './taskListLane'
import { hasActiveTaskExecution } from '../utils/taskDisplayStatus'

/* ── Styles ── */
const topbarStyle: React.CSSProperties = {
  height: 48, background: 'var(--bg)',
  borderBottom: '1px solid var(--border-soft)',
  display: 'flex', alignItems: 'center',
  padding: '0 20px', gap: 12, flexShrink: 0,
}

/* ── Extract lanes from steps.json ── */
type Lane = TaskLane

/* ── Default colors for known step keys ── */
const STAGE_COLORS: Record<string, string> = {
  req: '#0071e3', ui: '#7c3aed', frontend: '#059669',
  backend: '#d97706', test: '#dc2626', deploy: '#16a34a',
}

function getLanesFromSteps(steps: any, t: TFunction): Lane[] {
  if (steps?.nodes?.length) {
    const lanes = steps.nodes.map((n: any) => {
      const key = n.type || n.key || String(n.id)
      return {
        key,
        label: n.title || n.label || n.type,
        color: n.color || STAGE_COLORS[key] || 'var(--meta)',
      }
    })
    return orderTaskLanes(lanes, steps)
  }
  if (steps?.steps?.length) {
    const lanes = steps.steps.map((s: any) => ({
      key: s.key || s.id,
      label: s.label || s.name || s.key,
      color: s.color || 'var(--meta)',
    }))
    return orderTaskLanes(lanes, steps)
  }
  return [{ key: 'do', label: t('taskList.execute'), color: 'var(--accent)' }]
}

export default function TaskList() {
  const managedMode = useManagedMode()
  const { t, locale } = useI18n()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const {
    tasks, loading, listError, listQuery, fetchTasks, runTask, deleteTask, archiveTask,
    unarchiveTask, setActiveTask,
  } = useTaskStore(useShallow(({
    tasks, loading, listError, listQuery, fetchTasks, runTask, deleteTask, archiveTask,
    unarchiveTask, setActiveTask,
  }) => ({
    tasks, loading, listError, listQuery, fetchTasks, runTask, deleteTask, archiveTask,
    unarchiveTask, setActiveTask,
  })))
  const activeProject = useProjectStore((s) => s.activeProject)
  const { can, bound, canEdit, canCreateTask, canOpenSettings } = useGatewayProjectPermissions(activeProject?.id)
  const activeWorkflowId = useProjectStore((s) => s.activeWorkflowId)
  const saveSteps = useProjectStore((s) => s.saveSteps)
  const activeWorkflowName = activeProject?.workflows?.find((w) => w.id === activeWorkflowId)?.name
  const [memoryOpen, setMemoryOpen] = useState(false)
  const [createRequest, setCreateRequest] = useState<{ stepKey?: string; id: number } | null>(null)
  const createRequestId = useRef(0)
  const openNewPanel = (stepKey?: string) => {
    if (!canCreateTask) return
    setCreateRequest({ stepKey, id: ++createRequestId.current })
  }
  const compact = useCompactLayout()
  const { taskId: selectedTaskId, openTask, closeTask } = useTaskRoute(compact)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [showMobileDirectoryBrowser, setShowMobileDirectoryBrowser] = useState(false)
  const [mobileStep, setMobileStep] = useState('')
  useEffect(() => { setMobileStep('') }, [activeProject?.id, activeWorkflowId])
  const [confirmDeleteTaskId, setConfirmDeleteTaskId] = useState<string | null>(null)
  const [deletingTask, setDeletingTask] = useState(false)
  const [confirmStartTaskId, setConfirmStartTaskId] = useState<string | null>(null)
  const [archiveTarget, setArchiveTarget] = useState<{ id: string; title: string } | null>(null)
  const [startingTaskId, setStartingTaskId] = useState<string | null>(null)
  const [showArchived, setShowArchived] = useState(false)

  // Subscribe the daemon to this task's full event stream while its
  // detail panel is open; unsubscribe when closed or navigating away.
  useEffect(() => {
    const taskIds = [...new Set(
      [selectedTaskId, archiveTarget?.id].filter((id): id is string => Boolean(id)),
    )]
    setDetailTaskIds(taskIds)
    return () => setDetailTaskIds([])
  }, [archiveTarget?.id, selectedTaskId])
  const [scheduleCount, setScheduleCount] = useState(0)
  const [showScheduleDialog, setShowScheduleDialog] = useState(false)
  const [hooksOpen, setHooksOpen] = useState(false)
  const [shortcutSettingsOpen, setShortcutSettingsOpen] = useState(false)
  const [showShareDialog, setShowShareDialog] = useState(false)
  const [dragOverLane, setDragOverLane] = useState<string | null>(null)
  const [dragId, setDragId] = useState<string | null>(null)
  const [copiedWorkflowId, setCopiedWorkflowId] = useState(false)
  const [showSettingsPanel, setShowSettingsPanel] = useState(false)
  const [taskActionError, setTaskActionError] = useState('')
  // Local lane override for unstarted cards moved manually in the board.
  const [cardLanes, setCardLanes] = useState<Record<string, string>>({})
  // Preserve existing preferences while adding the aggregate status view.
  const [boardView, setBoardView] = useState<TaskBoardView>(() => {
    try {
      const saved = localStorage.getItem('workstep.boardView')
      return saved === 'table' || saved === 'status' ? saved : 'lanes'
    } catch {
      return 'lanes'
    }
  })
  useEffect(() => {
    try {
      localStorage.setItem('workstep.boardView', boardView)
    } catch {
      // Storage unavailable (e.g. privacy mode) — view simply won't persist.
    }
  }, [boardView])

  useEffect(() => {
    if (activeProject?.id) fetchTasks(activeProject.id, activeWorkflowId, showArchived)
  }, [fetchTasks, activeProject?.id, activeWorkflowId, showArchived])

  useEffect(() => {
    let cancelled = false
    const projectId = activeProject?.id

    if (!projectId || !can('schedule.read')) {
      setScheduleCount(0)
      return () => {
        cancelled = true
      }
    }

    void scheduleApi
      .list(projectId)
      .then(({ schedules }) => {
        if (!cancelled) setScheduleCount(schedules.length)
      })
      .catch(() => {
        if (!cancelled) setScheduleCount(0)
      })

    return () => {
      cancelled = true
    }
  }, [activeProject?.id, can])

  // Reset local state when project changes
  useEffect(() => {
    setCardLanes({})
    setCreateRequest(null)
    setMemoryOpen(false)
    setShowScheduleDialog(false)
    setShortcutSettingsOpen(false)
    setHooksOpen(false)
    setShowShareDialog(false)
    setShowArchived(false)
  }, [activeProject?.path])


  const lanes = useMemo(() => getLanesFromSteps(activeProject?.steps, t), [activeProject?.steps, t])
  useEffect(() => {
    const command = searchParams.get('onboarding')
    const taskId = searchParams.get('task')
    if (command === 'create-task' && activeProject && activeWorkflowId && lanes.length > 0 && !createRequest) {
      openNewPanel()
      const next = new URLSearchParams(searchParams)
      next.delete('onboarding')
      setSearchParams(next, { replace: true })
      return
    }
    if (taskId && activeProject) {
      setActiveTask(taskId)

    }
  }, [searchParams, setSearchParams, activeProject, activeWorkflowId, lanes.length, createRequest, setActiveTask]) // eslint-disable-line react-hooks/exhaustive-deps

  // Backend step progress is the source of truth; local assignment is only a
  // temporary override before a task has started executing.
  const getCardLane = useCallback((taskId: string): string => {
    const task = tasks.find((item) => item.id === taskId)
    const hasRecordedProgress = task?.steps.some((step) => step.status !== 'pending')
    if (task && hasRecordedProgress) return deriveTaskLane(task, lanes)
    return cardLanes[taskId]
      || (task ? deriveTaskLane(task, lanes) : lanes[0]?.key || 'do')
  }, [cardLanes, lanes, tasks])

  const visibleTasks = useMemo(
    () => activeProject?.id && listQuery?.projectId === activeProject.id ? selectWorkflowTasks(tasks, activeWorkflowId, showArchived) : [],
    [tasks, listQuery, activeProject?.id, activeWorkflowId, showArchived],
  )

  const tasksByLane = useMemo(() => {
    const map: Record<string, typeof visibleTasks> = {}
    lanes.forEach((l) => { map[l.key] = [] })
    visibleTasks.forEach((t: any) => {
      const lane = getCardLane(t.id)
      if (map[lane]) map[lane].push(t)
      else if (lanes[0]) map[lanes[0].key]?.push(t)
    })
    return map
  }, [visibleTasks, lanes, getCardLane])

  const boardLanes = useMemo(() => boardView === 'status' ? getTaskStatusLanes(t) : lanes, [boardView, t, lanes])
  const boardTasksByLane = useMemo(() => {
    if (boardView !== 'status') return tasksByLane
    const grouped: Record<string, typeof visibleTasks> = Object.fromEntries(boardLanes.map(lane => [lane.key, []]))
    for (const task of visibleTasks) grouped[taskStatusLane(task.status)].push(task)
    grouped.completed.sort(compareCompletedTasks)
    return grouped
  }, [boardView, boardLanes, tasksByLane, visibleTasks])
  const motionScope = !loading && activeProject?.id && listQuery?.projectId === activeProject.id
    ? JSON.stringify([activeProject.id, activeWorkflowId, showArchived])
    : null
  const mobileTasks = compact ? visibleTasks.filter(task => !mobileStep || getCardLane(task.id) === mobileStep) : []

  const anyRunning = useMemo(
    () => visibleTasks.some((task: any) => (task.status || 'ready') === 'running'),
    [visibleTasks],
  )
  const [durationNowMs, setDurationNowMs] = useState(() => Date.now())
  useEffect(() => {
    if (!anyRunning) return
    setDurationNowMs(Date.now())
    const timer = window.setInterval(() => setDurationNowMs(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [anyRunning])

  const handleSelectTask = (taskId: string) => {
    setActiveTask(taskId)
    openTask(taskId, activeProject?.name, activeWorkflowId || undefined)
  }

  const copyWorkflowId = async () => {
    const ok = await copyText(activeWorkflowId || 'default')
    if (ok) {
      setCopiedWorkflowId(true)
      setTimeout(() => setCopiedWorkflowId(false), 1500)
    }
  }

  const handleStartConfirm = async () => {
    if (!confirmStartTaskId || !activeProject || startingTaskId) return
    const taskId = confirmStartTaskId
    setConfirmStartTaskId(null)
    setStartingTaskId(taskId)
    try {
      await runTask(taskId, '', activeProject.id)
      await fetchTasks(activeProject.id, activeWorkflowId)
    } catch (error) {
      setTaskActionError(
        t('taskList.startFailed', { error: error instanceof Error ? error.message : t('common.unknownError') })
      )
      setTimeout(() => setTaskActionError(''), 3000)
    } finally {
      setStartingTaskId(null)
    }
  }

  const handleDeleteConfirm = async (deleteWorkspace: boolean) => {
    if (!confirmDeleteTaskId || !activeProject || deletingTask) return
    setDeletingTask(true)
    try {
      await deleteTask(confirmDeleteTaskId, activeProject.id, deleteWorkspace)
      setCardLanes((prev) => { const next = { ...prev }; delete next[confirmDeleteTaskId]; return next })
      setConfirmDeleteTaskId(null)
    } catch (error) {
      setTaskActionError(t('taskList.bulkDeleteFailed', { error: error instanceof Error ? error.message : t('common.unknownError') }))
    } finally { setDeletingTask(false) }
  }

  const handleUnarchive = async (taskId: string) => {
    if (!activeProject) return
    try {
      await unarchiveTask(taskId, activeProject.id)
    } catch (error) {
      setTaskActionError(
        t('taskList.restoreFailed', { error: error instanceof Error ? error.message : t('common.unknownError') })
      )
      setTimeout(() => setTaskActionError(''), 3000)
    }
  }

  // Drag handlers
  const onDragStart = (e: React.DragEvent, taskId: string) => {
    setDragId(taskId);
    e.dataTransfer.effectAllowed = 'move'
  }

  const onDragEnd = () => {
    setDragId(null)
    setDragOverLane(null)
  }

  const onDragOver = (e: React.DragEvent, laneKey: string) => {
    e.preventDefault()
    setDragOverLane(laneKey)
  }

  const onDragLeave = () => { setDragOverLane(null) }

  const onDrop = (e: React.DragEvent, laneKey: string) => {
    e.preventDefault()
    setDragOverLane(null)
    if (dragId) {
      setCardLanes((prev) => ({ ...prev, [dragId]: laneKey }))
    }
    setDragId(null)
  }

  if (activeProject && activeWorkflowId && activeProject.steps === undefined) {
    return <WorkflowDetailLoadStatus />
  }

  return (
    <>
      {/* Topbar */}
      {compact && <div className="mobile-task-toolbar">
        <strong>{activeWorkflowName || t('mobile.taskList')}</strong>
        {canCreateTask && <Button data-tour="task" className="mobile-task-new-button" variant="primary" onClick={() => openNewPanel()} disabled={!activeWorkflowId}>{t('taskList.new')}</Button>}
        <button
          className="mobile-session-kebab mobile-toolbar-icon-button"
          aria-label={t('layout.moreActions')}
          aria-expanded={filtersOpen}
          onClick={() => setFiltersOpen(true)}
        >
          <Icon name="ellipsis" size={20} />
        </button>
      </div>}
      <MobileSheet open={compact && filtersOpen} title={t('mobile.filters')} onClose={() => setFiltersOpen(false)}>
        <div className="mobile-task-menu">
          <Select value={mobileStep} onChange={event => setMobileStep(event.target.value)} aria-label={t('mobile.steps')}>
            <option value="">{t('mobile.allSteps')}</option>
            {lanes.map(lane => <option key={lane.key} value={lane.key}>{lane.label}</option>)}
          </Select>
          <Button onClick={() => { setShowArchived(!showArchived); setFiltersOpen(false) }}>
            <Icon name="archive" size={16} />
            {showArchived ? t('mobile.activeTasks') : t('mobile.archivedTasks')}
          </Button>
          {can('workflow.edit') && <Button onClick={() => { setFiltersOpen(false); navigate(`/canvas?project=${encodeURIComponent(activeProject?.name || '')}&workflow=${activeWorkflowId || ''}`) }}>
            <Icon name="workflow" size={16} />
            {t('taskList.stepEdit')}
          </Button>}
          {can('action.manage') && <Button onClick={() => { setFiltersOpen(false); setShortcutSettingsOpen(true) }} disabled={!activeWorkflowId}>
            <Icon name="zap" size={16} />
            {t('actionShortcuts.quickButtons')}
          </Button>}
          {can('workflow.hooks') && <Button className="workflow-hooks-entry" onClick={() => { setFiltersOpen(false); setHooksOpen(true) }} disabled={!activeWorkflowId}>
            <Icon name="webhook" size={16} />
            {t('workflowHooks.title')}
          </Button>}
          {can('schedule.read') && <Button onClick={() => { setFiltersOpen(false); setShowScheduleDialog(true) }} disabled={!activeProject}>
            <Icon name="clock" size={16} />
            {t('schedules.title')}
          </Button>}
          {can('file.edit') && <Button onClick={() => { setFiltersOpen(false); setMemoryOpen(true) }} disabled={!activeProject} title={t('taskList.memoryButtonTitle')}>
            <Icon name="book" size={16} />
            {t('taskList.memory')}
          </Button>}
          {can('file.read') && <MobileOpenLocationButton disabled={!activeProject} onClick={() => { setFiltersOpen(false); setShowMobileDirectoryBrowser(true) }} />}
          <ProjectGitButton project={activeProject} />
          {canOpenSettings && <Button onClick={() => { setFiltersOpen(false); setShowSettingsPanel(true) }}>
            <Icon name="settings" size={16} />
            {t('taskList.settings')}
          </Button>}
        </div>
      </MobileSheet>
      {can('file.read') && showMobileDirectoryBrowser && activeProject && (
        <ProjectDirectoryBrowserDialog
          projectId={activeProject.id}
          title={activeProject.name}
          displayPath={activeProject.path}
          onClose={() => setShowMobileDirectoryBrowser(false)}
        />
      )}
      <div className="desktop-task-toolbar" style={topbarStyle}>
        {can('workflow.edit') && <Button
          variant="ghost"
          onClick={() => {
            const params = new URLSearchParams({
              project: activeProject?.name || '',
            })
            if (activeWorkflowId) params.set('workflow', activeWorkflowId)
            navigate(`/canvas?${params.toString()}`)
          }}
          style={{ fontSize: 'calc(13px * var(--font-scale))', gap: 5 }}
        >
          <Icon name="table" size={14} strokeWidth={2} />
          {t('taskList.stepEdit')}
        </Button>}
        {canCreateTask && !showArchived && (
          <Button data-tour="task" variant="primary" onClick={() => openNewPanel()} style={{ fontSize: 'calc(13px * var(--font-scale))', gap: 5 }}>
            <Icon name="plus" size={14} strokeWidth={2.5} />
            {t('taskList.new')}
          </Button>
        )}
        {activeWorkflowName && activeProject && activeWorkflowId && (
          <WorkflowNameEditor
            key={`${activeProject.id}:${activeWorkflowId}`}
            projectId={activeProject.id}
            workflowId={activeWorkflowId}
            name={activeWorkflowName}
            canEdit={can('workflow.edit')}
          />
        )}
        {activeProject && (
          <button
            type="button"
            title={copiedWorkflowId ? t('common.copied') : t('taskList.copyWorkflowIdTitle')}
            aria-label={t('taskList.copyWorkflowIdAria')}
            onClick={() => void copyWorkflowId()}
            style={{
              color: 'var(--meta)', fontSize: 'calc(11px * var(--font-scale))', fontFamily: 'var(--font-mono)',
              whiteSpace: 'nowrap', background: 'none', border: 'none',
              padding: '4px 6px', borderRadius: 'var(--radius-sm)',
              cursor: 'pointer',
            }}
          >
            {copiedWorkflowId ? t('common.copied') : `ID: ${activeWorkflowId || 'default'}`}
          </button>
        )}
        <div style={{ flex: 1 }} />
        {managedMode !== true && activeProject && activeProject.type !== 'remote' && (
          <Button
            variant="ghost"
            onClick={() => setShowShareDialog(true)}
            title={t('layout.remoteShareTitle')}
            style={{ fontSize: 'calc(13px * var(--font-scale))', gap: 5 }}
          >
            <Icon name="share" size={13} strokeWidth={2} />
            {t('layout.remoteShareTitle')}
          </Button>
        )}
        {can('action.manage') && <Button
          variant="ghost"
          onClick={() => setShortcutSettingsOpen(true)}
          disabled={!activeWorkflowId}
          style={{ fontSize: 'calc(13px * var(--font-scale))', gap: 5 }}
        >
          {t('actionShortcuts.quickButtons')}
        </Button>}
        {can('workflow.hooks') && <Button variant="ghost" className="workflow-hooks-entry workflow-hooks-entry--toolbar" onClick={() => setHooksOpen(true)} disabled={!activeWorkflowId}>
          <Icon name="webhook" size={13} />
          {t('workflowHooks.title')}
        </Button>}
        {can('schedule.read') && <Button
          variant="ghost"
          onClick={() => setShowScheduleDialog(true)}
          disabled={!activeProject}
          title={t('schedules.openTitle')}
          style={{ fontSize: 'calc(13px * var(--font-scale))', gap: 5 }}
        >
          <Icon name="clock" size={13} strokeWidth={2} />
          {t('schedules.title')}{scheduleCount > 0 && `(${scheduleCount})`}
        </Button>}
        {can('file.edit') && <Button
          variant="ghost"
          onClick={() => setMemoryOpen(true)}
          disabled={!activeProject}
          title={t('taskList.memoryButtonTitle')}
          style={{ fontSize: 'calc(13px * var(--font-scale))', gap: 5 }}
        >
          <Icon name="book" size={13} strokeWidth={2} />
          {t('taskList.memory')}
        </Button>}
        <Button
          variant="ghost"
          onClick={() => setShowArchived((value) => !value)}
          disabled={!activeProject}
          title={showArchived ? t('canvas.backBoardTitle') : t('taskList.viewArchivedTitle')}
          style={{ fontSize: 'calc(13px * var(--font-scale))', gap: 5 }}
        >
          <Icon name="archive" size={13} strokeWidth={2} />
          {showArchived ? t('taskList.backBoard') : t('taskList.viewArchived')}
        </Button>
        <TaskBoardViewToggle value={boardView} disabled={!activeProject} onChange={setBoardView} />
        {can('file.read') && <OpenLocationButton
          activeProject={activeProject}
          t={t}
        />}
        <ProjectGitButton project={activeProject} />
        {canOpenSettings && <Button
          variant="ghost"
          onClick={() => setShowSettingsPanel(true)}
          disabled={!activeProject}
          title={t('taskList.settingsTitle')}
          style={{ fontSize: 'calc(13px * var(--font-scale))', gap: 5 }}
        >
          <Icon name="settings" size={13} strokeWidth={2} />
          {t('taskList.settings')}
        </Button>}
      </div>

      {/* Archive-view banner */}
      {showArchived && (
        <div style={{
          display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0,
          padding: '8px 20px', fontSize: 'calc(13px * var(--font-scale))', color: 'var(--meta)',
          background: 'color-mix(in oklab, var(--accent), transparent 94%)',
          borderBottom: '1px solid var(--border-soft)',
        }}>
          <Icon name="archive" size={13} strokeWidth={2} />
          {t('taskList.viewingArchived')}
          <span style={{ marginLeft: 'auto', fontSize: 'calc(13px * var(--font-scale))' }}>
            {t('taskList.taskCount', { count: visibleTasks.length })}
          </span>
        </div>
      )}

      {/* Kanban board */}
      {compact && <MobileTaskSelection
        key={JSON.stringify([activeProject?.id, activeWorkflowId, showArchived, mobileStep])}
        projectId={activeProject?.id} tasks={mobileTasks} showArchived={showArchived}
        canArchive={can('task.archive')} canDelete={can('task.delete')}
        canCleanWorkspace={!bound && can('file.edit')}
        onArchiveTask={(id, clean) => archiveTask(id, activeProject!.id, clean)}
        onRestoreTask={id => unarchiveTask(id, activeProject!.id)}
        onDeleteTask={(id, clean) => deleteTask(id, activeProject!.id, clean)}
        onError={setTaskActionError}>
        {selection => <TaskBoardMotion className="mobile-task-list"
        scope={motionScope && JSON.stringify([motionScope, mobileStep])}
        layout={JSON.stringify([mobileTasks.map(task => task.id)])}>
        {taskActionError && <p className="mobile-task-notice" role="status">{taskActionError}</p>}
        {loading && <div role="status">{t('common.loading')}</div>}
        {!loading && mobileTasks.length === 0 && <p className="mobile-empty">{t('mobile.emptyTasks')}</p>}
        {mobileTasks.map(task => <MobileTaskRow key={task.id} title={task.title} status={task.status} archived={showArchived}
          projectId={activeProject?.id} taskId={task.id} readOnly={!canEdit}
          selectionMode={selection.active} selected={selection.selectedIds.includes(task.id)}
          current={task.id === selectedTaskId}
          selectionDisabled={selection.disabled || hasActiveTaskExecution(task)}
          onSelect={() => selection.select(task.id)}
          canStart={can('task.run') && canStartUnstartedTask(task)}
          starting={startingTaskId === task.id} onStart={() => setConfirmStartTaskId(task.id)}
          canArchive={can('task.archive') && !hasActiveTaskExecution(task)} canDelete={can('task.delete') && !hasActiveTaskExecution(task)}
          onOpen={() => handleSelectTask(task.id)}
          onArchive={() => setArchiveTarget({ id: task.id, title: task.title })}
          onRestore={() => { void handleUnarchive(task.id) }}
          onDelete={() => setConfirmDeleteTaskId(task.id)}>
          <span className="mobile-task-row-title">{task.title}</span>
          <span className="mobile-task-row-meta"><StatusBadge status={task.status} loading={['running', 'reviewing', 'retrying'].includes(task.status)} label={t(`status.${task.status === 'completed' ? 'passed' : task.status || 'ready'}` as 'status.ready')} />{task.creator_name && <span>{t('taskList.creator')}：{task.creator_name}</span>}<span>{lanes.find(lane => lane.key === getCardLane(task.id))?.label}</span><time>{new Date(task.updated_at || task.created_at).toLocaleString(locale, { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })}</time></span>
        </MobileTaskRow>)}
      </TaskBoardMotion>}
      </MobileTaskSelection>}
      {!compact && taskActionError && <p role="alert" className="task-board-load-error">{taskActionError}</p>}
      {!compact && <TaskBoardMotion className={`desktop-task-board ${boardView === 'table' ? 'task-board-table' : 'task-board-lanes'}`}
        scope={boardView !== 'table' && motionScope ? JSON.stringify([motionScope, boardView, boardLanes.map(lane => lane.key)]) : null}
        layout={JSON.stringify(boardLanes.map(lane => (boardTasksByLane[lane.key] || []).map(task => task.id)))}>
        {loading && (
          <div className="task-board-loading">
            {t('common.loading')}
          </div>
        )}
        {!loading && listError && listQuery?.projectId === activeProject?.id && <p role="alert" className="task-board-load-error">
          {activeProject?.access_status === 'invalid' ? t('layout.remoteAccessInvalidHint') : listError}
        </p>}

        {!loading && !activeProject && (
          <EmptyState
            className="empty-state-canvas"
            icon={<Icon name="folder" size={48} strokeWidth={1.5} />}
            title={t('taskList.selectProjectEmpty')}
          />
        )}

        {!loading && activeProject && boardView !== 'table' && boardLanes.map((lane) => {
          const laneTasks = boardTasksByLane[lane.key] || []
          return (
            <div key={lane.key} className="task-board-lane" style={{ '--task-lane-color': lane.color } as React.CSSProperties}>
              <div className="task-board-lane-header">
                <div className="task-board-lane-heading">
                  <span className="task-board-lane-dot" />
                  {lane.label}
                  <span className="task-board-lane-count">({laneTasks.length})</span>
                </div>
                {boardView === 'lanes' && canCreateTask && !showArchived && (
                  <Button
                    variant="ghost"
                    aria-label={t('taskList.addTaskToLane', { lane: lane.label })}
                    title={t('taskList.addTaskToLane', { lane: lane.label })}
                    onClick={() => openNewPanel(lane.key)}
                    className="task-board-lane-add"
                  >
                    {t('taskList.add')}
                  </Button>
                )}
              </div>
              <div
                className="task-board-lane-body"
                data-board-lane={lane.key}
                data-drag-over={(boardView === 'lanes' && dragOverLane === lane.key) || undefined}
                onDragOver={boardView === 'lanes' ? (e) => onDragOver(e, lane.key) : undefined}
                onDragLeave={onDragLeave}
                onDrop={boardView === 'lanes' ? (e) => onDrop(e, lane.key) : undefined}
              >
                {laneTasks.map((task) => <TaskBoardCard
                  key={task.id}
                  task={task}
                  projectId={activeProject?.id}
                  durationNowMs={durationNowMs}
                  showArchived={showArchived}
                  starting={startingTaskId === task.id}
                  readOnly={!canEdit}
                  canRun={can('task.run')} canArchive={can('task.archive')} canDelete={can('task.delete')}
                  draggable={boardView === 'lanes'}
                  dragging={boardView === 'lanes' && dragId === task.id}
                  onOpen={() => handleSelectTask(task.id)}
                  onStart={() => setConfirmStartTaskId(task.id)}
                  onArchive={() => setArchiveTarget({ id: task.id, title: task.title })}
                  onRestore={() => { void handleUnarchive(task.id) }}
                  onDelete={() => setConfirmDeleteTaskId(task.id)}
                  onDragStart={(event) => onDragStart(event, task.id)}
                  onDragEnd={onDragEnd}
                />)}
              </div>
            </div>
          )
        })}

        {/* Grouped table view with multi-select bulk actions. */}
        {!loading && activeProject && boardView === 'table' && (
          <TaskTableView
            projectId={activeProject.id}
            key={`${activeProject.id}:${showArchived}`}
            readOnly={!can('task.archive') && !can('task.delete')}
            canArchive={can('task.archive')} canDelete={can('task.delete')}
            canCreateTask={canCreateTask}
            canCleanWorkspace={!bound && can('file.edit')}
            lanes={lanes}
            tasksByLane={tasksByLane}
            showArchived={showArchived}
            durationNowMs={durationNowMs}
            onOpenTask={handleSelectTask}
            onAddTask={openNewPanel}
            onArchiveTask={(taskId, deleteWorkspace) => archiveTask(taskId, activeProject.id, deleteWorkspace)}
            onDeleteTask={(taskId, deleteWorkspace) => deleteTask(taskId, activeProject.id, deleteWorkspace)}
            onError={(message) => {
              setTaskActionError(message)
              setTimeout(() => setTaskActionError(''), 3000)
            }}
          />
        )}
      </TaskBoardMotion>}

      {canCreateTask && createRequest && activeProject && (
        <TaskCreatePanel
          key={createRequest.id}
          project={activeProject}
          workflowId={activeWorkflowId}
          lanes={lanes}
          initialStepKey={createRequest.stepKey}
          onClose={() => setCreateRequest(null)}
        />
      )}

      {/* ── Schedule dialog ── */}
      {can('workflow.hooks') && hooksOpen && activeProject && activeWorkflowId && <WorkflowHookManagerDialog key={`${activeProject.id}:${activeWorkflowId}`} projectId={activeProject.id} workflowId={activeWorkflowId} workflowName={activeWorkflowName || ""} onClose={() => setHooksOpen(false)} />}
      {can('action.manage') && shortcutSettingsOpen && activeProject && activeWorkflowId && <WorkflowShortcutSettingsDialog
        key={`${activeProject.id}:${activeWorkflowId}`}
        projectId={activeProject.id}
        workflowId={activeWorkflowId}
        workflowName={activeWorkflowName || ''}
        workflowButtons={Array.isArray(activeProject.steps?.quickButtons) ? activeProject.steps.quickButtons : []}
        selectedIds={Array.isArray(activeProject.steps?.projectQuickButtonIds) ? activeProject.steps.projectQuickButtonIds : undefined}
        inheritByDefault={activeProject.steps?.inheritProjectQuickButtons === true}
        onClose={() => setShortcutSettingsOpen(false)}
        onSave={async (selectedIds, workflowButtons) => {
          await saveSteps(activeProject.id, { ...activeProject.steps, projectQuickButtonIds: selectedIds, quickButtons: workflowButtons })
        }}
      />}
      {can('schedule.read') && showScheduleDialog && (
        <div
          className="modal-overlay schedule-dialog-overlay"
          role="presentation"
          style={{ zIndex: 1000, padding: 12 }}
        >
          <ResizablePanel
            className="modal schedule-dialog"
            role="dialog"
            aria-modal="true"
            aria-label={t('schedules.title')}
            style={{ width: 'min(1500px, 96vw)', height: 'min(1080px, calc(100dvh - 24px))', maxHeight: 'calc(100dvh - 24px)' }}
          >
            <SchedulePage
              onClose={() => setShowScheduleDialog(false)}
              onCountChange={setScheduleCount}
            />
          </ResizablePanel>
        </div>
      )}

      <ProjectShareDialog
        project={managedMode !== true && showShareDialog ? activeProject : null}
        onClose={() => setShowShareDialog(false)}
      />

      <ProjectSettingsPanel
        project={canOpenSettings && showSettingsPanel ? activeProject : null}
        onClose={() => setShowSettingsPanel(false)}
      />

      {/* ── Task detail slide-in panel from right ── */}
      {selectedTaskId && (
        <>
          {/* Backdrop */}
          <div
            onClick={closeTask}
            style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.2)', zIndex: 999 }}
          />
          <TaskDetailFirstFrame key={compact ? JSON.stringify([searchParams.get('project') || activeProject?.name, selectedTaskId]) : undefined}
            enabled={compact} waitingForRoute={searchParams.get('task') !== selectedTaskId}
            title={tasks.find(task => task.id === selectedTaskId)?.title} onClose={closeTask}>
            <TaskDetail taskId={selectedTaskId} onClose={closeTask} prioritizeHistory={compact} />
          </TaskDetailFirstFrame>
        </>
      )}

      <TaskStartConfirmation
        open={confirmStartTaskId !== null}
        title={tasks.find((task) => task.id === confirmStartTaskId)?.title}
        onConfirm={handleStartConfirm}
        onCancel={() => setConfirmStartTaskId(null)}
      />

      <DeleteTaskConfirmation
        open={confirmDeleteTaskId !== null}
        count={1}
        busy={deletingTask}
        onConfirm={handleDeleteConfirm}
        onCancel={() => setConfirmDeleteTaskId(null)}
      />

      {archiveTarget && <ArchiveExperienceDialog key={archiveTarget.id}
        task={archiveTarget} projectId={activeProject?.id}
        onClose={() => setArchiveTarget(null)}
        onArchived={(taskId) => {
          setCardLanes((prev) => { const next = { ...prev }; delete next[taskId]; return next })
          setArchiveTarget(null)
        }} />}

      {can('file.edit') && memoryOpen && activeProject && (
        <ProjectMemoryPanel key={activeProject.id} projectId={activeProject.id}
          onClose={() => setMemoryOpen(false)} />
      )}
    </>
  )
}
