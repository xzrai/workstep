import { preserveFirstOutput } from '../utils/firstOutput'
import { create } from 'zustand'
import { taskApi, type EngineInputItem, type Task, type TaskStepState } from '../api/client.ts'
import { useProjectStore } from './projectStore.ts'
import { useRecentVisitsStore } from './recentVisitsStore.ts'
import { zhCNT } from '../i18n'
import {
  CUSTOM,
  appendMessageContent,
  availableCommandInputItems,
  customValue,
  isCustom,
  isRunEvent,
  messageId,
} from '../utils/agui.ts'

/**
 * 单任务 / 单消息在前端 live 保留的事件上限。长任务（子代理、流式思考）可产生
 * 上万条事件，逐条整数组复制是 O(n²)，且事件在任务生命周期内从不释放——后台
 * 任务越多渲染进程内存涨得越快，是标签页 OOM 崩溃的主要来源之一。超限只保留
 * 最近 N 条；完整事件流服务端已持久化，展开详情时经 messageEvents 懒加载。
 */
const MAX_LIVE_EVENTS_PER_TASK = 2000
const taskRefreshRequests = new Map<string, Promise<Task>>()

function appendCappedEvent(events: TaskEvent[] | undefined, event: TaskEvent): TaskEvent[] {
  const combined = [...(events || []), event]
  return combined.length > MAX_LIVE_EVENTS_PER_TASK
    ? combined.slice(-MAX_LIVE_EVENTS_PER_TASK)
    : combined
}

export interface TaskEvent {
  schedule_run_id?: string | null
  type: string
  data?: Record<string, unknown>
  task_id?: string
  project_id?: string
  step_key?: string
  channel?: 'coordinator' | 'execution' | 'review' | 'archive_experience'
  message_id?: string
  orchestration?: import('../api/modelOrchestration').OrchestrationTrace
  engine?: string
  model?: string
  event_sequence?: number
  created_at?: string
  timestamp?: number
  /** AG-UI 标准字段 */
  messageId?: string
  name?: string
  value?: Record<string, unknown>
  role?: string
  delta?: string
  phase?: string
  source_item_id?: string
  content?: string
  prompt?: string
  artifact_round?: number
  status?: string
  status_reason?: string | null
  pending_confirmations?: Task['pending_confirmations']
  error?: string
  ended_at?: string
  started_at?: string
  retry?: boolean
  toolCallId?: string
  toolCallName?: string
  args?: unknown
  output?: unknown
  isError?: boolean
  sequence?: number
  actor?: { id?: string; name?: string; type?: LiveMessage['author_type']; username?: string;
    device_id?: string; device_name?: string; initiated_by_user_id?: string;
    initiated_by_username?: string; source_message_id?: string }
}

export interface LiveMessage {
  event_summary?: Record<string, unknown>
  schedule_run_id?: string | null
  id: string
  channel: 'coordinator' | 'execution' | 'review' | 'archive_experience'
  step_key?: string
  content: string
  events: TaskEvent[]
  status: string
  orchestration?: import('../api/modelOrchestration').OrchestrationTrace
  engine?: string
  model?: string
  prompt?: string
  artifact_round?: number | null
  created_at?: string
  started_at?: string
  restarted?: boolean
  role?: 'user' | 'assistant'
  author_id?: string
  author_username?: string
  author_name?: string
  author_type?: 'user' | 'assistant' | 'system' | 'scheduler' | 'coordinator'
  reply_to_message_id?: string
  initiated_by_user_id?: string
  initiated_by_username?: string
  author_device_id?: string
  author_device_name?: string
  proposals: Array<Record<string, unknown>>
}

export interface ArchiveExperienceDraft {
  found: boolean
  message_id: string | null
  experience: string
  has_experience: boolean
  events: TaskEvent[]
  prompt: string
}

interface TaskState {
  tasks: Task[]
  activeTaskId: string | null
  events: Record<string, TaskEvent[]> // task_id → events
  content: Record<string, string>     // task_id → accumulated text
  liveMessages: Record<string, Record<string, LiveMessage>>
  availableCommands: Record<string, Record<string, EngineInputItem[]>>
  loading: boolean
  listError: string | null
  listQuery: { projectId: string; workflowId: string | null; archived: boolean } | null
  /** Incremented on every task status WS event, so the sidebar can refresh flow running state. */
  taskStatusEvents: number
  /** task_id → incremented whenever a user chat message arrives over WS. */
  userMessageEvents: Record<string, number>

