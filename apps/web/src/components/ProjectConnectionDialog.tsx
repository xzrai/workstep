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
    setGitUrl('')
    setFollowProject(true)
    setError('')
    onClose()
  }

  const handleInit = async () => {
    if (!path.trim() || submitting.current) return
    submitting.current = true
    setError('')
    setInitializing(true)
    try {
      cloneId.current = gitUrl.trim() ? randomUuid() : undefined
      const project = await initProject(path.trim(), undefined, followProject, gitUrl.trim() || undefined, cloneId.current)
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
    <div className="modal-overlay" onClick={close}>
      <ResizablePanel
        className="modal"
        style={{ width: mode === 'local' ? 600 : 440 }}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-header">
          <span className="modal-title">{t('layout.initTitle')}</span>
          <Button variant="icon" disabled={initializing || addingRemote} onClick={close}>✕</Button>
        </div>
        <div className="modal-body">
          <div style={{ display: 'flex', gap: 6, marginBottom: 16 }}>
            <Button
              disabled={initializing || addingRemote}
              variant={mode === 'local' ? 'primary' : 'ghost'}
              onClick={() => { setMode('local'); setError('') }}
            >
              {t('layout.localProject')}
            </Button>
            {!remoteBrowser && <Button
              disabled={initializing || addingRemote}
              variant={mode === 'remote' ? 'primary' : 'ghost'}
              onClick={() => { setMode('remote'); setPath(''); setError('') }}
            >
              {t('layout.remoteProject')}
            </Button>}
          </div>
          {mode === 'local' ? (
            <>
              <div style={{ marginBottom: 8, color: 'var(--fg-2)', fontSize: 'calc(13px * var(--font-scale))' }}>
                {t('browser.selectHint')}
              </div>
              <div inert={initializing}>
                {settingsLoaded && <DirectoryBrowser onSelect={(selected) => { if (!submitting.current) setPath(selected) }} selectedPath={path} initialPath={defaultDirectory || undefined} />}
              </div>
              <div className="project-git-field">
                <Field label={t('layout.gitRepositoryUrl')} htmlFor="project-git-url">
                  <Input id="project-git-url" value={gitUrl} disabled={initializing}
                    autoComplete="off" spellCheck={false}
                    onChange={(event) => { setGitUrl(event.target.value); setError('') }}
                    placeholder="https://example.com/team/repo.git" />
                </Field>
              </div>
              <ProjectStorageField value={followProject} onChange={setFollowProject} disabled={initializing} />
              <p className="project-storage-existing-hint">{t('projectStorage.existingHint')}</p>
              {error && (
                <div role="alert" style={{ marginTop: 8, color: 'var(--danger)', fontSize: 'calc(12px * var(--font-scale))' }}>
                  {localizeErrorDisplay(error)}
                </div>
              )}
            </>
          ) : (
            <Field label={t('layout.remoteShareString')} htmlFor="remote-share-string" error={error}>
              <textarea
                id="remote-share-string"
                value={remoteShareString}
                onChange={(event) => { setRemoteShareString(event.target.value); setError('') }}
                placeholder="workstep://remote-project/v1/..."
                rows={6}
                autoFocus
                style={{ width: '100%', resize: 'vertical', border: '1px solid var(--border)', borderRadius: 8, padding: 10, background: 'var(--bg)', color: 'var(--fg)', fontFamily: 'var(--font-mono)', fontSize: 'calc(12px * var(--font-scale))' }}
              />
              <div style={{ marginTop: 7, color: 'var(--muted)', fontSize: 'calc(11px * var(--font-scale))' }}>
                {t('layout.remoteShareHint')}
              </div>
            </Field>
          )}
        </div>
        <div className="modal-footer">
          <Button variant="ghost" loading={cancelling} disabled={addingRemote || (initializing && !gitUrl.trim())} onClick={() => void handleCancel()}>{t(cancelling ? 'layout.cancellingProject' : 'common.cancel')}</Button>
          {mode === 'local' ? (
            <Button variant="primary" loading={initializing} disabled={!path.trim() || initializing} onClick={handleInit}>{t(initializing && gitUrl.trim() ? 'layout.cloningProject' : 'layout.init')}</Button>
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
      </ResizablePanel>
    </div>
  )
}
