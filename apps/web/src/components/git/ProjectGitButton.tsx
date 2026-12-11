import { useState } from 'react'
import { useCompactLayout } from '../../hooks/useCompactLayout'
import GitWorkspaceWindow from './GitWorkspaceWindow'
import './git.css'
import { useLocation, useNavigate } from 'react-router-dom'
import type { Project } from '../../api/client'
import { useI18n } from '../../i18n'
import Button from '../Button'
import { useGatewayProjectPermissions } from '../../hooks/useGatewayProjectPermissions'
import Icon from '../Icon'

export default function ProjectGitButton({ project, worktreeId, created }: { project: Project | null; worktreeId?: string; created?: boolean }) {
  const [open, setOpen] = useState(false)
  const compact = useCompactLayout()
  const navigate = useNavigate()
  const location = useLocation()
  const { t } = useI18n()
  const { can } = useGatewayProjectPermissions(project?.id)
  if (!can('git.read')) return null
  if (!project) return null
  return <><Button variant="ghost" size="sm" title={t('git.title')} aria-label={t('git.entry')} className="project-git-button" onClick={() => compact ? navigate(`/git?project_id=${encodeURIComponent(project.id)}${worktreeId ? `&worktree=${encodeURIComponent(worktreeId)}` : ""}`, { state: { returnTo: location.pathname + location.search + location.hash } }) : setOpen(true)}><Icon name="git-fork" size={13} /><span>{t('git.entry')}</span>{created && <span className="chat-worktree-created"><Icon name="check" size={12} />{t('git.sessionWorktreeCreated')}</span>}</Button>{open && <GitWorkspaceWindow key={project.id} projectId={project.id} initialWorktreeId={worktreeId} onClose={() => setOpen(false)} />}</>
}
