import type { TaskArtifact } from '../api/client'

/** Resolve execution-workspace links only against this task's listed artifacts. */
export function resolveTaskArtifactFileLink(path: string, artifacts: TaskArtifact[]): string {
  const normalized = path.replace(/\\/g, '/')
  if (!normalized.startsWith('../')) return path
  const relative = normalized.slice(3)
  if (relative.split('/').some(part => !part || part === '.' || part === '..')) return path
  return artifacts.find(artifact => !artifact.is_dir && !artifact.global
    && relative === `${artifact.step_key}/${artifact.round}/${artifact.relative_path.replace(/\\/g, '/')}`)?.path || path
}
