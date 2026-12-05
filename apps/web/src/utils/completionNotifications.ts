import { postAndroidCompletion } from '@workstep/gateway-ui/androidNotifications'
import { gatewayWorkspacePath } from './gatewayWorkspacePath'
import type { SandboxBridge } from './desktopSandbox'
import type { DesktopUpdateBridge } from '../stores/desktopUpdateStore'
import { completionScopeName } from './completionNotificationContext'
export { completionScopeName } from './completionNotificationContext'
export interface CompletionNotice {
  id: string
  projectId: string
  sessionId: string | null
  taskId: string | null
  stepKey?: string
  outcome: 'succeeded' | 'failed'
  title: string
  body: string
}

interface TerminalEvent {
  type?: string
  channel?: string
  project_id?: string
  session_id?: string
  task_id?: string
  messageId?: string
  status?: string
  review_outcome?: string
  step_key?: string
  sequence?: number
}

export function completionNotice(event: TerminalEvent): CompletionNotice | null {
  if (event.step_key && event.step_key !== 'null' && event.project_id && event.task_id &&
      (event.type === 'RUN_FINISHED' && event.status === 'passed' ||
       event.type === 'RUN_ERROR' && event.status === 'failed')) {
    const success = event.status === 'passed'
    return {
      id: `${event.project_id}:${event.task_id}:step:${event.step_key}:${event.sequence ?? event.status}`,
      projectId: event.project_id,
      sessionId: null,
      taskId: event.task_id,
      stepKey: event.step_key,
      outcome: success ? 'succeeded' : 'failed',
      title: success ? 'WorkStep 步骤完成' : 'WorkStep 步骤失败',
      body: `步骤 ${event.step_key} ${success ? '已通过' : '执行失败'}`,
    }
  }
  if (event.type !== 'TEXT_MESSAGE_END' || !event.project_id || !event.messageId) return null
  const taskId = event.channel === 'session_chat' && event.session_id ? null : event.task_id || null
  if (!event.session_id && !taskId) return null
  if (event.status !== 'succeeded' && event.status !== 'failed' && event.status !== 'error') return null
  if (event.review_outcome === 'stopped') return null
  const outcome = event.status === 'succeeded' && !['rejected', 'error'].includes(event.review_outcome || '') ? 'succeeded' : 'failed'
  return {
    id: `${event.project_id}:${event.session_id || event.task_id}:${event.messageId}`,
    projectId: event.project_id,
    sessionId: event.session_id || null,
    taskId,
    outcome,
    title: outcome === 'succeeded' ? 'WorkStep 回复完成' : 'WorkStep 回复失败',
    body: taskId
      ? `任务的回复${outcome === 'succeeded' ? '已完成' : '失败'}`
      : `会话的回复${outcome === 'succeeded' ? '已完成' : '失败'}`,
  }
}

export class CompletionDeduplicator {
  private seen = new Set<string>()
  has(id: string): boolean { return this.seen.has(id) }
  take(id: string): boolean {
    if (this.seen.has(id)) return false
    this.seen.add(id)
    if (this.seen.size > 1000) this.seen.delete(this.seen.values().next().value!)
    return true
  }
}

type NativeBridge = { postMessage: (message: string) => void }
type DesktopBridge = {
  calendar?: {invoke:(action:string,value:Record<string,unknown>)=>Promise<unknown>}
  feedback?: { open: () => Promise<void> }
  files?: {
    action: (path: string, action: 'open' | 'reveal' | 'save', opener?: string) => Promise<{ path?: string; canceled?: boolean }>
  }
  directories?: {
    openers: () => Promise<{ openers: import('../api/client').DirectoryOpener[] }>
    open: (path: string, opener: string) => Promise<{ opened: boolean; path: string }>
  }
  digitalPerson?: {
    sync: (state: {enabled:boolean;name?:string;role?:string;expression?:string;speaking?:boolean}) => Promise<void>
    onOpenChat: (callback:()=>void) => ()=>void
  }
  sandbox?: SandboxBridge
  updates?: DesktopUpdateBridge
  notify: (notice: CompletionNotice & { url: string }) => void
}