  fetchTasks: (projectId: string, workflowId?: string | null, archived?: boolean) => Promise<void>
  refreshTask: (taskId: string, projectId: string) => Promise<Task>
  setActiveTask: (id: string | null) => void
  createTask: (
    title: string,
    cwd: string,
    projectId: string,
    description?: string,
    startStepKey?: string,
    reviewOverrides?: Record<string, any> | null,
    workflowId?: string | null,
    autoStart?: boolean,
    scheduledStartAt?: string | null,
  ) => Promise<Task>
  runTask: (taskId: string, prompt: string, projectId: string) => Promise<void>
  cancelTask: (taskId: string, projectId: string) => Promise<void>
  pauseTask: (taskId: string, projectId: string) => Promise<void>
  renameTask: (taskId: string, title: string, projectId: string) => Promise<Task>
  updateTaskDescription: (
    taskId: string,
    description: string | undefined,
    projectId: string,
    reviewOverrides?: Record<string, any> | null,
  ) => Promise<Task>
  updateScheduledStart: (taskId: string, scheduledStartAt: string | null, projectId: string) => Promise<Task>
  deleteTask: (taskId: string, projectId: string, deleteWorkspace?: boolean) => Promise<void>
  archiveTask: (taskId: string, projectId: string, deleteWorkspace?: boolean) => Promise<void>
  getArchiveExperienceDraft: (taskId: string, projectId: string) => Promise<ArchiveExperienceDraft>
  prepareArchiveExperience: (taskId: string, projectId: string, messageId: string) => Promise<ArchiveExperienceDraft>
  stopArchiveExperience: (taskId: string, projectId: string, messageId: string) => Promise<boolean>
  confirmArchiveExperience: (taskId: string, projectId: string, experience: string, deleteWorkspace?: boolean) => Promise<void>
  unarchiveTask: (taskId: string, projectId: string) => Promise<void>
  copyTask: (taskId: string, newTitle: string, projectId: string) => Promise<void>
  handleWsEvent: (event: TaskEvent) => void
}

type TaskListQuery = NonNullable<TaskState['listQuery']>

const taskListRequests = new Map<string, {
  query: TaskListQuery
  promise: Promise<void>
  created: Set<string>
}>()

export function selectWorkflowTasks(tasks: Task[], workflowId: string | null, archived: boolean): Task[] {
  return tasks.filter(task => (
    !task.is_debug && Boolean(task.archived) === archived
    && (!workflowId || task.workflow_id === workflowId)
  ))
}

