import { useState } from 'react'
import { useI18n } from '../i18n'
import Button from './Button'
import ConfirmDialog from './ConfirmDialog'
import Icon from './Icon'

export function TaskStartConfirmation({ open, title, onConfirm, onCancel, pending }: {
  open: boolean
  title?: string
  onConfirm: () => void
  onCancel: () => void
  pending?: boolean
}) {
  const { t } = useI18n()
  return <ConfirmDialog
    open={open}
    title={t('taskList.startTask')}
    message={t('taskList.startTaskMessage', { title: title || t('taskList.thatTask') })}
    confirmText={t('taskList.start')}
    loading={pending}
    onConfirm={onConfirm}
    onCancel={onCancel}
  />
}

export function TaskDetailStart({ title, onStart }: { title: string; onStart: () => Promise<void> }) {
  const { t, errorText } = useI18n()
  const [open, setOpen] = useState(false)
  const [pending, setPending] = useState(false)
  const [accepted, setAccepted] = useState(false)
  const [error, setError] = useState('')

  const start = async () => {
    if (pending) return
    setPending(true)
    setError('')
    try {
      await onStart()
      setAccepted(true)
    } catch (reason) {
      setError(t('taskList.startFailed', {
        error: reason instanceof Error ? errorText(reason.message) : t('common.unknownError'),
      }))
    } finally {
      setOpen(false)
      setPending(false)
    }
  }

  if (accepted) return null
  return <div className="task-detail-start">
    <Button variant="primary" data-task-action="start" onClick={() => setOpen(true)}>
      <Icon name="play" />{t('taskList.startTask')}
    </Button>
    {error && <p className="mobile-task-notice" role="alert">{error}</p>}
    <TaskStartConfirmation open={open} title={title} pending={pending}
      onConfirm={() => void start()} onCancel={() => { if (!pending) setOpen(false) }} />
  </div>
}
