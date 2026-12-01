import { useState, useEffect, useRef } from 'react'
import Button from './Button'
import Input from './Input'
import Icon from './Icon'
import Spinner from './Spinner'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { fsApi, type DirectoryBrowseResult } from '../api/client'
import './DirectoryBrowser.css'

interface Props {
  onSelect: (path: string) => void
  selectedPath?: string
  initialPath?: string
  onBrowse?: (path: string) => void
  disabled?: boolean
  label?: string
}

export default function DirectoryBrowser({ onSelect, selectedPath, initialPath, onBrowse, disabled, label }: Props) {
  const { t } = useI18n()
  const [current, setCurrent] = useState<DirectoryBrowseResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [browseError, setBrowseError] = useState('')
  const retryPath = useRef<string | undefined>(undefined)
  const [creating, setCreating] = useState(false)
  const [creatingBusy, setCreatingBusy] = useState(false)
  const [newName, setNewName] = useState('')
  const [createError, setCreateError] = useState<string | null>(null)
  const request = useRef(0)
  const callbacks = useRef({ onBrowse, onSelect })
  useEffect(() => { callbacks.current = { onBrowse, onSelect } }, [onBrowse, onSelect])

  const browse = async (path?: string, fallbackToHome = false, clearSelection = true) => {
    retryPath.current = path
    const id = ++request.current
    setLoading(true)
    setBrowseError('')
    callbacks.current.onBrowse?.('')
    if (clearSelection) callbacks.current.onSelect('')
    try {
      let data: DirectoryBrowseResult
      try { data = await fsApi.browse(path) }
      catch (reason) {
        if (!fallbackToHome || !path) throw reason
        if (id === request.current) setBrowseError(reason instanceof Error ? reason.message : String(reason))
        data = await fsApi.browse()
      }
      if (id !== request.current) return
      setCurrent(data)
      callbacks.current.onBrowse?.(data.path)
    } catch (reason) {
      if (id === request.current) {
        setCurrent(null)
        setBrowseError(reason instanceof Error ? reason.message : String(reason))
      }
    } finally { if (id === request.current) setLoading(false) }
  }

  useEffect(() => {
    void browse(initialPath, true, false)
    return () => { request.current++ }
  }, [initialPath])

  const resetCreate = () => { setCreating(false); setNewName(''); setCreateError(null) }
  const handleCreate = async () => {
    if (!current || disabled || creatingBusy) return
    const name = newName.trim()
    if (!name) return
    if (/[\s/\\]/.test(name) || name === '.' || name === '..' || name.startsWith('.')) {
      setCreateError(t('browser.folderNameInvalid'))
      return
    }
    setCreatingBusy(true)
    callbacks.current.onBrowse?.('')
    setCreateError(null)
    try {
      const directory = await fsApi.mkdir(current.path, name)
      onSelect(directory.path)
      resetCreate()
      await browse(current.path, false, false)
    } catch (reason) {
      callbacks.current.onBrowse?.(current.path)
      setCreateError(reason instanceof Error ? reason.message : t('browser.createFolderFailed'))
    } finally { setCreatingBusy(false) }
  }
  const locked = disabled || loading || creatingBusy

  return <section className="directory-browser" aria-label={label || t('browser.directoryList')}>
    <div className="directory-browser-heading">
      <span className="directory-browser-title">{label || t('browser.directoryList')}</span>
      <Button className="directory-browser-new" disabled={!current || locked} onClick={() => setCreating(true)}>
        <Icon name="plus" />{t('browser.newFolder')}
      </Button>
    </div>
    <div className="directory-browser-panel">
      <div className="directory-browser-toolbar">
        <Button variant="icon" aria-label={t('projectConnection.parentDirectory')} disabled={!current?.parent || locked}
          onClick={() => { resetCreate(); void browse(current!.parent!) }}><Icon name="arrow-up" /></Button>
        <span className="directory-browser-current" title={current?.path}>{current?.path || t('common.loading')}</span>
      </div>
      {creating && <div className="directory-browser-create">
        <div className="directory-browser-create-actions">
          <Input autoFocus aria-label={t('browser.folderName')} value={newName} disabled={creatingBusy || disabled}
            onChange={event => { setNewName(event.target.value); setCreateError(null) }}
            onKeyDown={event => {
              if (event.key === 'Enter') void handleCreate()
              if (event.key === 'Escape' && !creatingBusy) resetCreate()
            }} placeholder={t('browser.folderName')} />
          <Button loading={creatingBusy} variant="primary" disabled={!newName.trim() || disabled} onClick={() => void handleCreate()}>{t('browser.createFolder')}</Button>
          <Button disabled={creatingBusy} onClick={resetCreate}>{t('common.cancel')}</Button>
        </div>
        {createError && <div className="directory-browser-error" role="alert">{localizeErrorDisplay(createError)}</div>}
      </div>}
      {browseError && <div className="directory-browser-error" role="alert">
        <span>{localizeErrorDisplay(browseError)}</span>
        <Button disabled={locked} onClick={() => void browse(retryPath.current)}>{t('common.retry')}</Button>
      </div>}
      <div className="directory-browser-list" role="listbox" aria-label={t('browser.directoryList')} aria-busy={loading}>
        {loading && <div className="directory-browser-status"><Spinner size={12} />{t('common.loading')}</div>}
        {!loading && current?.entries.length === 0 && <div className="directory-browser-status">{t('browser.emptyDir')}</div>}
        {!loading && current?.entries.map(entry => {
          const directory = entry.type === 'directory'
          const selected = selectedPath === entry.path
          const select = () => { if (directory && !locked) onSelect(selected ? '' : entry.path) }
          return <div className="directory-browser-row" data-selected={selected || undefined} key={entry.path}>
            <div className="directory-browser-option" role={directory ? 'option' : undefined}
              aria-selected={directory ? selected : undefined} aria-disabled={directory ? Boolean(locked) : undefined}
              tabIndex={directory && !locked ? 0 : undefined} onClick={select}
              onDoubleClick={() => { if (directory && !locked) { resetCreate(); void browse(entry.path) } }}
              onKeyDown={event => {
                if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); select() }
              }}>
              <Icon name={directory ? 'folder' : 'file'} className={directory ? 'directory-browser-folder' : undefined} />
              <span className="directory-browser-name" title={entry.path}>{entry.name}</span>
              {selected && <Icon name="check" />}
            </div>
            {directory && <Button className="directory-browser-enter" variant="icon" disabled={locked}
              aria-label={t('projectConnection.enterDirectory', { name: entry.name })}
              onClick={() => { resetCreate(); void browse(entry.path) }}><Icon name="chevron-right" /></Button>}
          </div>
        })}
      </div>
    </div>
  </section>
}
