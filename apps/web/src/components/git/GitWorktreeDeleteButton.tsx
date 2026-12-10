import { useState } from 'react'
import { type GitWorktree } from '../../api/git'
import { useI18n, localizeErrorDisplay } from '../../i18n'
import { useGitStore } from '../../stores/gitStore'
import Button from '../Button'
import Icon from '../Icon'
import ConfirmDialog from '../ConfirmDialog'
import { useGitApi, useGitActionAllowed, useProjectScopedGit } from './GitApiContext'

export default function GitWorktreeDeleteButton({ tree, onDeleted }: { tree: GitWorktree; onDeleted: () => void | Promise<void> }) {
  const gitApi = useGitApi()
  const can = useGitActionAllowed()
  const projectScoped = useProjectScopedGit()
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [showForceOption, setShowForceOption] = useState(false)
  const name = tree.branch || t('git.detached')
  async function remove(force = false) {
    if (!can('deleteWorktree') || busy) return
    setBusy(true); setError('')
    try {
      if (!tree.available || tree.prunable) {
        await gitApi.deleteWorktree(tree.id, undefined, tree.head, force)
      } else {
        const state = await gitApi.status(tree.id)
        await gitApi.deleteWorktree(tree.id, state.snapshot, undefined, force)
      }
      setOpen(false)
      setShowForceOption(false)
      await onDeleted()
      useGitStore.getState().referencesChanged()
      if (!projectScoped) await useGitStore.getState().scan()
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason)
      setError(message)
      // Uncommitted files or unfinished Git operations (merge/rebase) can be force-deleted;
      // running tasks still block deletion on the server and stay excluded here.
      if (/uncommitted changes|unfinished Git operations|incomplete Git operations/.test(message)) {
        setShowForceOption(true)
      }
    }
    finally { setBusy(false) }
  }
  if (!can('deleteWorktree')) return null
  return <><Button variant="icon" className="git-tree-delete" aria-label={t('git.deleteWorktreeTitle', { name })} title={t('git.deleteWorktreeTitle', { name })} onClick={() => { setError(''); setShowForceOption(false); setOpen(true) }}><Icon name="trash" size={13} /></Button>
    <ConfirmDialog 
      open={open} 
      title={t('git.deleteWorktreeTitle', { name })} 
      message={showForceOption ? t('git.forceDeleteWorktreeHint', { name, path: tree.path }) : t('git.deleteWorktreeHint', { name, path: tree.path })} 
      confirmText={showForceOption ? t('git.forceDelete') : t('common.delete')} 
      danger 
      loading={busy} 
      onConfirm={() => void remove(showForceOption)} 
      onCancel={() => { if (!busy) { setOpen(false); setShowForceOption(false) }}}
    >
      {error && <p role="alert" className="git-danger">{localizeErrorDisplay(error)}</p>}
    </ConfirmDialog></>
}
