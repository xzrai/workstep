import { useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { chatSessionApi, type ChatSessionKind, type Project } from '../../api/client'
import { useGatewayProjectPermissions } from '../../hooks/useGatewayProjectPermissions'
import { useCompactLayout } from '../../hooks/useCompactLayout'
import { localizeErrorDisplay, useI18n } from '../../i18n'
import { useChatListStore } from '../../stores/chatSessionStore'
import { ArchivedChatSessionsDialog } from '../ArchivedChatSessions'
import Button from '../Button'
import ConversationTitleActions from '../ConversationTitleActions'
import ChatSessionLinkButton from '../ChatSessionLinkButton'
import ChatSessionRenameDialog from '../ChatSessionRenameDialog'
import Icon from '../Icon'
import MobileHeaderActions from '../MobileHeaderActions'
import MobileOpenLocationButton from '../MobileOpenLocationButton'
import MobileSheet from '../MobileSheet'
import ProjectDirectoryBrowserDialog from '../ProjectDirectoryBrowserDialog'
import ConversationWorktreeActions from '../git/ConversationWorktreeActions'
import ProjectSettingsPanel from '../ProjectSettingsPanel'
import NewConversationTypeDialog from './NewConversationTypeDialog'

export type WindowActionProps = {
  createSession: (onCreated: (id: string) => void) => Promise<void>
  creating: boolean
  canCreate: boolean
}

export default function RoundtableTitleActions({ project, sessionId, title, active = true, onSessionChange, windowActions, closeAction }: {
  project: Project
  sessionId: string
  title: string
  active?: boolean
  onSessionChange: (sessionId: string) => void
  windowActions?: (actions: WindowActionProps) => ReactNode
  closeAction?: ReactNode
}) {
  const { t } = useI18n()
  const compact = useCompactLayout()
  const { can, canOpenSettings } = useGatewayProjectPermissions(project.id)
  const [afterCreate, setAfterCreate] = useState<((id: string) => void) | null>(null)
  const [archive, setArchive] = useState(false)
  const [settings, setSettings] = useState(false)
  const [rename, setRename] = useState(false)
  const [mobileMenu, setMobileMenu] = useState(false)
  const [mobileDirectory, setMobileDirectory] = useState(false)
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef(false)
  const canCreate = can('session.create')
  const chooseType = (onCreated: (id: string) => void) => {
    setError('')
    setAfterCreate(() => onCreated)
  }

  const create = async (kind: ChatSessionKind) => {
    if (!afterCreate || !canCreate || pending.current) return
    pending.current = true
    setCreating(true)
    setAfterCreate(null)
    try {
      const session = await chatSessionApi.create({ project_id: project.id, ...(kind === 'roundtable' ? { kind } : {}) })
      useChatListStore.getState().addSession({ ...session, kind: session.kind ?? kind })
      afterCreate(session.id)
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t('chatSession.createFailed'))
    } finally {
      pending.current = false
      setCreating(false)
    }
  }

  return <>
    {!compact && <ConversationTitleActions project={project} sessionId={sessionId} creating={creating}
      onNew={() => chooseType(onSessionChange)} onArchive={() => setArchive(true)} onSettings={() => setSettings(true)}
      windowAction={windowActions?.({ createSession: async onCreated => chooseType(onCreated), creating, canCreate })}
      closeAction={closeAction} />}
    {compact && active && <MobileHeaderActions beforeNew={<ChatSessionLinkButton projectName={project.name} sessionId={sessionId} mobile />}>
      <button className="mobile-session-kebab" aria-label={t('chatSession.sessionMenu')}
        aria-expanded={mobileMenu} onClick={() => setMobileMenu(true)}>
        <Icon name="ellipsis" size={24} />
      </button>
    </MobileHeaderActions>}
    <MobileSheet open={mobileMenu} title={t('chatSession.sessionMenu')} onClose={() => setMobileMenu(false)}>
      {canCreate && <Button variant="ghost" loading={creating} className="chat-session-mobile-action"
        onClick={() => { setMobileMenu(false); chooseType(onSessionChange) }}>
        <Icon name="plus" size={16} /> {t('chatSession.newSession')}
      </Button>}
      {can('session.manage') && <Button variant="ghost" className="chat-session-mobile-action"
        onClick={() => { setMobileMenu(false); setRename(true) }}>
        <Icon name="pencil" size={16} /> {t('common.rename')}
      </Button>}
      {can('session.manage') && <Button variant="ghost" className="chat-session-mobile-action"
        onClick={() => { setMobileMenu(false); setArchive(true) }}>
        <Icon name="archive" size={16} /> {t('chatSession.viewArchive')}
      </Button>}
      {can('file.read') && <MobileOpenLocationButton onClick={() => { setMobileMenu(false); setMobileDirectory(true) }} />}
      <ConversationWorktreeActions key={sessionId} project={project} sessionId={sessionId} />
      {canOpenSettings && <Button variant="ghost" className="chat-session-mobile-action"
        onClick={() => { setMobileMenu(false); setSettings(true) }}>
        <Icon name="settings" size={16} /> {t('taskList.settings')}
      </Button>}
    </MobileSheet>
    {afterCreate && <NewConversationTypeDialog onSelect={kind => void create(kind)} onClose={() => setAfterCreate(null)} />}
    {archive && <ArchivedChatSessionsDialog projectId={project.id} projectName={project.name} onClose={() => setArchive(false)} />}
    {settings && createPortal(<ProjectSettingsPanel project={project} onClose={() => setSettings(false)} />, document.body)}
    {rename && <ChatSessionRenameDialog projectId={project.id} sessionId={sessionId} title={title}
      onRenamed={() => setRename(false)} onClose={() => setRename(false)} />}
    {mobileDirectory && <ProjectDirectoryBrowserDialog projectId={project.id} title={project.name}
      displayPath={t('browser.projectRoot')} onClose={() => setMobileDirectory(false)} />}
    {error && <span className="roundtable-title-error" role="alert">{localizeErrorDisplay(error)}</span>}
  </>
}
