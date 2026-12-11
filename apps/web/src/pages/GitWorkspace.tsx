import { useEffect, useMemo, useState } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { gitApi, createProjectGitApi } from '../api/git'
import { useGitStore } from '../stores/gitStore'
import { useUserSettingsStore } from '../stores/userSettingsStore'
import { useProjectStore } from '../stores/projectStore'
import { useI18n, localizeErrorDisplay } from '../i18n'
import GitRepositoryTree from '../components/git/GitRepositoryTree'
import GitWorktreePanel from '../components/git/GitWorktreePanel'
import { clampGitTreeWidth, useGitTreeResize } from '../components/git/useGitTreeResize'
import GitScanSettings from './GitScanSettings'
import GitRepositorySettings from '../components/git/GitRepositorySettings'
import GitMergeRulesSettings from '../components/git/GitMergeRulesSettings'
import Icon from '../components/Icon'
import Button from '../components/Button'
import OpenLocationButton from '../components/OpenLocationButton'
import '../components/git/git.css'
import { useGatewayProjectPermissions } from '../hooks/useGatewayProjectPermissions'
import { useGatewaySessionStore } from '../stores/gatewaySessionStore'
import { GitApiContext } from '../components/git/GitApiContext'
import { useProjectGitDiscovery } from '../components/git/useProjectGitDiscovery'
import { fsApi } from '../api/client'

export function scopeGitDiscovery(data: NonNullable<ReturnType<typeof useGitStore.getState>['data']>, projectId: string) {
  if (!projectId) return data
  const projects = data.projects.filter(project => project.id === projectId)
  const roots = projects.map(project => project.path.replace(/\/$/, '') + '/')
  return {
    ...data,
    projects,
    repositories: data.repositories.filter(repo => repo.projects.some(project => project.id === projectId)),
    errors: data.errors.filter(error => roots.some(root => error.path === root.slice(0, -1) || error.path.startsWith(root))),
  }
}

export { clampGitTreeWidth }

export function gitReturnTarget(returnTo: unknown, projectName?: string) {
  if (typeof returnTo === 'string' && returnTo.startsWith('/') && !returnTo.startsWith('//')) return returnTo
  return projectName ? `/tasks?project=${encodeURIComponent(projectName)}` : '/tasks'
}

