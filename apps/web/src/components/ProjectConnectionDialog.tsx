import ProjectStorageField from './ProjectStorageField'
import ResizablePanel from './ResizablePanel'
import { useEffect, useRef, useState } from 'react'
import { useUserSettingsStore } from '../stores/userSettingsStore'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { useProjectStore } from '../stores/projectStore'
import type { Project } from '../api/client'
import { projectApi } from '../api/project'
import { randomUuid } from '../utils/uuid'
import Button from './Button'
import Icon from './Icon'
import Input from './Input'
import './ProjectConnectionDialog.css'
import DirectoryBrowser from './DirectoryBrowser'
import Field from './Field'
import { isGatewayRemoteBrowser } from '../utils/gatewayRemote'
import { useManagedModeStore } from '../stores/managedModeStore'

interface ProjectConnectionDialogProps {
  open: boolean
  onClose: () => void
  onConnected: (project: Project) => void
}

export default function ProjectConnectionDialog({
  open,
  onClose,
  onConnected,
}: ProjectConnectionDialogProps) {
  const { t } = useI18n()
  const canManageRemoteProjects = useManagedModeStore(state => state.canManageRemoteProjects)
  const managed = useManagedModeStore(state => state.managed)
  const managedLoading = useManagedModeStore(state => state.loading)
  const loadManagedMode = useManagedModeStore(state => state.load)
  const [permissionChecked, setPermissionChecked] = useState(false)
  const remoteBrowser = isGatewayRemoteBrowser()
  const permissionPending = remoteBrowser && (managedLoading || (managed === null && !permissionChecked))
  const remoteDenied = remoteBrowser && !canManageRemoteProjects
  const initProject = useProjectStore((state) => state.initProject)
  const addRemoteProject = useProjectStore((state) => state.addRemoteProject)
  const [mode, setMode] = useState<'local' | 'remote'>('local')
  const [remoteShareString, setRemoteShareString] = useState('')
  const [addingRemote, setAddingRemote] = useState(false)
  const [path, setPath] = useState('')
  const [currentPath, setCurrentPath] = useState('')
  const [storageExpanded, setStorageExpanded] = useState(false)
  const [gitUrl, setGitUrl] = useState('')
  const submitting = useRef(false)
  const cloneId = useRef<string | undefined>(undefined)
  const cancellingRef = useRef(false)
  const [cancelling, setCancelling] = useState(false)
  const [followProject, setFollowProject] = useState(true)
  const [initializing, setInitializing] = useState(false)
  const [error, setError] = useState('')
  const defaultDirectory = useUserSettingsStore((state) => state.defaultProjectDirectory)
  const settingsLoaded = useUserSettingsStore((state) => state.loaded)
  const loadSettings = useUserSettingsStore((state) => state.load)
  const targetPath = currentPath ? path || currentPath : ''

  useEffect(() => {
    if (open && remoteBrowser) void loadManagedMode().then(() => setPermissionChecked(true))
  }, [open, remoteBrowser, loadManagedMode])

  useEffect(() => {
    if (open && !remoteDenied) void loadSettings()
  }, [open, loadSettings, remoteDenied])

  if (!open) return null

  if (permissionPending || remoteDenied) return <div className="modal-overlay" onClick={onClose}>
    <ResizablePanel className="modal" onClick={(event) => event.stopPropagation()}>
      <div className="modal-header"><span className="modal-title">{t('layout.initTitle')}</span></div>
      <div className="modal-body">{permissionPending
        ? <Button loading disabled>{t('common.loading')}</Button>
        : <p>{t('gatewayRemote.localOnly')}</p>}</div>
      <div className="modal-footer"><Button variant="primary" onClick={onClose}>{t('common.close')}</Button></div>
    </ResizablePanel>
  </div>

  const close = () => {
    if (submitting.current) return
    setMode('local')
    setRemoteShareString('')
    setAddingRemote(false)
    setPath('')
    setCurrentPath('')
    setStorageExpanded(false)
    setGitUrl('')
    setFollowProject(true)
    setError('')
    onClose()
  }

  const handleInit = async () => {
    if (!targetPath.trim() || submitting.current) return
    submitting.current = true
    setError('')
    setInitializing(true)
    try {
      cloneId.current = gitUrl.trim() ? randomUuid() : undefined
      const project = await initProject(targetPath.trim(), undefined, followProject, gitUrl.trim() || undefined, cloneId.current)
      onConnected(project)
      submitting.current = false
      close()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      submitting.current = false
      cloneId.current = undefined
      cancellingRef.current = false
      setCancelling(false)
      setInitializing(false)
    }
  }

  const handleCancel = async () => {
    const id = cloneId.current
    if (!submitting.current) { close(); return }
    if (!id || cancellingRef.current) return
    cancellingRef.current = true
    setCancelling(true)
    setError('')
    try {
      // The original request owns completion, including cancellation/publication races.
      await projectApi.cancelClone(id)
    } catch (reason) {
      if (cloneId.current !== id) return
      cancellingRef.current = false
      setCancelling(false)
      setError(reason instanceof Error ? reason.message : String(reason))
    }
  }

  const handleAddRemote = async () => {
    if (!remoteShareString.trim() || submitting.current) return
    submitting.current = true
    setAddingRemote(true)
    setError('')
    try {
      const project = await addRemoteProject(remoteShareString)
      onConnected(project)
      submitting.current = false
      close()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('layout.remoteAddFailed'))
    } finally {
      submitting.current = false
      setAddingRemote(false)
    }
  }

  return (
    <div className="modal-overlay project-connection-overlay" onClick={close}>
      <ResizablePanel
        className="modal project-connection-dialog"
        role="dialog" aria-modal="true" aria-labelledby="project-connection-title"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-header">
          <span className="modal-title" id="project-connection-title">{t('projectConnection.title')}</span>
          <Button variant="icon" aria-label={t('common.close')} disabled={initializing || addingRemote} onClick={close}><Icon name="x" /></Button>
        </div>
        <div className="project-connection-tabs" role="tablist" aria-label={t('projectConnection.title')}
          onKeyDown={event => {
            if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
            const tabs = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]:not(:disabled)')]
            if (!tabs.length) return
            event.preventDefault()
            const current = tabs.findIndex(tab => tab === event.target)
            const index = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
              : (current + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length
            tabs[index].focus()
            tabs[index].click()
          }}>
            <Button
              role="tab" id="project-local-tab" aria-controls="project-local-panel" aria-selected={mode === 'local'}
              tabIndex={mode === 'local' ? 0 : -1}
              disabled={initializing || addingRemote}
              onClick={() => { setMode('local'); setError('') }}
            >
              {t('layout.localProject')}
            </Button>
            {!remoteBrowser && <Button
              role="tab" id="project-remote-tab" aria-controls="project-remote-panel" aria-selected={mode === 'remote'}
              tabIndex={mode === 'remote' ? 0 : -1}
              disabled={initializing || addingRemote}
              onClick={() => { setMode('remote'); setError('') }}
            >
              {t('layout.remoteProject')}
            </Button>}
        </div>
        <div className="modal-body project-connection-body">
          <div id="project-local-panel" role="tabpanel" aria-labelledby="project-local-tab" hidden={mode !== 'local'}>
              {settingsLoaded && <DirectoryBrowser label={t('projectConnection.directory')}
                onSelect={(selected) => { if (!submitting.current) { setPath(selected); setError('') } }}
                onBrowse={setCurrentPath} disabled={initializing} selectedPath={path} initialPath={defaultDirectory || undefined} />}
              <div className="project-git-field">
                <Field label={t('projectConnection.gitAddress')} htmlFor="project-git-url">
                  <Input id="project-git-url" value={gitUrl} disabled={initializing}
                    autoComplete="off" spellCheck={false}
                    onChange={(event) => { setGitUrl(event.target.value); setError('') }}
                    placeholder="https://example.com/team/repo.git" />
                </Field>
              </div>
              <div className="project-connection-storage">
                <Button className="project-connection-storage-toggle" aria-expanded={storageExpanded}
                  aria-controls="project-storage-options" disabled={initializing} onClick={() => setStorageExpanded(value => !value)}>
                  <span>{t('projectConnection.storage')}</span>
                  <span className="project-connection-storage-summary">{t(followProject ? 'projectConnection.following' : 'projectConnection.home')}</span>
                  <Icon name={storageExpanded ? 'chevron-down' : 'chevron-right'} />
                </Button>
                {storageExpanded && <div id="project-storage-options">
                  <ProjectStorageField value={followProject} onChange={setFollowProject} disabled={initializing} />
                  <p className="project-storage-existing-hint">{t('projectStorage.existingHint')}</p>
                </div>}
              </div>
          </div>
          {!remoteBrowser && mode === 'remote' && <div id="project-remote-panel" role="tabpanel" aria-labelledby="project-remote-tab">
            <Field label={t('layout.remoteShareString')} htmlFor="remote-share-string">
              <textarea
                id="remote-share-string"
                value={remoteShareString}
                onChange={(event) => { setRemoteShareString(event.target.value); setError('') }}
                placeholder="workstep://remote-project/v1/..."
                rows={6}
                disabled={addingRemote}
                className="project-connection-share-input"
              />
              <div className="project-connection-share-hint">
                {t('projectConnection.remoteHint')}
              </div>
            </Field>
          </div>}
          {error && <div className="project-connection-error" role="alert">{localizeErrorDisplay(error)}</div>}
        </div>
        <div className="modal-footer project-connection-footer">
          {mode === 'local' && <div className="project-connection-target" aria-live="polite">
            <span>{t(gitUrl.trim() ? 'projectConnection.cloneTarget' : 'projectConnection.directory')}</span>
            <span className="project-connection-target-path" title={targetPath}>{targetPath || t('common.loading')}</span>
          </div>}
          <div className="project-connection-actions">
          <Button variant="ghost" loading={cancelling} disabled={addingRemote || (initializing && !gitUrl.trim())} onClick={() => void handleCancel()}>{t(cancelling ? 'layout.cancellingProject' : 'common.cancel')}</Button>
          {mode === 'local' ? (
            <Button variant="primary" loading={initializing} disabled={!targetPath.trim() || initializing} onClick={handleInit}>{t(initializing && gitUrl.trim() ? 'layout.cloningProject' : gitUrl.trim() ? 'projectConnection.clone' : 'projectConnection.add')}</Button>
          ) : (
            <Button
              variant="primary"
              loading={addingRemote}
              disabled={!remoteShareString.trim()}
              onClick={() => void handleAddRemote()}
            >
              {t('layout.connectRemote')}
            </Button>
          )}
          </div>
        </div>
      </ResizablePanel>
    </div>
  )
}
