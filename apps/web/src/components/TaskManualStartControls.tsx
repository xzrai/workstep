import { createContext, useContext, useState, type ReactNode } from 'react'
import { useI18n, localizeErrorDisplay } from '../i18n'
import Button from './Button'
import Icon from './Icon'
import './TaskManualStartControls.css'

interface Props {
  steps: ReadonlyArray<{ key: string; label: string }>
  stepProgress: ReadonlyArray<{ step_key?: string; status?: string }>
  onStart?: (stepKey: string) => Promise<void>
  placement?: 'toolbar' | 'composer'
}

const ManualStartContext = createContext<{
  pending: string[]
  error: string
  start: (key: string) => Promise<void>
} | null>(null)

/** Both task-detail entries share in-flight requests and failure recovery. */
export function TaskManualStartProvider({ onStart, taskId, children }: Pick<Props, 'onStart'> & { taskId?: string; children: ReactNode }) {
  const [state, setState] = useState(() => ({ taskId, requests: new Set<string>(), pending: [] as string[], error: '' }))
  if (state.taskId !== taskId) setState({ taskId, requests: new Set<string>(), pending: [], error: '' })
  const start = async (key: string) => {
    const requests = state.requests
    if (!onStart || requests.has(key)) return
    requests.add(key)
    setState(current => current.requests === requests ? { ...current, pending: [...requests], error: '' } : current)
    try { await onStart(key) }
    catch (reason) {
      setState(current => current.requests === requests ? { ...current, error: localizeErrorDisplay(String(reason)) } : current)
    } finally {
      requests.delete(key)
      setState(current => current.requests === requests ? { ...current, pending: [...requests] } : current)
    }
  }
  return <ManualStartContext.Provider value={{pending: state.pending, error: state.error, start}}>{children}</ManualStartContext.Provider>
}

/** Starts reached checkpoints without changing the selected step or its history. */
export default function TaskManualStartControls(props: Props) {
  const { steps, stepProgress, onStart, placement = 'toolbar' } = props
  const { t } = useI18n()
  const state = useContext(ManualStartContext)
  if (!state) return <TaskManualStartProvider onStart={onStart}><TaskManualStartControls {...props}/></TaskManualStartProvider>
  const waiting = steps.filter(step => stepProgress.some(progress => progress.step_key === step.key && progress.status === 'awaiting_start'))
  if (!onStart || !waiting.length) return null
  const { pending, error, start } = state
  return <div className={`task-manual-start-controls${placement === 'composer' ? ' task-manual-start-controls--composer' : ''}`}>
    {placement === 'composer' && <div className="task-manual-start-heading">{t('status.awaiting_start')} <b className="task-manual-start-count">{waiting.length}</b></div>}
    <div className="task-manual-start-list">{waiting.map(step => <div className="task-manual-start-item" key={step.key}>
      <span className="task-manual-start-name" title={step.label}>{step.label}</span>
      <Button size="sm" variant={placement === 'toolbar' && waiting.length === 1 ? 'primary' : 'ghost'} loading={pending.includes(step.key)}
        aria-label={`${t('taskList.start')} · ${step.label}`} onClick={() => void start(step.key)}>
        {!pending.includes(step.key) && <Icon name="play" size={14}/>} {t('taskList.start')}
      </Button>
    </div>)}</div>
    {error && <div className="task-manual-start-error" role="alert">{error}</div>}
  </div>
}