export default function GitWorkspace({ embeddedProjectId, initialWorktreeId }: { embeddedProjectId?: string; initialWorktreeId?: string } = {}) {
  const { t } = useI18n()
  const navigate = useNavigate()
  const location = useLocation()
  const [params, setParams] = useSearchParams()
  const sessionProjectId = useGatewaySessionStore(state => state.session?.host_project_id)
  const projectId = embeddedProjectId ?? (params.get('project_id') || sessionProjectId || '')
  const [windowSelection, setWindowSelection] = useState<{ worktree: string; ref?: string } | null>(null)
  const { bound, can } = useGatewayProjectPermissions(projectId)
  const projects = useProjectStore(s => s.projects)
  const project = projects.find(p => p.id === projectId)
  const projectScoped = bound || project?.type === 'remote'
  const api = useMemo(() => projectScoped ? createProjectGitApi(projectId) : gitApi, [projectScoped, projectId])
  const localDiscovery = useGitStore()
  const projectDiscovery = useProjectGitDiscovery(api, projectScoped && can('git.read'))
  const { data, scanning, job, error, scan } = projectScoped ? projectDiscovery : localDiscovery
  const depth = useUserSettingsStore(s => s.gitScanDepth)
  const loaded = useUserSettingsStore(s => s.loaded)
  const load = useUserSettingsStore(s => s.load)
  const projectKey = projects.map(p => `${p.id}:${p.path}`).join('|')
  const [settings, setSettings] = useState(false)
  const [treeOpen, setTreeOpen] = useState(false)
  const { treeWidth, startResize, resizeWithKeyboard, resetResize } = useGitTreeResize()
  const [initializing, setInitializing] = useState(false)
  const [initializeError, setInitializeError] = useState('')
  useEffect(() => { if (!projectScoped) void load() }, [load, projectScoped])
  useEffect(() => { if (!projectScoped && loaded) void scan(`${depth}:${projectKey}`) }, [scan, depth, loaded, projectKey, projectScoped])
  const scopedData = data ? scopeGitDiscovery(data, projectId) : null
  const preferred = scopedData?.repositories[0]
  const selected = (embeddedProjectId !== undefined ? (windowSelection?.worktree || initialWorktreeId) : params.get('worktree')) || preferred?.worktrees.find(w => w.available)?.id || scopedData?.repositories.flatMap(r => r.worktrees).find(w => w.available)?.id
  const valid = scopedData?.repositories.some(r => r.worktrees.some(w => w.id === selected && w.available))
  const selectedRepository = scopedData?.repositories.find(repo => repo.worktrees.some(tree => tree.id === selected && tree.available))
  const selectedTree = selectedRepository?.worktrees.find(tree => tree.id === selected)
  const ownerId = selectedRepository?.projects.find(item => item.id === projectId)?.id || selectedRepository?.projects[0]?.id
  const discoveredProject = scopedData?.projects.find(item => item.id === ownerId)
  const ownerProject = projects.find(item => item.id === ownerId)
    ?? (discoveredProject ? { ...discoveredProject, steps: [], workflows: [] } : null)
  const browserProjectId = ownerProject && selectedTree && (selectedTree.path === ownerProject.path || selectedTree.path.startsWith(ownerProject.path.replace(/\/$/, '') + '/'))
    ? ownerProject.id : ''
  const branch = embeddedProjectId !== undefined ? windowSelection?.ref : params.get('ref') || undefined
  function select(id: string, ref?: string) { if (embeddedProjectId !== undefined) setWindowSelection({ worktree: id, ref }); else setParams({ project_id: projectId, worktree: id, ...(ref ? { ref } : {}) }, { replace: true, state: location.state }); setTreeOpen(false); setSettings(false) }
  const canInitialize = can('git.workspace') && !!project && !!scopedData && !scopedData.repositories.length && !scanning && !error
  const returnTo = (location.state as { returnTo?: unknown } | null)?.returnTo
  async function initializeRepository() {
    if (!canInitialize || initializing) return
    setInitializing(true); setInitializeError('')
    try {
      await api.initialize(projectId)
      await scan(`initialize:${projectId}:${Date.now()}`)
    } catch (reason) { setInitializeError(reason instanceof Error ? reason.message : String(reason)) }
    finally { setInitializing(false) }
  }
  if (!can('git.read')) return <p role="status">{t('common.featureUnavailable')}</p>
  return <GitApiContext.Provider value={{ api, shared: false, projectScoped, readOnly: false, workspaceEditable: can('git.workspace'), permissionCheck: can,
    browseWorkspace: (path, includeHidden) => fsApi.browse(path, projectId || undefined, includeHidden) }}><div className={`git-page ${treeOpen ? 'tree-open' : ''}`}>
    <header className="git-page-header">{embeddedProjectId === undefined && <><Button className="git-back-button" size="sm" aria-label={t('git.back')} title={t('git.back')} onClick={() => navigate(gitReturnTarget(returnTo, project?.name), { replace: true })}><Icon name="chevron-right" style={{ transform: 'rotate(180deg)' }} size={15} /><span>{t('git.back')}</span></Button><h1>{t('git.title')}</h1></>}<Button className="git-mobile-tree" size="sm" onClick={() => setTreeOpen(!treeOpen)}>{t('git.repositories')}</Button><span className="git-grow" />{scanning && <small>{job?.completed_projects || 0} / {job?.total_projects || 0}</small>}{can('file.read') && selectedTree && ownerProject && <span className="git-open-location"><OpenLocationButton activeProject={ownerProject} directoryPath={selectedTree.path} browserProjectId={browserProjectId} readOnlyBrowser={!browserProjectId || !can('file.edit')} t={t} /></span>}<Button size="sm" loading={scanning} onClick={() => void scan()}>{scanning ? t('git.scanning') : t('git.scan')}</Button>{can('git.config') && <Button className="git-settings-toggle" size="sm" aria-label={t('git.settings')} title={t('git.settings')} onClick={() => setSettings(!settings)} aria-expanded={settings}><Icon name="settings" size={14} /><span>{t('git.settings')}</span></Button>}</header>
    {error && <div className="git-error" role="alert">{localizeErrorDisplay(error)}<Button size="sm" onClick={() => void scan()}>{t('git.retry')}</Button></div>}
    {!!scopedData?.errors.length && <details className="git-scan-errors"><summary>{t('git.scanError')} ({scopedData.errors.length})</summary>{scopedData.errors.map((e, i) => <p key={i}>{e.path}: {e.message}</p>)}</details>}
    <div className="git-page-body">{scopedData && <><GitRepositoryTree data={scopedData} selected={selected} branch={branch} width={treeWidth} onSelect={select} onChanged={scan} /><div className="git-tree-resizer" role="separator" aria-orientation="vertical" aria-label={t('git.resizeTree')} aria-valuemin={230} aria-valuemax={clampGitTreeWidth(Number.MAX_SAFE_INTEGER)} aria-valuenow={treeWidth} tabIndex={0} onPointerDown={startResize} onDoubleClick={resetResize} onKeyDown={resizeWithKeyboard} /></>}{can('git.config') && settings ? <main className="git-settings">{!projectScoped && <GitScanSettings />}{selected && valid && <GitRepositorySettings key={selected} id={selected} />}{selected && valid && <GitMergeRulesSettings key={`rules:${selected}`} id={selected} />}</main> : selected && valid ? <GitWorktreePanel key={`${selected}:${branch || ''}`} id={selected} branch={branch} onLocate={select} onChanged={scan} /> : error ? <main className="git-empty"><Icon name="git-fork" size={30} /><h2>{t('git.scanError')}</h2></main> : <main className="git-empty"><Icon name={scanning || initializing ? 'loader-circle' : 'git-fork'} className={scanning || initializing ? 'git-spin' : ''} size={30} /><h2>{scanning ? t('git.scanning') : initializing ? t('git.initializing') : t('git.empty')}</h2><p>{canInitialize || initializing ? t('git.initializeHint') : t('git.emptyHint')}</p>{initializeError && <p className="git-danger" role="alert">{localizeErrorDisplay(initializeError)}</p>}<div className="git-empty-actions">{(canInitialize || initializing) && <Button variant="primary" loading={initializing} disabled={scanning} onClick={() => void initializeRepository()}>{initializing ? t('git.initializing') : t('git.initialize')}</Button>}{can('git.config') && <Button disabled={initializing} onClick={() => setSettings(true)}>{t('git.settings')}</Button>}</div></main>}</div>
  </div></GitApiContext.Provider>
}