declare global {
  interface Window {
    WorkStepAndroid?: NativeBridge
    WorkStepIOS?: NativeBridge
    workstepDesktop?: DesktopBridge
  }
}

export function postAndroidNotification(message:{type:string;id?:string;projectId?:string;url?:string;[key:string]:unknown}):void {
 const prefix=gatewayWorkspacePath()
 const device=prefix?decodeURIComponent(prefix.split('/')[2]):undefined
 if(prefix && message.url && /^\/(?:chat|tasks)\?/.test(message.url))
  message={...message,url:prefix+message.url}
 postAndroidCompletion(message,device)
}

const deduplicator = new CompletionDeduplicator()

export function pendingCompletionId(projectId: string, scopeId: string): string {
  return `${projectId}:${scopeId}:pending`
}

export function watchPendingCompletion(projectId: string, scope: { sessionId?: string; taskId?: string }): void {
  const scopeId = scope.sessionId || scope.taskId
  if (!scopeId) return
  try {
    postAndroidNotification({
      type: 'watch', id: pendingCompletionId(projectId, scopeId), projectId,
      sessionId: scope.sessionId || null, taskId: scope.taskId || null,
      scopeName: completionScopeName(projectId, scope),
      url: window.location.pathname + window.location.search,
    })
  } catch (error) { console.warn('[Android] reply watch failed:', error) }
}

export function unwatchPendingCompletion(projectId: string, scope: { sessionId?: string; taskId?: string }): void {
  const scopeId = scope.sessionId || scope.taskId
  if (!scopeId) return
  try {
    postAndroidNotification({ type: 'unwatch', id: pendingCompletionId(projectId, scopeId) })
  } catch (error) { console.warn('[Android] reply unwatch failed:', error) }
}

export function watchAcceptedCompletion(projectId: string,
  scope: { sessionId?: string; taskId?: string }, messageId: string | undefined): void {
  const scopeId = scope.sessionId || scope.taskId
  if (!scopeId || !messageId) return
  unwatchPendingCompletion(projectId, scope)
  const id = `${projectId}:${scopeId}:${messageId}`
  // A fast reply may finish before the HTTP acknowledgement arrives.
  if (deduplicator.has(id)) return
  try {
    postAndroidNotification({ type: 'watch', id, projectId,
      sessionId: scope.sessionId || null, taskId: scope.taskId || null,
      scopeName: completionScopeName(projectId, scope),
      url: window.location.pathname + window.location.search,
    })
  } catch (error) { console.warn('[Android] accepted reply watch failed:', error) }
}

export function notifyCompletion(notice: CompletionNotice, url: string): void {
  if (!deduplicator.take(notice.id)) return
  const name = completionScopeName(notice.projectId, notice)
  const success = notice.outcome === 'succeeded'
  notice = { ...notice,
    title: `${name} · ${notice.stepKey ? '步骤' : '回复'}${success ? '完成' : '失败'}`,
    body: notice.stepKey
      ? `任务「${name}」：步骤 ${notice.stepKey} ${success ? '已通过' : '执行失败'}`
      : `${notice.taskId ? '任务' : '会话'}「${name}」的回复${success ? '已完成' : '失败'}`,
  }
  if (window.WorkStepAndroid || window.WorkStepIOS) {
    postAndroidNotification({ type: 'notify', ...notice, scopeName: name, url })
    return
  }
  if (window.workstepDesktop) {
    window.workstepDesktop.notify({ ...notice, url })
    return
  }
  if (document.visibilityState === 'visible') return
  if ('Notification' in window && Notification.permission === 'granted') {
    const notification = new Notification(notice.title, { body: notice.body, tag: notice.id })
    notification.onclick = () => { window.focus(); window.location.assign(url); notification.close() }
  }
}

export function notificationUrl(notice: CompletionNotice, projectName: string | undefined,
  workflowId?: string | null): string {
  const project = encodeURIComponent(projectName || '')
  if (notice.taskId) return `/tasks?project=${project}${workflowId ? `&workflow=${encodeURIComponent(workflowId)}` : ''}&task=${encodeURIComponent(notice.taskId)}`
  return `/chat?project=${project}&session=${encodeURIComponent(notice.sessionId || '')}`
}
