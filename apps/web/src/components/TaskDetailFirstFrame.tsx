import { useEffect, useState, type ReactNode } from 'react'
import { useI18n } from '../i18n'
import Button from './Button'
import Icon from './Icon'
import Spinner from './Spinner'
import TaskDetailWindow from './TaskDetailWindow'

export default function TaskDetailFirstFrame({ enabled, waitingForRoute = false, title, onClose, children }: {
  enabled: boolean
  waitingForRoute?: boolean
  title?: string
  onClose: () => void
  children: ReactNode
}) {
  const { t } = useI18n()
  const [ready, setReady] = useState(!enabled)
  useEffect(() => {
    if (!enabled || ready) return
    let frame = requestAnimationFrame(() => {
      // Leave one paint opportunity for the title before mounting the detail.
      frame = requestAnimationFrame(() => setReady(true))
    })
    return () => cancelAnimationFrame(frame)
  }, [enabled, ready])

  if (!enabled || (ready && !waitingForRoute)) return children
  const panelTitle = title || t('common.loading')
  return <TaskDetailWindow title={panelTitle} onClose={onClose}>
    {() => <>
      <div className="task-detail-header">
        <div className="task-detail-header-main">
          <div className="task-detail-header-primary"><span className="task-detail-title">{panelTitle}</span></div>
        </div>
        <Button variant="icon" className="task-detail-header-close"
          aria-label={t('common.close')} title={t('common.close')} onClick={onClose}>
          <Icon name="x" size={16} />
        </Button>
      </div>
      <div className="task-detail-not-found" role="status"><Spinner /> {t('common.loading')}</div>
    </>}
  </TaskDetailWindow>
}
