import {atlasToolEvent} from '../components/digital-person/atlasToolEvents'
import { dispatchProactiveMessage } from '../components/digital-person/digitalPersonProactive'
import { usePrototypeStore } from '../stores/prototypeStore'
import { postAndroidNotification } from '../utils/completionNotifications'
import { gatewayFetch, gatewayResourceUrl } from '../utils/gatewayWorkspacePath'
import { CUSTOM, isCustom, isToolEvent } from '../utils/agui'
import { OUTPUT_CHANGED } from '../api/speechOutput'
import { invalidateSpeechOutputSettings } from '../utils/speechOutputSettings'
/**
 * useWebSocket — WebSocket connection with auto-reconnect.
 *
 * Connects to the daemon's /ws endpoint. Forwards incoming events
 * to the stores, and subscribes the server to a narrowed event set so
 * this client only receives what it actually renders:
 * - full streams for the task detail currently open;
 * - status-only events for every task in the current project (list refresh);
 * - session streams for active assistant chats (flow_gen / task_create /
 *   session_chat).
 * Reconnects with exponential backoff on disconnect and re-subscribes.
 */

import { useEffect, useRef, useCallback } from 'react'
import { create } from 'zustand'
import { handleRoundtableEvent, ROUNDTABLE_CHANNEL, useRoundtableMessages } from '../components/roundtable/useRoundtable'
import { useShallow } from 'zustand/react/shallow'
import { useTaskStore } from '../stores/taskStore'
import { useWorkflowGenStore } from '../stores/workflowGenStore'
import { useTaskDraftStore } from '../stores/taskDraftStore'
import { CHAT_SESSION_CHANNELS, useChatListStore, useChatSessionStore } from '../stores/chatSessionStore'
import { useChatExecutionConfigStore } from '../stores/chatExecutionConfigStore'
import { useRecentActivityStore } from '../stores/recentActivityStore'
import { useProjectStore } from '../stores/projectStore'
import { completionNotice, notificationUrl, notifyCompletion, unwatchPendingCompletion, completionScopeName,
  type CompletionNotice } from '../utils/completionNotifications'
import { clearBrowserPushWatch, syncBrowserPush } from '../utils/browserPush'
import { useGatewaySessionStore } from '../stores/gatewaySessionStore'
import { useWebSocketConnectionStore } from '../stores/webSocketConnectionStore'
import { isGatewayRemoteBrowser } from '../utils/gatewayRemote'
import { GATEWAY_RETRY_LIMIT, GATEWAY_STABLE_MS, useGatewayRecoveryStore } from '../stores/gatewayRecoveryStore'

const WS_RECONNECT_BASE_MS = 1000
const WS_RECONNECT_MAX_MS = 30000

function notificationUrlFor(notice: CompletionNotice): string {
  const projects = useProjectStore.getState()
  const projectName = projects.projects.find((project) => project.id === notice.projectId)?.name
    || projects.activeProject?.name
  const workflowId = notice.taskId
    ? useTaskStore.getState().tasks.find((task) => task.id === notice.taskId)?.workflow_id
    : undefined
  return notificationUrl(notice, projectName, workflowId)
}

/**
 * Which task detail panels are open (full event streams). Populated by
 * pages that render a task detail (e.g. TaskList) via setDetailTaskIds.
 */
export const useWsSubscriptionStore = create<{ taskIds: string[]; remoteProjectIds: string[]; chatProjectIds: string[] }>(() => ({
  taskIds: [],
  remoteProjectIds: [],
  chatProjectIds: [],
}))

export function setDetailTaskIds(taskIds: string[]) {
  useWsSubscriptionStore.setState({ taskIds })
}

let notifySubscriptionChange: (() => void) | null = null
let verifyConnection: (() => void) | null = null

/**
 * 立即把当前订阅状态推给服务端。用于「会话创建后、引擎调用前」先完成订阅，
 * 避免服务端按 session_ids 过滤时丢掉该会话的首条事件（TEXT_MESSAGE_START 含
 * prompt），导致消息迟迟不出现、提示词丢失。
 */
export function flushWsSubscriptionNow() {
  notifySubscriptionChange?.()
  verifyConnection?.()
}

