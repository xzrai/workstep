import { useEffect, useState } from 'react'
import { chatSessionApi, type SessionWorktreeDelete, type SessionWorktreeStatus } from '../api/conversations'
import { localizeErrorDisplay, useI18n } from '../i18n'
import ConfirmDialog from './ConfirmDialog'
import { ConversationWorktreeDeleteDialog } from './git/ConversationWorktreeActions'

export default function ConversationDeleteDialog({ projectId, sessionId, title, hasWorktree, onCancel, onDelete }: {
  projectId: string
  sessionId: string
  title: string
  hasWorktree?: boolean
  onCancel: () => void
  onDelete: (options?: SessionWorktreeDelete) => Promise<unknown>
}) {
  const { t } = useI18n()
  const [status, setStatus] = useState<SessionWorktreeStatus | null>()
  const [loadingError, setLoadingError] = useState('')
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    if (hasWorktree === false) return
    let active = true
    void chatSessionApi.worktree(sessionId, projectId).then(result => {
      if (active) setStatus(result)
    }).catch(reason => {
      if (active) setLoadingError(reason instanceof Error ? reason.message : t('chatSession.deleteFailed'))
    })
    return () => { active = false }
  }, [hasWorktree, projectId, sessionId, t])

  const message = t('chatSession.deleteMessage', { title })
  const cancel = () => { if (!saving) onCancel() }
  async function remove(options?: SessionWorktreeDelete) {
    if (saving) return
    setSaving(true)
    try {
      await onDelete(options)
    } finally {
      setSaving(false)
    }
  }

  if (status?.worktree) return <ConversationWorktreeDeleteDialog status={status} title={t('chatSession.deleteTitle')}
    message={message} saving={saving} error="" allowForce onCancel={cancel} onDelete={options => void remove(options)} />

  const loading = hasWorktree !== false && status === undefined && !loadingError
  return <ConfirmDialog open title={t('chatSession.deleteTitle')} message={message}
    confirmText={t('chatSession.deleteConfirm')} danger loading={saving}
    confirmDisabled={loading || Boolean(loadingError)} onConfirm={() => void remove()} onCancel={cancel}>
    {loading && <p role="status">{t('common.loading')}</p>}
    {loadingError && <p role="alert">{localizeErrorDisplay(loadingError)}</p>}
  </ConfirmDialog>
}
