import type { Project } from '../api/client'
import { useConversationDirectoryPath } from '../contexts/ConversationFileContext'
import ProjectDirectoryBrowserDialog from './ProjectDirectoryBrowserDialog'

export default function ConversationDirectoryDialog({ project, onClose }: {
  project: Project
  onClose: () => void
}) {
  const path = useConversationDirectoryPath(project)
  return <ProjectDirectoryBrowserDialog projectId={project.id} title={project.name}
    rootPath={path} displayPath={path ?? project.path} onClose={onClose} />
}
