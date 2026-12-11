import ArchivedChatPreview from './ArchivedChatPreview'
import RoundtableChat from './roundtable/RoundtableChat'
import { ConversationFileProvider } from '../contexts/ConversationFileContext'
import { supportsRoundtable } from '../api/roundtable'
import ChatSessionSourceBadge from './ChatSessionSourceBadge'
import { useEffect, useMemo, useState } from 'react'
import { chatSessionApi, type ChatSessionSummary } from '../api/client'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { useChatListStore, useChatSessionStore } from '../stores/chatSessionStore'
import { useRecentVisitsStore } from '../stores/recentVisitsStore'
import Button from './Button'
import ConfirmDialog from './ConfirmDialog'
import Icon from './Icon'
import { ConversationWorktreeDeleteDialog } from './git/ConversationWorktreeActions'
import type { SessionWorktreeDelete, SessionWorktreeStatus } from '../api/conversations'
import Input from './Input'
import ResizablePanel from './ResizablePanel'
import { formatConversationDateTime } from '../utils/datetime'
import './ArchivedChatSessions.css'

export default function ArchivedChatSessions({ projectId }: { projectId: string }) {
  const { t } = useI18n()
  const [sessions, setSessions] = useState<ChatSessionSummary[]>([])
  const [previewId, setPreviewId] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [deleteIds, setDeleteIds] = useState<string[]>([])
  const [worktreeStates, setWorktreeStates] = useState<Record<string, SessionWorktreeStatus>>({})
  const [bulkConfirmed, setBulkConfirmed] = useState(false)
  const singleWorktree = !bulkConfirmed && deleteIds.length === 1 ? worktreeStates[deleteIds[0]] : null
  const worktreeCount = Object.values(worktreeStates).filter(state => state.worktree).length

  async function beginDelete(ids: string[], bulk: boolean) {
    if (busy || !ids.length) return
    setBusy(true)
    setError('')
    try {
      const bound = sessions.filter(session => session.has_worktree && ids.includes(session.id))
      const records = await Promise.all(bound.map(async session =>
        [session.id, await chatSessionApi.worktree(session.id, projectId)] as const))
      setWorktreeStates(Object.fromEntries(records))
      setBulkConfirmed(bulk)
      setDeleteIds(ids)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('chatSession.deleteFailed'))
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    let live = true
    setLoading(true)
    setSelected(new Set())
    setPreviewId(null)
    setError('')
    void chatSessionApi.list(projectId, true, supportsRoundtable(projectId)).then(({ sessions: result }) => {
      if (live) setSessions(result)
    }).catch((reason) => {
      if (live) setError(reason instanceof Error ? reason.message : t('chatSession.archiveLoadFailed'))
    }).finally(() => { if (live) setLoading(false) })
    return () => { live = false }
  }, [projectId, t])

  const visible = useMemo(() => sessions.filter((session) =>
    session.title.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())
    || session.preview?.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()),
  ), [sessions, query])
  const visibleIds = visible.map((session) => session.id)
  const allVisibleSelected = visibleIds.length > 0 && visibleIds.every((id) => selected.has(id))

  const restore = async (ids: string[]) => {
    if (busy || !ids.length) return
    setBusy(true)
    setError('')
    try {
      for (const id of ids) {
        const session = await chatSessionApi.setArchived(id, projectId, false)
        setSessions((current) => current.filter((item) => item.id !== id))
        setSelected((current) => new Set([...current].filter((item) => item !== id)))
        useChatListStore.getState().addSession(session)
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('chatSession.restoreFailed'))
    } finally {
      setBusy(false)
    }
  }

  const remove = async (options?: SessionWorktreeDelete) => {
    if (busy || !deleteIds.length) return
    setBusy(true)
    setError('')
    try {
      const snapshots = Object.fromEntries(Object.entries(worktreeStates).flatMap(([id, state]) =>
        state.worktree ? [[id, state.worktree.snapshot]] : []))
      const result = options
        ? await chatSessionApi.remove(deleteIds[0], projectId, options).then(() => ({ deleted: deleteIds, skipped: [], failures: undefined }))
        : await chatSessionApi.bulkDelete(projectId, deleteIds, bulkConfirmed && worktreeCount ? snapshots : undefined)
      useRecentVisitsStore.getState().removeSessions(projectId, result.deleted)
      const deleted = new Set(result.deleted)
      setSessions((current) => current.filter((session) => !deleted.has(session.id)))
      setSelected((current) => new Set([...current].filter((id) => !deleted.has(id))))
      result.deleted.forEach((id) => useChatSessionStore.getState().resetSession(id))
      if (result.skipped.length) {
        const failures = result.failures ? Object.values(result.failures) : []
        setError([t(result.failures ? 'git.sessionWorktreeDeleteFailed' : 'chatSession.archiveSkipped', { count: result.skipped.length }), ...failures].join(' '))
      }
      setDeleteIds([])
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('chatSession.deleteFailed'))
    } finally {
      setBusy(false)
    }
  }

  return <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
    <Input
      value={query}
      onChange={(event) => setQuery(event.target.value)}
      placeholder={t('chatSession.searchArchive')}
      aria-label={t('chatSession.searchArchive')}
    />
    <div className="archived-session-toolbar">
      <label className="archived-session-select-all">
        <input type="checkbox" checked={allVisibleSelected} disabled={!visibleIds.length || busy}
          onChange={() => setSelected((current) => {
            const next = new Set(current)
            visibleIds.forEach((id) => { if (allVisibleSelected) next.delete(id); else next.add(id) })
            return next
          })} />
        {t('chatSession.selectAllArchive')}
      </label>
      <Button variant="ghost" disabled={!selected.size || busy} loading={busy}
        onClick={() => void restore([...selected])}>{t('chatSession.restoreSelected')}</Button>
      <Button variant="ghost" disabled={!selected.size || busy}
        onClick={() => void beginDelete([...selected], true)}>{t('chatSession.deleteSelected')}</Button>
    </div>
    {error && <div role="alert" style={{ color: 'var(--danger)' }}>{localizeErrorDisplay(error)}</div>}
    {loading ? <div>{t('common.loading')}</div> : visible.length === 0 ? (
      <div style={{ color: 'var(--muted)' }}>{t('chatSession.archiveEmpty')}</div>
    ) : visible.map((session) => <div key={session.id} className="archived-session-item">
      <div className="archived-session-row">
      <input type="checkbox" checked={selected.has(session.id)} disabled={busy}
        aria-label={t('chatSession.selectArchive', { title: session.title })}
        onChange={() => setSelected((current) => {
          const next = new Set(current)
          if (next.has(session.id)) next.delete(session.id); else next.add(session.id)
          return next
        })} />
      <button type="button" className="archived-session-open" aria-expanded={previewId === session.id}
        onClick={() => setPreviewId((current) => current === session.id ? null : session.id)}>
        <div className="archived-session-heading">
          <div className="archived-session-title" title={session.title}>{session.title}</div>{session.has_worktree && <small>{t('git.sessionWorktreeBound')}</small>}
        </div>
        {session.preview && <div className="archived-session-description">
          <span className="archived-session-summary">{session.preview}</span>
        </div>}
      </button>
        <span className="archived-session-time" title={t('chatSession.archivedAt')}>
        {session.archived_at ? <time dateTime={session.archived_at}>
          {formatConversationDateTime(session.archived_at, null) || '—'}
        </time> : <span>—</span>}
        </span>
      <div className="archived-session-actions">
        <span className="archived-session-source">
          <ChatSessionSourceBadge source={session.source} platform={session.channel_platform} botName={session.channel_name} conversationType={session.channel_conversation_type} peerName={session.channel_peer_name} />
        </span>
      <Button variant="ghost" size="sm" disabled={busy} onClick={() => void restore([session.id])}>{t('chatSession.restore')}</Button>
      <Button variant="ghost" size="sm" disabled={busy} onClick={() => void beginDelete([session.id], false)}><Icon name="trash" size={14} />{t('common.delete')}</Button>
      </div>
      </div>

      {previewId === session.id && <ConversationFileProvider projectId={projectId} worktreePath={session.worktree_path}>
        {session.kind === 'roundtable'
        ? <div className="archived-roundtable-preview"><RoundtableChat key={`${projectId}:${session.id}`} readOnly
          projectId={projectId} sessionId={session.id} title={session.title} /></div>
        : <ArchivedChatPreview key={`${projectId}:${session.id}`} projectId={projectId} sessionId={session.id} />}
      </ConversationFileProvider>}
    </div>)}
    <ConfirmDialog open={deleteIds.length > 0 && !singleWorktree?.worktree} title={t('chatSession.deleteTitle')}
      message={t('chatSession.archiveDeleteMessage', { count: deleteIds.length })}
      confirmText={t('chatSession.deleteConfirm')} danger loading={busy}
      onConfirm={() => void remove()} onCancel={() => { if (!busy) setDeleteIds([]) }}>
      {bulkConfirmed && worktreeCount > 0 && <p>{t('git.sessionWorktreeForceWarning', { count: worktreeCount })}</p>}
    </ConfirmDialog>
    {singleWorktree?.worktree && <ConversationWorktreeDeleteDialog status={singleWorktree} title={t('chatSession.deleteTitle')}
      message={t('chatSession.archiveDeleteMessage', { count: 1 })} allowForce
      saving={busy} error={error} onCancel={() => { if (!busy) setDeleteIds([]) }} onDelete={options => void remove(options)} />}
  </div>
}

export function ArchivedChatSessionsDialog({ projectId, projectName, onClose }: {
  projectId: string
  projectName: string
  onClose: () => void
}) {
  const { t } = useI18n()
  return <div className="modal-overlay" onClick={onClose}>
    <ResizablePanel className="modal" role="dialog" aria-modal="true"
      aria-label={`${t('chatSession.viewArchive')} · ${projectName}`}
      style={{ width: 760, height: '72vh', padding: 0, overflow: 'hidden', display: 'flex', flexDirection: 'column' }}
      onClick={(event) => event.stopPropagation()}>
      <div className="modal-header" style={{ flexShrink: 0, paddingLeft: 20 }}>
        <span className="modal-title">{t('chatSession.viewArchive')} · {projectName}</span>
        <Button variant="icon" aria-label={t('common.close')} onClick={onClose}>✕</Button>
      </div>
      <div className="archived-session-dialog-body">
        <ArchivedChatSessions projectId={projectId} />
      </div>
    </ResizablePanel>
  </div>
}
