import { createContext, useContext, useMemo, type ReactNode } from 'react'

const ConversationFileContext = createContext<{ projectId: string; worktreePath: string } | undefined>(undefined)

export function ConversationFileProvider({ projectId, worktreePath, children }: {
  projectId: string
  worktreePath?: string | null
  children: ReactNode
}) {
  const context = useMemo(() => worktreePath ? { projectId, worktreePath } : undefined, [projectId, worktreePath])
  return <ConversationFileContext.Provider value={context}>{children}</ConversationFileContext.Provider>
}

export function useConversationWorktreePath(projectId?: string) {
  const context = useContext(ConversationFileContext)
  return context?.projectId === projectId ? context?.worktreePath : undefined
}

export function useConversationDirectoryPath(project: { id: string; path: string }) {
  const worktreePath = useConversationWorktreePath(project.id)
  if (!worktreePath || !project.path) return worktreePath
  const separator = /^(?:[a-z]:\\|\\\\)/i.test(project.path) ? '\\' : '/'
  return project.path.replace(/[\\/]+$/, '') + separator + worktreePath.replaceAll('/', separator)
}

export function resolveConversationFilePath(path: string, worktreePath?: string): string {
  if (!worktreePath || /^(?:[\\/]|~(?:[\\/]|$)|[a-z]:[\\/])/i.test(path)) return path
  const relative = path.replaceAll('\\', '/').replace(/^(?:\.\/)+/, '')
  const metadata = worktreePath.split('/')[0]
  if (relative.startsWith(metadata + '/') || relative.startsWith('data/uploads/')) return relative

  // Keep preview and raw URLs in agreement when a path contains dot segments.
  const parts = worktreePath.split('/')
  for (const part of relative.split('/')) {
    if (!part || part === '.') continue
    if (part === '..' && parts.length && parts.at(-1) !== '..') parts.pop()
    else parts.push(part)
  }
  return parts.join('/')
}
