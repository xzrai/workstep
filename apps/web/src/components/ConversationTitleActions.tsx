import { useState, type ReactNode } from 'react'
import type { Project } from '../api/client'
import { useConversationDirectoryPath } from '../contexts/ConversationFileContext'
import { useGatewayProjectPermissions } from '../hooks/useGatewayProjectPermissions'
import { useI18n } from '../i18n'
import Button from './Button'
import ChatSessionLinkButton from './ChatSessionLinkButton'
import ConversationWorktreeActions from './git/ConversationWorktreeActions'
import Icon from './Icon'
import MobileSheet from './MobileSheet'
import OpenLocationButton from './OpenLocationButton'
import './ConversationTitleActions.css'

export default function ConversationTitleActions({ project, sessionId, creating, onNew, onArchive, onSettings, windowAction, closeAction }: {
  project: Project
  sessionId: string
  creating: boolean
  onNew: () => void
  onArchive: () => void
  onSettings: () => void
  windowAction?: ReactNode
  closeAction?: ReactNode
}) {
  const { t } = useI18n()
  const directoryPath = useConversationDirectoryPath(project)
  const { can, canOpenSettings } = useGatewayProjectPermissions(project.id)
  const [overflow, setOverflow] = useState(false)
  const secondary = <>
    {windowAction}
    {can('session.manage') && <Button size="sm" aria-label={t('chatSession.viewArchive')} onClick={() => { setOverflow(false); onArchive() }}>
      <Icon name="archive" /><span>{t('chatSession.viewArchive')}</span>
    </Button>}
    {can('file.read') && <div className="conversation-title-location"><OpenLocationButton activeProject={project} t={t}
      directoryPath={directoryPath} forceWebBrowser={!project.path} buttonIcon={<Icon name="house" />} /></div>}
    <ConversationWorktreeActions key={sessionId} project={project} sessionId={sessionId} />
    {canOpenSettings && <Button size="sm" aria-label={t('nav.settings')} onClick={() => { setOverflow(false); onSettings() }}>
      <Icon name="settings" /><span>{t('nav.settings')}</span>
    </Button>}
  </>
  return <div className="conversation-title-actions">
    <ChatSessionLinkButton projectName={project.name} sessionId={sessionId} />
    {can('session.create') && <Button size="sm" loading={creating} aria-label={t('chatSession.newSession')}
      title={t('chatSession.newSession')} onClick={onNew}>
      <span className="conversation-new-icon"><Icon name="plus" /></span><span className="conversation-new-label">{t('chatSession.newSession')}</span>
    </Button>}
    <div className="conversation-title-tools">{!overflow && secondary}</div>
    <div className="conversation-title-more">
      <Button variant="icon" aria-label={t('chatSession.sessionMenu')} aria-expanded={overflow}
        aria-haspopup="dialog" onClick={() => setOverflow(true)}><Icon name="ellipsis" size={20} /></Button>
    </div>
    {overflow && <MobileSheet open title={t('chatSession.sessionMenu')} onClose={() => setOverflow(false)}>
      <div className="conversation-title-sheet">{secondary}</div>
    </MobileSheet>}
    {closeAction}
  </div>
}