export const useTaskStore = create<TaskState>((set, get) => ({
  tasks: [],
  activeTaskId: null,
  events: {},
  content: {},
  liveMessages: {},
  availableCommands: {},
  loading: false,
  listError: null,
  listQuery: null,
  taskStatusEvents: 0,
  userMessageEvents: {},

  fetchTasks: async (projectId: string, workflowId?: string | null, archived?: boolean) => {
    const previous = get().listQuery
    // Background refreshes omit filters; retain the current board selection.
    const query = {
      projectId,
      workflowId: workflowId === undefined && previous?.projectId === projectId
        ? previous.workflowId : workflowId ?? null,
      archived: archived ?? (previous?.projectId === projectId ? previous.archived : false),
    }
    const requestKey = JSON.stringify(query)
    const existing = taskListRequests.get(requestKey)
    if (existing) {
      // The user may switch away and back while the first request is pending.
      // Re-select its query so that response is still allowed to update the board.
      if (get().listQuery !== existing.query) {
        set({ loading: true, listError: null, listQuery: existing.query,
          ...(previous?.projectId !== projectId ? { tasks: [], activeTaskId: null } : {}) })
      }
      return existing.promise
    }

    set({ loading: true, listError: null, listQuery: query,
      ...(previous?.projectId !== projectId ? { tasks: [], activeTaskId: null } : {}) })
    const created = new Set<string>()
    const promise = Promise.resolve()
      .then(() => taskApi.list(projectId, query.workflowId, query.archived))
      .then(({ tasks }) => {
        if (get().listQuery !== query) return
        const live = get().tasks.filter(task => created.has(task.id))
        if (!live.length) {
          set({ tasks, loading: false })
          return
        }
        const persisted = new Map(tasks.map(task => [task.id, task]))
        const arrivals = live.map(task => {
          const current = persisted.get(task.id)
          persisted.delete(task.id)
          if (!current) return task
          return (current.state_version ?? 0) > (task.state_version ?? 0) ? current : { ...task, cwd: current.cwd }
        })
        set({ tasks: [...arrivals, ...persisted.values()], loading: false })
      })
      .catch(error => {
        if (get().listQuery === query) set({ loading: false, listError: error instanceof Error ? error.message : zhCNT('taskList.loadFailed') })
      })
      .finally(() => {
        taskListRequests.delete(requestKey)
      })
    taskListRequests.set(requestKey, { query, promise, created })
    return promise
  },

  refreshTask: async (taskId, projectId) => {
    const key = `${projectId}:${taskId}`
    const pending = taskRefreshRequests.get(key)
    if (pending) return pending
    const request = taskApi.get(taskId, projectId).then((task) => {
      set((s) => ({
        tasks: s.tasks.some((item) => item.id === taskId)
          ? s.tasks.map((item) => item.id === taskId ? task : item)
          : [...s.tasks, task],
      }))
      return task
    }).finally(() => taskRefreshRequests.delete(key))
    taskRefreshRequests.set(key, request)
    return request
  },

  setActiveTask: (id) => set({ activeTaskId: id }),

  createTask: async (title, cwd, projectId, description, startStepKey, reviewOverrides, workflowId, autoStart, scheduledStartAt) => {
    const task = await taskApi.create(
      title,
      cwd,
      projectId,
      undefined,
      description,
      startStepKey || null,
      reviewOverrides || null,
      workflowId || null,
      autoStart,
      scheduledStartAt || null,
    )
    set((s) => ({
      tasks: s.tasks.some(item => item.id === task.id)
        ? s.tasks.map(item => item.id === task.id ? { ...item, cwd: task.cwd } : item)
        : [...s.tasks, task],
    }))
    return task
  },

  runTask: async (taskId, prompt, projectId) => {
    await taskApi.run(taskId, prompt, projectId)
    set((s) => ({
      content: { ...s.content, [taskId]: '' },
      events: { ...s.events, [taskId]: [] },
    }))
  },

  cancelTask: async (taskId, projectId) => {
    await taskApi.cancel(taskId, projectId)
  },

  pauseTask: async (taskId, projectId) => {
    await taskApi.pause(taskId, projectId)
    set((s) => ({
      tasks: s.tasks.map((t) =>
        t.id === taskId ? { ...t, status: 'stopped', status_reason: 'user_stop', pending_confirmations: [] } : t,
      ),
    }))
  },

  renameTask: async (taskId, title, projectId) => {
    const updated = await taskApi.rename(taskId, projectId, title)
    set((s) => ({ tasks: s.tasks.map((task) => task.id === taskId ? updated : task) }))
    return updated
  },

  updateTaskDescription: async (taskId, description, projectId, reviewOverrides) => {
    const updated = await taskApi.updateDescription(
      taskId,
      projectId,
      description,
      reviewOverrides,
    )
    set((s) => ({
      tasks: s.tasks.map((task) => task.id === taskId ? updated : task),
    }))
    return updated
  },

  updateScheduledStart: async (taskId, scheduledStartAt, projectId) => {
    const updated = await taskApi.updateScheduledStart(taskId, projectId, scheduledStartAt)
    set((s) => ({ tasks: s.tasks.map((task) => task.id === taskId ? updated : task) }))
    return updated
  },

  deleteTask: async (taskId, projectId, deleteWorkspace) => {
    await taskApi.delete(taskId, projectId, deleteWorkspace)
    useRecentVisitsStore.getState().removeTasks(projectId, [taskId])
    set((s) => ({
      tasks: s.tasks.filter((t) => t.id !== taskId),
      activeTaskId: s.activeTaskId === taskId ? null : s.activeTaskId,
    }))
  },

  archiveTask: async (taskId, projectId, deleteWorkspace) => {
    await taskApi.archive(taskId, projectId, deleteWorkspace)
    set((s) => ({
      tasks: s.tasks.map((t) => (t.id === taskId ? { ...t, archived: true } : t)),
    }))
  },

  getArchiveExperienceDraft: async (taskId, projectId) => {
    const result = await taskApi.getArchiveExperienceDraft(taskId, projectId)
    return {
      ...result,
      events: result.events as unknown as TaskEvent[],
    }
  },

  prepareArchiveExperience: async (taskId, projectId, messageId) => {
    const result = await taskApi.prepareArchiveExperience(taskId, projectId, messageId)
    return { ...result, found: true, events: [], prompt: '' }
  },

  stopArchiveExperience: async (taskId, projectId, messageId) => {
    const result = await taskApi.stopArchiveExperience(taskId, projectId, messageId)
    return result.stopped
  },

  confirmArchiveExperience: async (taskId, projectId, experience, deleteWorkspace) => {
    await taskApi.confirmArchiveExperience(taskId, projectId, experience, deleteWorkspace)
    set((s) => ({
      tasks: s.tasks.map((t) => (t.id === taskId ? { ...t, archived: true } : t)),
    }))
  },

  unarchiveTask: async (taskId, projectId) => {
    await taskApi.unarchive(taskId, projectId)
    set((s) => ({
      tasks: s.tasks.map((t) => (t.id === taskId ? { ...t, archived: false } : t)),
    }))
  },

  copyTask: async (taskId, newTitle, projectId) => {
    const copied = await taskApi.copy(taskId, projectId, newTitle)
    set((s) => ({ tasks: [...s.tasks, copied] }))
  },

  handleWsEvent: (event) => {
    if (isCustom(event, CUSTOM.taskCreated)) {
      const { listQuery, tasks } = get()
      const snapshot = customValue(event).task as Omit<Task, 'cwd'> | undefined
      if (typeof snapshot?.id !== 'string' || !Array.isArray(snapshot.steps) || !listQuery || event.project_id !== listQuery.projectId ||
        tasks.some(task => task.id === snapshot.id)) return
      const task = { ...snapshot, cwd: '' }
      if (!selectWorkflowTasks([task], listQuery.workflowId, listQuery.archived).length) return
      taskListRequests.get(JSON.stringify(listQuery))?.created.add(task.id)
      set({ tasks: [task, ...tasks] })
      return
    }
    const taskId = event.task_id
    if (!taskId) return
    if (isCustom(event, CUSTOM.taskUpdated)) {
      if (event.project_id) void get().refreshTask(taskId, String(event.project_id)).catch(() => undefined)
      return
    }
    const timedEvent = event.timestamp
      ? event
      : { ...event, timestamp: Date.now() }
    const mid = messageId(event)
    const isUserMessageEvent = (
      event.type === 'TEXT_MESSAGE_START'
      || event.type === 'TEXT_MESSAGE_CHUNK'
    ) && event.role === 'user'
    if (isUserMessageEvent) {
      useTaskStore.setState((st) => ({
        userMessageEvents: {
          ...st.userMessageEvents,
          [taskId]: (st.userMessageEvents[taskId] || 0) + 1,
        },
      }))
    }
    const isStatusEvent = isRunEvent(event)
      || isCustom(event, CUSTOM.status)
      || isCustom(event, CUSTOM.stepRetrying)
    if (isStatusEvent) {
      // Bump the counter so other consumers (e.g. statistics) can react.
      useTaskStore.setState((st) => ({ taskStatusEvents: st.taskStatusEvents + 1 }))
      // Update local per-project running state from the event's project_id.
      const eventId = event.project_id as string | undefined
      if (eventId) {
        const value = customValue(event)
        const status = (
          isCustom(event, CUSTOM.stepRetrying)
            ? 'retrying'
            : event.status ?? value.status
        ) as string || ''
        const isRunning = ['running', 'reviewing', 'retrying', 'rework'].includes(status)
        if (isRunning) {
          useProjectStore.getState().setProjectRunning(eventId, true)
        } else if (['passed', 'completed', 'failed', 'cancelled', 'ready', 'stopped', 'paused', 'waiting', 'skipped'].includes(status)) {
          // For the active project we have the full tasks array; check if
          // any task is still running before clearing the flag.
          const { activeProject } = useProjectStore.getState()
          if (activeProject?.id === eventId) {
            const taskStatusChange = !(event.step_key || value.step_key)
            const stillRunning = useTaskStore.getState().tasks.some((t) =>
              t.id === taskId && taskStatusChange ? status === 'running' : t.status === 'running')
            useProjectStore.getState().setProjectRunning(eventId, stillRunning)
          }
          // Non-active projects: leave as true (conservative; corrected on reload).
        }
      }
    }
    const isRecoveredEvent = isCustom(event, CUSTOM.runRecovered)
    if (isRecoveredEvent) {
      // Daemon restart resumed the run from its last completed step.
      useTaskStore.setState((st) => ({ taskStatusEvents: st.taskStatusEvents + 1 }))
    }

    set((s) => {
      if (isCustom(event, CUSTOM.availableCommandsUpdate)) {
        const scope = `${event.channel || 'execution'}:${event.step_key || ''}`
        return {
          availableCommands: {
            ...s.availableCommands,
            [taskId]: {
              ...(s.availableCommands[taskId] || {}),
              [scope]: availableCommandInputItems(customValue(event)),
            },
          },
        }
      }
      if (isCustom(event, CUSTOM.scheduledStart)) {
        const value = customValue(event)
        const scheduledAt = value.scheduled_start_at as string | null | undefined
        const scheduledState = value.scheduled_start_state as Task['scheduled_start_state']
        const scheduledError = value.scheduled_start_error as string | null | undefined
        return {
          tasks: s.tasks.map((task) => task.id === taskId
            ? {
                ...task,
                scheduled_start_at: scheduledAt,
                scheduled_start_state: scheduledState,
                scheduled_start_error: scheduledError,
              }
            : task),
          events: { ...s.events, [taskId]: appendCappedEvent(s.events[taskId], timedEvent) },
        }
      }
      if (mid) {
        const taskMessages = s.liveMessages[taskId] || {}
        const restarted = event.type === 'TEXT_MESSAGE_START' && event.retry === true
        const current: LiveMessage = (!restarted && taskMessages[mid]) || {
          id: mid,
          schedule_run_id: event.schedule_run_id,
          channel: event.channel || 'execution',
          step_key: event.step_key,
          role: event.type === 'TEXT_MESSAGE_START'
            ? (event.role === 'user' ? 'user' : 'assistant')
            : event.type === 'TEXT_MESSAGE_CHUNK' && event.role === 'user'
              ? 'user'
              : undefined,
          content: '',
          events: [],
          status: isUserMessageEvent ? 'succeeded' : 'running',
          engine: event.engine,
          model: event.model,
          prompt: event.type === 'TEXT_MESSAGE_START'
            ? String(event.prompt ?? (event.data as Record<string, unknown> | undefined)?.prompt ?? '')
            : undefined,
          artifact_round: typeof event.artifact_round === 'number'
            ? event.artifact_round
            : undefined,
          created_at: taskMessages[mid]?.created_at || event.created_at,
          started_at: event.started_at || event.created_at,
          restarted,
          author_id: event.actor?.id,
          author_name: event.actor?.name,
          author_type: event.actor?.type || (event.schedule_run_id && event.role === 'user' ? 'scheduler' : undefined),
          author_username: event.actor?.username,
          initiated_by_user_id: event.actor?.initiated_by_user_id,
          initiated_by_username: event.actor?.initiated_by_username,
          reply_to_message_id: event.actor?.source_message_id,
          author_device_id: event.actor?.device_id,
          author_device_name: event.actor?.device_name,
          proposals: [],
        }
        const nextContent = appendMessageContent(current.content, event)
        const nextStatus = event.type === 'TEXT_MESSAGE_END'
          ? String(event.status ?? 'succeeded')
          : current.status
        const nextProposals = isCustom(event, CUSTOM.actionProposal)
          ? [...current.proposals, customValue(event)]
          : current.proposals
        return {
          liveMessages: {
            ...s.liveMessages,
            [taskId]: {
              ...taskMessages,
              [mid]: {
                ...current,
                content: nextContent,
                status: nextStatus,
                role: current.role
                  ?? (event.type === 'TEXT_MESSAGE_CHUNK' && event.role === 'user'
                    ? 'user'
                    : undefined),
                ...(event.orchestration ? { orchestration: event.orchestration } : {}),
                engine: event.engine || current.engine,
                model: event.model || current.model,
                prompt: event.type === 'TEXT_MESSAGE_START'
                  ? String(event.prompt ?? (event.data as Record<string, unknown> | undefined)?.prompt ?? '')
                  : current.prompt,
                artifact_round: typeof event.artifact_round === 'number'
                  ? event.artifact_round
                  : current.artifact_round,
                created_at: current.created_at || event.created_at,
                started_at: current.started_at || event.started_at,
                restarted: current.restarted || restarted,
                author_id: current.author_id || event.actor?.id,
                author_name: current.author_name || event.actor?.name,
                author_device_id: current.author_device_id || event.actor?.device_id,
                author_device_name: current.author_device_name || event.actor?.device_name,
                proposals: nextProposals,
                event_summary: preserveFirstOutput(current.event_summary, [timedEvent]),
                events: appendCappedEvent(current.events, timedEvent),
              },
            },
          },
        }
      }
      const prevEvents = s.events[taskId] || []
      const prevContent = s.content[taskId] || ''

      let newContent = prevContent
      if (event.type === 'TEXT_MESSAGE_CHUNK') {
        newContent = appendMessageContent(prevContent, event)
      }

      let newTasks = s.tasks
      if (isRecoveredEvent) {
        const value = customValue(event)
        const recoveredAt = value.recovered_at as string | undefined
        const recoveredCount = Number(value.recovered_count ?? 1)
        newTasks = s.tasks.map((t) =>
          t.id === taskId
            ? {
                ...t,
                status: 'running',
                recovered_at: recoveredAt || t.recovered_at,
                recovered_count: recoveredCount,
              }
            : t,
        )
      }
      if (isStatusEvent) {
        const value = customValue(event)
        const status = (
          isCustom(event, CUSTOM.stepRetrying)
            ? 'retrying'
            : event.status ?? value.status
        ) as string
        const stepKey = event.step_key || value.step_key as string | undefined
        const isStepStatus = [
          'pending', 'ready', 'awaiting_start', 'running', 'reviewing', 'awaiting_review', 'retrying',
          'passed', 'rejected', 'failed', 'cancelled', 'skipped',
          'rework', 'rework_waiting',
        ].includes(status)
        const stepStatus = status as TaskStepState['status']
        const updateTaskStep = (task: Task) => ({
          ...task,
          steps: isStepStatus && stepKey
            ? (task.steps || []).map((step) =>
                step.step_key === stepKey ? {
                  ...step, status: stepStatus,
                  waiting_reason: status === 'awaiting_start' ? 'manual_start' : null,
                  error: status === 'failed' || status === 'cancelled'
                    ? String(event.error ?? value.error ?? step.error ?? '') || null
                    : null,
                } : step
              )
            : task.steps,
        })
        if (!stepKey && ['ready', 'queued', 'running', 'waiting', 'failed', 'stopped', 'completed', 'paused'].includes(status)) {
          const pending = (event.pending_confirmations ?? value.pending_confirmations ?? []) as NonNullable<Task['pending_confirmations']>
          newTasks = s.tasks.map((task) => task.id === taskId ? {
            ...task, status,
            status_reason: (event.status_reason ?? value.status_reason ?? null) as string | null,
            pending_confirmations: pending,
            steps: (task.steps || []).map((step) => ({ ...step,
              waiting_reason: pending.find((item) => item.step_key === step.step_key && item.reason !== 'manual_review')?.reason || null,
            })),
          } : task)
        } else if (stepKey && isStepStatus) {
          // Compatibility with older remote daemons: one waiting/failed step
          // must not override another branch that is still doing work.
          newTasks = s.tasks.map((task) => {
            if (task.id !== taskId) return task
            const updated = updateTaskStep(task)
            const steps = (updated.steps || []).filter((step) => step.in_workflow !== false)
            const active = steps.find((step) => ['running', 'reviewing', 'retrying', 'rework'].includes(step.status) && !step.waiting_reason)
            const pending = steps.filter((step) => step.status === 'awaiting_review' || step.status === 'awaiting_start' || step.waiting_reason)
              .map((step) => ({ step_key: step.step_key, reason: step.waiting_reason || (step.status === 'awaiting_start' ? 'manual_start' : 'manual_review') }))
            const state = active ? 'running' : pending.length ? 'waiting'
              : steps.some((step) => ['failed', 'rejected'].includes(step.status)) ? 'failed'
              : status === 'cancelled' ? 'stopped' : task.status
            const reason = active ? (active.status === 'reviewing' ? 'auto_review' : 'execution')
              : pending[0]?.reason || (state === 'failed' ? 'step_failed' : state === 'stopped' ? 'user_stop' : null)
            return { ...updated, status: state, status_reason: reason, pending_confirmations: pending }
          })
        }
      }

      return {
        tasks: newTasks,
        events: { ...s.events, [taskId]: appendCappedEvent(prevEvents, timedEvent) },
        content: { ...s.content, [taskId]: newContent },
      }
    })
  },
}))