export function useWebSocket() {
  const gateway = isGatewayRemoteBrowser()
  const paused = useGatewayRecoveryStore(state => state.paused)
  const retryRevision = useGatewayRecoveryStore(state => state.retryRevision)
  const sockets = useRef(new Map<string, WebSocket>())
  const scopeKey = useGatewaySessionStore(s => JSON.stringify(
    s.session?.projects?.map(project => project.host_project_id) ?? [''],
  ))
  const handleEvent = useTaskStore((s) => s.handleWsEvent)
  const handleGenEvent = useWorkflowGenStore((s) => s.handleWsEvent)
  const handleTaskDraftEvent = useTaskDraftStore((s) => s.handleWsEvent)
  const handleChatSessionEvent = useChatSessionStore((s) => s.handleWsEvent)

  // Stable inputs for the subscription: only change when task ids / session
  // ids actually change (message chunks mutate session content, not keys).
  const detailTaskIds = useWsSubscriptionStore((s) => s.taskIds)
  const remoteProjectIds = useWsSubscriptionStore((s) => s.remoteProjectIds)
  const chatProjectIds = useWsSubscriptionStore((s) => s.chatProjectIds)
  const tasks = useTaskStore(useShallow((s) => s.tasks))
  const prototypeSessionIds = usePrototypeStore(useShallow((s) => Object.keys(s.sessions)))
  const genSessionIds = useWorkflowGenStore(useShallow((s) => Object.keys(s.sessions)))
  const draftSessionIds = useTaskDraftStore(useShallow((s) => Object.keys(s.sessions)))
  const chatSessionIds = useChatSessionStore(useShallow((s) => Object.keys(s.sessions)))
  const roundtableSessionIds = useRoundtableMessages(useShallow((s) => Object.keys(s.sessions)))
  const sidebarChatSessionIds = useChatListStore(
    useShallow((s) => Object.values(s.sessionsByProject).flat().map((session) => session.id)),
  )
  const recentTargets = useRecentActivityStore(s => s.targets)
  const activeProjectId = useProjectStore((s) => s.activeProject?.id)

  const send = useCallback((msg: object) => {
    for (const [projectId, socket] of sockets.current) {
      if (socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify(projectId && 'type' in msg && msg.type === 'subscribe'
          ? { ...msg, project_id: projectId } : msg))
      }
    }
  }, [])

  const buildSubscription = useCallback(() => ({
    type: 'subscribe',
    project_id: useProjectStore.getState().activeProject?.id,
    remote_project_ids: [...new Set([
      ...useWsSubscriptionStore.getState().remoteProjectIds,
      ...useWsSubscriptionStore.getState().chatProjectIds,
      ...useRecentActivityStore.getState().targets.map(target => target.projectId)
        .filter(id => useProjectStore.getState().projects.some(project => project.id === id && project.type === 'remote')),
    ])],
    task_ids: useWsSubscriptionStore.getState().taskIds,
    status_only_task_ids: [...new Set([
      ...useTaskStore.getState().tasks.map((t) => t.id),
      ...useRecentActivityStore.getState().targets.filter(target => target.kind === 'task').map(target => target.id),
    ])],
    session_ids: [...new Set([
      ...useRecentActivityStore.getState().targets.filter(target => target.kind === 'session').map(target => target.id),
      ...Object.keys(usePrototypeStore.getState().sessions),
      ...Object.keys(useWorkflowGenStore.getState().sessions),
      ...Object.keys(useTaskDraftStore.getState().sessions),
      ...Object.keys(useChatSessionStore.getState().sessions),
      ...Object.keys(useRoundtableMessages.getState().sessions),
      ...Object.values(useChatListStore.getState().sessionsByProject).flat().map((session) => session.id),
    ])],
    channels: ['channel_bots', 'digital_person', 'task_board'],
  }), [])

  const flushSubscription = useCallback(() => {
    send(buildSubscription())
  }, [buildSubscription, send])

  useEffect(() => {
    notifySubscriptionChange = flushSubscription
    return () => { notifySubscriptionChange = null }
  }, [flushSubscription])

  // Re-send the subscription whenever the derived set changes. The set only
  // changes on user-driven actions (open detail, create/switch a session,
  // task list refresh) — never per event chunk — so sending immediately is
  // cheap and keeps the subscribe-before-stream race window minimal.
  useEffect(() => {
    flushSubscription()
    const project = useProjectStore.getState().activeProject
    postAndroidNotification({ type: 'project', projectId: project?.id || '', projectName: project?.name || '' })
    if (project) {
      void syncBrowserPush({
        projectId: project.id, projectName: project.name,
        sessionIds: [...new Set([
          ...Object.keys(usePrototypeStore.getState().sessions),
          ...Object.keys(useWorkflowGenStore.getState().sessions),
          ...Object.keys(useTaskDraftStore.getState().sessions),
          ...Object.keys(useChatSessionStore.getState().sessions),
          ...Object.keys(useRoundtableMessages.getState().sessions),
          ...Object.values(useChatListStore.getState().sessionsByProject).flat().map((session) => session.id),
        ])],
        taskIds: useTaskStore.getState().tasks.map((task) => task.id),
      }).catch((error) => console.warn('[Push] subscription update failed:', error))
    } else {
      void clearBrowserPushWatch().catch(() => undefined)
    }
  }, [flushSubscription, detailTaskIds, remoteProjectIds, chatProjectIds, tasks, prototypeSessionIds, genSessionIds, draftSessionIds, chatSessionIds, roundtableSessionIds, sidebarChatSessionIds, activeProjectId, recentTargets])

  useEffect(() => {
    const checks: Array<() => void> = []
    const checkAll = () => checks.forEach(check => check())
    verifyConnection = checkAll
    const cleanups = (gateway && paused ? [] : JSON.parse(scopeKey) as string[]).map(scopeId => {
      const wsRef: { current: WebSocket | null } = { current: null }
      const send = (message: object) => {
        if (wsRef.current?.readyState === WebSocket.OPEN) wsRef.current.send(JSON.stringify(message))
      }
      let active = true
      let hasOpened = false
      let reconnectAttempt = 0
      let reconnectTimer: ReturnType<typeof setTimeout> | null = null
      let resumeTimer: ReturnType<typeof setTimeout> | null = null
      let heartbeatTimer: ReturnType<typeof setInterval> | null = null
      let heartbeatTimeout: ReturnType<typeof setTimeout> | null = null
      let connectTimeout: ReturnType<typeof setTimeout> | null = null
      let stableTimer: ReturnType<typeof setTimeout> | null = null
      let heartbeatNonce = 0
      let heartbeatStartedAt: number | null = null
      let disconnectedAt = 0
      // 流式输出时 token 事件每秒可达数十条，逐条同步 setState 会让 ChatPage
      // 每个 token 全量 re-render（实测平均帧 58ms、最重 159ms）。把会话事件
      // 攒到下一帧一次性同步应用：同一任务内的多次 set 被 React 18 自动批处理，
      // 每帧只 commit 一次。隐藏页/卸载时立即 flush，事件不丢。
      let chatEventQueue: object[] = []
      let chatFlushFrame = 0
      const flushChatEvents = () => {
        chatFlushFrame = 0
        const queued = chatEventQueue
        chatEventQueue = []
        for (const item of queued) handleChatSessionEvent(item as Parameters<typeof handleChatSessionEvent>[0])
      }
      const queueChatEvent = (parsed: object) => {
        chatEventQueue.push(parsed)
        if (chatFlushFrame) return
        if (document.hidden || typeof requestAnimationFrame === 'undefined') { flushChatEvents(); return }
        chatFlushFrame = requestAnimationFrame(flushChatEvents)
      }
      const clearSocketTimers = () => {
        if (heartbeatTimer) clearInterval(heartbeatTimer)
        if (heartbeatTimeout) clearTimeout(heartbeatTimeout)
        if (connectTimeout) clearTimeout(connectTimeout)
        if (stableTimer) clearTimeout(stableTimer)
        stableTimer = null
        heartbeatTimer = heartbeatTimeout = connectTimeout = null
        heartbeatStartedAt = null
        useWebSocketConnectionStore.setState({ connected: [...sockets.current.values()].some(socket => socket.readyState === WebSocket.OPEN), latencyMs: null })
      }

      const connect = () => {
        if (!active || (gateway && useGatewayRecoveryStore.getState().paused)) return
        if (
          wsRef.current?.readyState === WebSocket.OPEN ||
          wsRef.current?.readyState === WebSocket.CONNECTING
        ) return

        const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
        const ws = new WebSocket(gatewayResourceUrl(`${protocol}//${window.location.host}/ws${scopeId ? `?project_id=${encodeURIComponent(scopeId)}` : ''}`))
        wsRef.current = ws
        sockets.current.set(scopeId, ws)
        connectTimeout = setTimeout(() => {
          if (wsRef.current === ws && ws.readyState === WebSocket.CONNECTING) ws.close()
        }, 10000)

        ws.onopen = () => {
          if (!active || wsRef.current !== ws) return
          clearSocketTimers()
          useWebSocketConnectionStore.setState({ connected: true })
          console.log('[WS] connected')
          const isReconnect = hasOpened
          hasOpened = true
          // A socket that opens then immediately closes is not a recovery.
          if (gateway) stableTimer = setTimeout(() => { reconnectAttempt = 0 }, GATEWAY_STABLE_MS)
          else reconnectAttempt = 0
          // Narrow the server-side fan-out to what this client renders.
          flushSubscription()
          // A reconnect (e.g. daemon restart) may have changed persisted task
          // state; re-fetch so the board reflects recovered runs immediately.
          const projectId = scopeId || useProjectStore.getState().activeProject?.id
          if (isReconnect) {
            const speechChanged = new Event(OUTPUT_CHANGED)
            invalidateSpeechOutputSettings(speechChanged)
            window.dispatchEvent(speechChanged)
            const project = useProjectStore.getState().activeProject
            if (projectId && project?.type !== 'remote') {
              useProjectStore.getState().refreshProjects()
              if (projectId === project?.id) void useTaskStore.getState().fetchTasks(projectId)
              useChatListStore.getState().refreshSessions(projectId)
            }
            window.dispatchEvent(new Event('workstep:reconnected'))
            if (projectId && disconnectedAt && document.visibilityState === 'hidden') {
              const since = disconnectedAt
              const subscription = buildSubscription()
              void gatewayFetch(`/api/completion-notifications/recent?${new URLSearchParams({
                project_id: projectId, since: String(since),
              })}`).then(async (response) => {
                if (!response.ok) return
                const payload = await response.json() as { events: Record<string, string>[] }
                for (const event of payload.events) {
                  const notice = completionNotice(event)
                  if (!notice || !(notice.sessionId && subscription.session_ids.includes(notice.sessionId)
                    || notice.taskId && (subscription.task_ids.includes(notice.taskId)
                      || subscription.status_only_task_ids.includes(notice.taskId)))) continue
                  notifyCompletion(notice, notificationUrlFor(notice))
                }
              }).catch(() => undefined)
            }
          }
          disconnectedAt = 0
          heartbeatTimer = setInterval(() => {
            if (document.visibilityState === 'hidden' || heartbeatTimeout) return
            heartbeatStartedAt = window.performance.now()
            send({ type: 'ping', nonce: ++heartbeatNonce })
            heartbeatTimeout = setTimeout(restart, 10000)
          }, 20000)
        }
        ws.onmessage = (event) => {
          if (!active || wsRef.current !== ws) return
          try {
            const parsed = JSON.parse(event.data)
            if(isToolEvent(parsed)&&CHAT_SESSION_CHANNELS.includes(parsed.channel||'')){
              window.dispatchEvent(new window.CustomEvent(atlasToolEvent,{detail:parsed}))
            }
            dispatchProactiveMessage(parsed)
            useChatExecutionConfigStore.getState().handleWsEvent(parsed)
            if (parsed.type === 'pong') {
              if (parsed.nonce === heartbeatNonce && heartbeatTimeout) {
                if (heartbeatStartedAt !== null)
                  useWebSocketConnectionStore.setState({ latencyMs: Math.max(0, Math.round(window.performance.now() - heartbeatStartedAt)) })
                clearTimeout(heartbeatTimeout)
                heartbeatTimeout = null
                heartbeatStartedAt = null
              }
              return
            }
            if (parsed.type === 'CUSTOM' && parsed.name === 'workstep.remote_project_status') {
              const projects = useProjectStore.getState()
              if (parsed.value?.project) projects.applyRemoteProject(parsed.value.project)
              const activeProjectId = projects.activeProject?.id
              if (projects.activeProject?.type !== 'remote' && activeProjectId && activeProjectId === parsed.value?.project_id && parsed.value?.status === 'connected') {
                void useTaskStore.getState().fetchTasks(activeProjectId)
                useChatListStore.getState().refreshSessions(activeProjectId)
                window.dispatchEvent(new Event('workstep:reconnected'))
              }
            }
            if (parsed.type === 'CUSTOM' && parsed.name === 'workstep.gateway_connection_changed') {
              window.dispatchEvent(new Event('workstep:gateway-connection-changed'))
            }
            if (parsed.type === 'CUSTOM' && parsed.name === 'workstep.digital_person_changed') {
              window.dispatchEvent(new Event('workstep:digital-person-changed'))
            }
            if (parsed.type === 'CUSTOM' && parsed.name === 'workstep.digital_calendar_changed') {
              window.dispatchEvent(new Event('workstep:digital-calendar-changed'))
            }
            if (parsed.type === 'CUSTOM' && parsed.name === 'workstep.speech_output_changed') {
              const speechChanged = new Event(OUTPUT_CHANGED)
              invalidateSpeechOutputSettings(speechChanged)
              window.dispatchEvent(speechChanged)
            }
            if (parsed.type === 'CUSTOM' && parsed.name === 'channel.session_changed') {
              const projectId = scopeId || useProjectStore.getState().activeProject?.id
              if (projectId && parsed.project_id === projectId) {
                useChatListStore.getState().refreshSessions(projectId)
              }
            }
            if (parsed.type === 'TEXT_MESSAGE_START' && parsed.role === 'assistant' && parsed.project_id && parsed.messageId && (parsed.session_id || parsed.task_id)) {
              const taskId = CHAT_SESSION_CHANNELS.includes(parsed.channel || '') && parsed.session_id ? null : parsed.task_id || null
              const watch = {
                id: `${parsed.project_id}:${parsed.session_id || parsed.task_id}:${parsed.messageId}`,
                projectId: parsed.project_id,
                sessionId: parsed.session_id || null,
                taskId,
              }
              postAndroidNotification({
                type: 'watch', ...watch, scopeName: completionScopeName(watch.projectId, watch),
                url: notificationUrlFor({ ...watch, outcome: 'succeeded', title: '', body: '' }),
              })
            }
            if (parsed.type === 'RUN_STARTED' && parsed.project_id && parsed.task_id && parsed.step_key && parsed.step_key !== 'null') {
              const watch = {
                id: `${parsed.project_id}:${parsed.task_id}:step:${parsed.step_key}`,
                projectId: parsed.project_id,
                taskId: parsed.task_id,
                stepKey: parsed.step_key,
              }
              postAndroidNotification({
                type: 'watch', ...watch, scopeName: completionScopeName(watch.projectId, watch),
                url: notificationUrlFor({ ...watch, sessionId: null, outcome: 'succeeded', title: '', body: '' }),
              })
            }
            const debugTask = parsed.task_id && useTaskStore.getState().tasks.some(task => task.id === parsed.task_id && task.is_debug)
            const notice = debugTask ? null : completionNotice(parsed)
            if (notice) {
              notifyCompletion(notice, notificationUrlFor(notice))
              postAndroidNotification({ type: 'unwatch', id: parsed.step_key
                ? `${parsed.project_id}:${parsed.task_id}:step:${parsed.step_key}` : notice.id })
              if (notice.sessionId) unwatchPendingCompletion(notice.projectId, { sessionId: notice.sessionId })
              if (notice.taskId) unwatchPendingCompletion(notice.projectId, { taskId: notice.taskId })
            }
            if (parsed.session_id && parsed.channel === 'prototype') usePrototypeStore.getState().handleWsEvent(parsed)
            if (parsed.session_id && parsed.channel === 'flow_gen') handleGenEvent(parsed)
            if (parsed.session_id && parsed.channel === 'task_create') handleTaskDraftEvent(parsed)
            if (parsed.channel === ROUNDTABLE_CHANNEL) handleRoundtableEvent(parsed)
            if (parsed.session_id && CHAT_SESSION_CHANNELS.includes(parsed.channel || '')) queueChatEvent(parsed)
            void useRecentActivityStore.getState().handleWsEvent(parsed)
            handleEvent(parsed)
            if (isCustom(parsed, CUSTOM.taskCreated)
              && parsed.project_id === useProjectStore.getState().activeProject?.id) flushSubscription()
          } catch (error) {
            console.warn('[WS] invalid message:', error)
          }
        }
        ws.onerror = () => ws.close()
        ws.onclose = (event) => {
          if (wsRef.current !== ws) return
          disconnectedAt = Date.now() / 1000
          wsRef.current = null
          sockets.current.delete(scopeId)
          clearSocketTimers()
          if (!active || reconnectTimer) return
          scheduleReconnect(event?.code)
        }
      }

      const scheduleReconnect = (code?: number) => {
        if (!active || reconnectTimer || (gateway && useGatewayRecoveryStore.getState().paused)) return
        if (gateway && reconnectAttempt >= GATEWAY_RETRY_LIMIT) {
          console.warn('[Gateway] automatic reconnect paused', { code, retries: reconnectAttempt })
          useGatewayRecoveryStore.getState().pause()
          return
        }
        const delay = Math.min(
          WS_RECONNECT_BASE_MS * 2 ** reconnectAttempt,
          WS_RECONNECT_MAX_MS,
        )
        reconnectAttempt++
        reconnectTimer = setTimeout(() => {
          reconnectTimer = null
          connect()
        }, delay)
      }

      const restart = () => {
        if (!active) return
        if (gateway) {
          if (useGatewayRecoveryStore.getState().paused || reconnectTimer) return
          if (wsRef.current) wsRef.current.close()
          else scheduleReconnect()
          return
        }
        if (reconnectTimer) clearTimeout(reconnectTimer)
        reconnectTimer = null
        sockets.current.delete(scopeId)
        clearSocketTimers()
        const old = wsRef.current
        wsRef.current = null
        old?.close()
        connect()
      }
      const resume = () => {
        if (document.visibilityState === 'hidden' || resumeTimer) return
        resumeTimer = setTimeout(() => {
          resumeTimer = null
          // 回到前台时 rAF 可能还在排队，先应用已收到的会话事件再探测连接。
          if (chatFlushFrame) { cancelAnimationFrame(chatFlushFrame); flushChatEvents() }
          checkConnection()
        }, 0)
      }
      const checkConnection = () => {
        if (!active || (gateway && useGatewayRecoveryStore.getState().paused)) return
        const ws = wsRef.current
        if (!ws || ws.readyState > WebSocket.OPEN) { restart(); return }
        if (ws.readyState !== WebSocket.OPEN) return
        // A long-idle mobile socket can still report OPEN after its network died.
        // Probe on focus/resume and send; a healthy connection needs no refresh.
        // Keep an outstanding probe's deadline even if focus fires repeatedly.
        if (heartbeatTimeout) return
        heartbeatStartedAt = window.performance.now()
        send({ type: 'ping', nonce: ++heartbeatNonce })
        heartbeatTimeout = setTimeout(restart, 3000)
      }
      checks.push(checkConnection)
      const pageShown = (event: PageTransitionEvent) => { if (event.persisted) resume() }
      document.addEventListener('visibilitychange', resume)
      window.addEventListener('online', resume)
      window.addEventListener('focus', resume)
      window.addEventListener('pageshow', pageShown)
      window.addEventListener('workstep:resume', resume)
      connect()
      return () => {
        active = false
        if (chatFlushFrame) { cancelAnimationFrame(chatFlushFrame); flushChatEvents() }
        clearSocketTimers()
        if (reconnectTimer) clearTimeout(reconnectTimer)
        if (resumeTimer) clearTimeout(resumeTimer)
        document.removeEventListener('visibilitychange', resume)
        window.removeEventListener('online', resume)
        window.removeEventListener('focus', resume)
        window.removeEventListener('pageshow', pageShown)
        window.removeEventListener('workstep:resume', resume)
        const ws = wsRef.current
        wsRef.current = null
        sockets.current.delete(scopeId)
        ws?.close()
      }
    })
    return () => {
      if (verifyConnection === checkAll) verifyConnection = null
      cleanups.forEach(cleanup => cleanup())
      useWebSocketConnectionStore.setState({ connected: false, latencyMs: null })
    }
  }, [scopeKey, handleEvent, handleGenEvent, handleTaskDraftEvent, handleChatSessionEvent, flushSubscription, send, buildSubscription, gateway, paused, retryRevision])

  return { send }
}
