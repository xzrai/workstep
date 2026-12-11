import { lazy, Suspense, useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import type { Project } from '../api/client'
import { useCompactLayout } from '../hooks/useCompactLayout'
import { useI18n } from '../i18n'
import MarkdownTaskLink, { type MarkdownTaskLinkProps } from './MarkdownTaskLink'
import TaskDetailWindow from './TaskDetailWindow'
import Spinner from './Spinner'
import Button from './Button'
import './DesktopTaskLink.css'

const TaskDetail = lazy(() => import('../pages/TaskDetail'))

/** Opens task links in place; compact navigation can opt into the same dialog. */
export default function DesktopTaskLink({ compactModal = false, ...props }: Omit<MarkdownTaskLinkProps, 'onOpen'> & { compactModal?: boolean }) {
  const compact = useCompactLayout()
  const { t } = useI18n()
  const [selection, setSelection] = useState<{ project: Project; taskId: string; opener: HTMLElement | null } | null>(null)
  useEffect(() => {
    if (!selection) return
    return () => { queueMicrotask(() => {
      if (selection.opener?.isConnected) selection.opener.focus({ preventScroll: true })
    }) }
  }, [selection])
  const close = () => setSelection(null)
  return <>
    <MarkdownTaskLink {...props} onOpen={compact && !compactModal ? undefined : (project, taskId, opener) => setSelection({ project, taskId, opener })}/>
    {selection && createPortal(<div className="desktop-task-layer">
      <div className="modal-overlay desktop-task-backdrop" onClick={close}/>
      <Suspense fallback={<TaskDetailWindow modal title={t('common.loading')} onClose={close}>
        {() => <div className="task-detail-not-found"><Spinner/>{t('common.loading')}
          <Button variant="ghost" onClick={close}>{t('common.close')}</Button></div>}
      </TaskDetailWindow>}>
        <TaskDetail modal project={selection.project} taskId={selection.taskId} onClose={close}/>
      </Suspense>
    </div>, document.body)}
  </>
}
