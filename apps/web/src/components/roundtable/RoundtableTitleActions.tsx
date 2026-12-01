import { useRef, useState, type ReactNode } from 'react'
import { chatSessionApi, type ChatSessionKind, type Project } from '../../api/client'
import { useGatewayProjectPermissions } from '../../hooks/useGatewayProjectPermissions'
import { localizeErrorDisplay, useI18n } from '../../i18n'
import { useChatListStore } from '../../stores/chatSessionStore'
import { ArchivedChatSessionsDialog } from '../ArchivedChatSessions'
import ConversationTitleActions from '../ConversationTitleActions'
import ProjectSettingsPanel from '../ProjectSettingsPanel'
import NewConversationTypeDialog from './NewConversationTypeDialog'

export type WindowActionProps = {
  createSession: (onCreated: (id: string) => void) => Promise<void>
  creating: boolean
  canCreate: boolean
}

export default function RoundtableTitleActions({ project, sessionId, onSessionChange, windowActions, closeAction }: {
  project: Project
  sessionId: string
  onSessionChange: (sessionId: string) => void
  windowActions?: (actions: WindowActionProps) => ReactNode
  closeAction?: ReactNode
}) {
  const { t } = useI18n()
  const { can } = useGatewayProjectPermissions(project.id)
  const [afterCreate, setAfterCreate] = useState<((id: string) => void) | null>(null)
  const [archive, setArchive] = useState(false)
  const [settings, setSettings] = useState(false)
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
    <ConversationTitleActions project={project} sessionId={sessionId} creating={creating}
      onNew={() => chooseType(onSessionChange)} onArchive={() => setArchive(true)} onSettings={() => setSettings(true)}
      windowAction={windowActions?.({ createSession: async onCreated => chooseType(onCreated), creating, canCreate })}
      closeAction={closeAction} />
    {afterCreate && <NewConversationTypeDialog onSelect={kind => void create(kind)} onClose={() => setAfterCreate(null)} />}
    {archive && <ArchivedChatSessionsDialog projectId={project.id} projectName={project.name} onClose={() => setArchive(false)} />}
    {settings && <ProjectSettingsPanel project={project} onClose={() => setSettings(false)} />}
    {error && <span className="roundtable-title-error" role="alert">{localizeErrorDisplay(error)}</span>}
  </>
}
