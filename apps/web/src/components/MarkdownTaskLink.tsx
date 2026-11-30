import { useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { useInRouterContext, useNavigate } from 'react-router-dom'
import { useProjectStore } from '../stores/projectStore'
import { useTaskStore } from '../stores/taskStore'
import { useGatewayProjectPermissions } from '../hooks/useGatewayProjectPermissions'
import { useI18n, localizeErrorDisplay } from '../i18n'
import type { Project } from '../api/client'
import type { TaskDetailLink } from '../utils/taskDetailLink'
import Button from './Button'
import { MarkdownStreamingContext } from './MermaidBlock'
import './MarkdownTaskLink.css'

export interface MarkdownTaskLinkProps {
  onOpen?: (project: Project, taskId: string, opener: HTMLElement | null) => void
  target: TaskDetailLink; children: ReactNode; disabled?: boolean
  className?: string; containerClassName?: string; title?: string; status?: string; variant?: 'ghost'; loadingDelay?: number
}

function TaskButton({ target, children, disabled, className, containerClassName, title, status, variant, loadingDelay = 0, onOpen }: MarkdownTaskLinkProps) {
  const navigate = useNavigate()
  const { t } = useI18n()
  const { can } = useGatewayProjectPermissions(target.projectId)
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(timer.current), [])
  const [error, setError] = useState('')
  const pending = useRef(false)
  const open = async () => {
    if (pending.current || disabled || !can('task.read')) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    pending.current = true; setBusy(true); setError('')
    if (loadingDelay) timer.current = setTimeout(() => setLoading(true), loadingDelay)
    else setLoading(true)
    try {
      // Resolve against the scoped API, rather than trusting a model-made route.
      const task = await useTaskStore.getState().refreshTask(target.taskId, target.projectId)
      const store = useProjectStore.getState()
      let project = store.projects.find(item => item.id === target.projectId)
        || (store.activeProject?.id === target.projectId ? store.activeProject : undefined)
      if (!project || (task.workflow_id && !project.workflows?.some(item => item.id === task.workflow_id))) {
        await store.fetchProjects()
        project = useProjectStore.getState().projects.find(item => item.id === target.projectId)
      }
      if (!project || task.id !== target.taskId) throw new Error(t('chatInput.taskLinkUnavailable'))
      if (onOpen) { onOpen(project, task.id, opener); return }
      const params = new URLSearchParams({ project: project.name, task: task.id })
      if (task.workflow_id) params.set('workflow', task.workflow_id)
      navigate(`/tasks?${params}`)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('chatInput.taskLinkUnavailable'))
    } finally { clearTimeout(timer.current); pending.current = false; setBusy(false); setLoading(false) }
  }
  return <span className={containerClassName || 'markdown-task-link-container'}>
    <Button className={className || 'markdown-task-link chat-message-action'} title={title} data-status={status} variant={variant} size="sm" loading={loading}
      aria-haspopup={onOpen ? 'dialog' : undefined} aria-busy={busy} disabled={busy || disabled || !can('task.read')} onClick={() => void open()}>{children}</Button>
    {error && <span className="markdown-task-link-error" role="alert">{localizeErrorDisplay(error)}</span>}
  </span>
}

export default function MarkdownTaskLink(props: MarkdownTaskLinkProps) {
  const inRouter = useInRouterContext()
  const streaming = useContext(MarkdownStreamingContext)
  return inRouter ? <TaskButton {...props} disabled={props.disabled || streaming} /> : <span>{props.children}</span>
}
