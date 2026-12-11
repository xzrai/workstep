import { useEffect, useId, useRef, useState } from 'react'
import type { Project } from '../../api/client'
import { chatSessionApi, type SessionWorktreeDelete, type SessionWorktreeStatus } from '../../api/conversations'
import { useGatewayProjectPermissions } from '../../hooks/useGatewayProjectPermissions'
import { localizeErrorDisplay, useI18n } from '../../i18n'
import { useGitStore } from '../../stores/gitStore'
import { useChatListStore } from '../../stores/chatSessionStore'
import Button from '../Button'
import ConfirmDialog from '../ConfirmDialog'
import Icon from '../Icon'
import Input from '../Input'
import ProjectGitButton from './ProjectGitButton'
import './ConversationWorktreeActions.css'

export function ConversationWorktreeDeleteDialog({ status, title, message, saving, error, allowForce = false, onCancel, onDelete }: {
  status: SessionWorktreeStatus | null
  title: string
  message?: string
  saving: boolean
  error: string
  allowForce?: boolean
  onCancel: () => void
  onDelete: (options: SessionWorktreeDelete) => void
}) {
  const { t } = useI18n()
  const worktree = status?.worktree
  const branches = status?.branches.filter(branch => branch !== worktree?.branch) ?? []
  const initial = worktree && branches.includes(worktree.base_branch) ? worktree.base_branch : ''
  const [target, setTarget] = useState<string | null>(null)
  const selected = target ?? initial
  const valid = Boolean(worktree && !worktree.dirty)
  function remove(mode: SessionWorktreeDelete['mode']) {
    if (worktree) onDelete({ mode, snapshot: worktree.snapshot, target_branch: mode === 'merge' ? selected : undefined })
  }
  if (worktree?.dirty && allowForce) return <ConfirmDialog open title={title} message={message} width={460} danger
    confirmText={t('git.sessionWorktreeForceDelete')} loading={saving} onConfirm={() => remove('force')} onCancel={onCancel}>
    <div className="chat-worktree-fields">
      <code>{worktree.branch}</code>
      <p>{t('git.sessionWorktreeForceWarning', { count: 1 })}</p>
      {error && <div role="alert">{localizeErrorDisplay(error)}</div>}
    </div>
  </ConfirmDialog>
  return <ConfirmDialog open={Boolean(worktree)} title={title} message={message} width={460} danger
    confirmText={t('git.sessionWorktreeMergeDelete')} secondaryText={t('git.sessionWorktreeKeepBranch')}
    loading={saving} confirmDisabled={!valid || !selected}
    secondaryDisabled={!valid || saving} onConfirm={() => remove('merge')} onSecondary={() => remove('keep')}
    onCancel={onCancel}>
    <div className="chat-worktree-fields">
      <code title={worktree?.relative_path}>{worktree?.branch}</code>
      <label>{t('git.sessionWorktreeMergeTarget')}
        <select value={selected} disabled={saving} onChange={event => setTarget(event.target.value)}>
          <option value="" disabled>—</option>
          {branches.map(branch => <option key={branch}>{branch}</option>)}
        </select>
      </label>
      <div>{t('git.sessionWorktreeKeepHint')}</div>
      {worktree?.dirty && <div role="alert">{t('git.sessionWorktreeDirty')}</div>}
      {error && <div role="alert">{localizeErrorDisplay(error)}</div>}
    </div>
  </ConfirmDialog>
}

