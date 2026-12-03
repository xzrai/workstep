import { useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { GitStatus } from '../../api/git'
import { useI18n } from '../../i18n'
import Button from '../Button'
import ConfirmDialog from '../ConfirmDialog'
import { useGitApi } from './GitApiContext'
import { usePanelGitWrites } from './gitPanelWrites'

export default function GitForceSyncButton({ status, onRefresh, onNotice }: {
  status: GitStatus
  onRefresh: () => Promise<void>
  onNotice: (message: string) => void
}) {
  const { t } = useI18n()
  const api = useGitApi()
  const writes = usePanelGitWrites()
  const [review, setReview] = useState<GitStatus | null>(null)
  const [syncing, setSyncing] = useState(false)
  const running = useRef(false)
  const reason = !status.branch || !status.upstream ? t('git.remoteNoUpstream')
    : status.active ? t('git.remoteRunning')
    : status.operation || status.files.some(f => f.conflict) ? t('git.blocked') : ''

  async function sync() {
    if (!review?.branch || !review.upstream || writes.busy || running.current || reason) return
    const { id, branch, upstream, snapshot } = review
    running.current = true
    setReview(null)
    setSyncing(true)
    onNotice('')
    try {
      await writes.run(async () => {
        try { await api.forceSync(id, branch, upstream, snapshot) }
        finally { await onRefresh() }
      })
    } catch (error) { onNotice(error instanceof Error ? error.message : String(error)) }
    finally { running.current = false; setSyncing(false) }
  }

  return <>
    <Button size="sm" disabled={!!reason || writes.busy} title={reason || undefined} loading={syncing} onClick={() => setReview(status)}>{t('git.forceSync')}</Button>
    {review && createPortal(<ConfirmDialog open danger title={t('git.forceSync')} confirmText={t('git.forceSync')}
      message={t('git.forceSyncConfirm', { branch: review.branch!, upstream: review.upstream! })}
      confirmDisabled={!!reason || writes.busy} onCancel={() => setReview(null)} onConfirm={() => void sync()} />, document.body)}
  </>
}