export default function ConversationWorktreeActions({ project, sessionId }: { project: Project; sessionId: string }) {
  const { t } = useI18n()
  const { can } = useGatewayProjectPermissions(project.id)
  const permitted = can('git.workspace') && can('session.manage')
  const [status, setStatus] = useState<SessionWorktreeStatus | null>(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const menuId = useId()
  const [dialog, setDialog] = useState<'create' | 'remove' | null>(null)
  const branchInput = useRef<HTMLInputElement>(null)
  const [name, setName] = useState('')
  const [base, setBase] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    let live = true
    if (permitted) void chatSessionApi.worktree(sessionId, project.id).then(value => {
      if (live) setStatus(value)
    }).catch(() => { if (live) setStatus(null) })
    return () => { live = false }
  }, [permitted, project.id, sessionId])
  useEffect(() => {
    if (dialog === 'create') {
      branchInput.current?.focus()
      branchInput.current?.select()
    }
  }, [dialog])

  const current = status?.worktree
  const hasMenu = permitted && Boolean(status?.branches?.length)
  function close() {
    if (!saving) { setDialog(null); setError('') }
  }
  async function prepare() {
    setSaving(true)
    setError('')
    try {
      const fresh = await chatSessionApi.worktree(sessionId, project.id)
      setStatus(fresh)
      const suffix = sessionId.slice(-8)
      let suggestion = suffix
      for (let number = 2; fresh.branches.some(branch => branch === suggestion || branch.startsWith(suggestion + '/')); number++) {
        suggestion = `${suffix}-${number}`
      }
      setName(suggestion)
      setBase(fresh.base_branch || '')
      setDialog(fresh.worktree ? 'remove' : 'create')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setSaving(false)
    }
  }
  async function commit(options?: SessionWorktreeDelete) {
    setSaving(true)
    setError('')
    try {
      if (options) await chatSessionApi.removeWorktree(sessionId, project.id, options)
      const next = options
        ? { ...status!, worktree: null }
        : await chatSessionApi.createWorktree(sessionId, project.id, base, name)
      setStatus(next)
      const chatList = useChatListStore.getState()
      chatList.setSessionWorktreePath(project.id, sessionId, next.worktree?.relative_path ?? null)
      chatList.refreshSessions(project.id)
      setDialog(null)
      void useGitStore.getState().scan()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setSaving(false)
    }
  }
  return <div className="chat-worktree-actions">
    <div className="chat-worktree-row">
      <ProjectGitButton project={project} worktreeId={current?.id} created={Boolean(current)} />
      {hasMenu && <Button size="sm" className="chat-worktree-toggle"
        aria-label={t('git.sessionWorktreeMenu')} aria-expanded={menuOpen} aria-controls={menuId}
        onClick={() => setMenuOpen(open => !open)}>
        <Icon name="chevron-down" size={14} />
      </Button>}
    </div>
    {hasMenu && (
      <div id={menuId} className="chat-worktree-dropdown" hidden={!menuOpen}>
        {current && <code title={current.branch}>{current.branch}</code>}
        <Button size="sm" loading={saving} onClick={() => {
          setMenuOpen(false)
          void prepare()
        }}>
          <Icon name={current ? 'trash' : 'git-fork'} size={14} />
          {t(current ? 'git.sessionWorktreeRemove' : 'git.sessionWorktreeCreate')}
        </Button>
      </div>
    )}
    {error && !dialog && <span role="alert">{localizeErrorDisplay(error)}</span>}
    <ConfirmDialog open={dialog === 'create'} title={t('git.sessionWorktreeCreate')} loading={saving}
      confirmDisabled={!base || !name || /\s/.test(name)} onConfirm={() => void commit()} onCancel={close}>
      <div className="chat-worktree-fields">
        <label>{t('git.sessionWorktreeBranch')}<Input ref={branchInput} value={name} onChange={event => setName(event.target.value)} /></label>
        <label>{t('git.sessionWorktreeBase')}
          <select value={base} onChange={event => setBase(event.target.value)}>
            <option value="" disabled>—</option>
            {status?.branches?.map(branch => <option key={branch}>{branch}</option>)}
          </select>
        </label>
        {error && <div role="alert">{localizeErrorDisplay(error)}</div>}
      </div>
    </ConfirmDialog>
    {dialog === 'remove' && <ConversationWorktreeDeleteDialog status={status} title={t('git.sessionWorktreeRemove')}
      saving={saving} error={error} onCancel={close} onDelete={options => void commit(options)} />}
  </div>
}
