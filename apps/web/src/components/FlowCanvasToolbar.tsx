import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import Button from './Button'
import Icon, { type IconName } from './Icon'
import { useI18n } from '../i18n'
import './FlowCanvasToolbar.css'

export function MenuItem({ onClick, children, icon }: { onClick: () => void; children: React.ReactNode; icon?: IconName }) {
  return (
    <button
      className="flow-canvas-dropdown-item"
      role="menuitem"
      onClick={onClick}
    >
      {icon && <Icon name={icon} size={14} />}
      {children}
    </button>
  )
}

export function DropdownMenu({ label, title, className, children }: { label: React.ReactNode; title?: string; className?: string; children: (close: () => void) => React.ReactNode }) {
  const [open, setOpen] = useState(false)
  const [position, setPosition] = useState({ top: 0, left: 0 })
  const triggerRef = useRef<HTMLButtonElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const close = useCallback(() => setOpen(false), [])

  useLayoutEffect(() => {
    if (!open || !triggerRef.current || !menuRef.current) return
    const anchor = triggerRef.current.getBoundingClientRect()
    const menu = menuRef.current.getBoundingClientRect()
    const edge = 8
    const gap = 4
    const below = anchor.bottom + gap
    const above = anchor.top - menu.height - gap
    const maxTop = window.innerHeight - menu.height - edge
    setPosition({
      left: Math.max(edge, Math.min(anchor.right - menu.width, window.innerWidth - menu.width - edge)),
      top: Math.max(edge, Math.min(below > maxTop && above >= edge ? above : below, maxTop)),
    })
  }, [open])

  useEffect(() => {
    if (!open) return
    const handler = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null
      if (!menuRef.current?.contains(target) && !triggerRef.current?.contains(target)) close()
    }
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') { close(); triggerRef.current?.focus() } }
    document.addEventListener('keydown', escape)
    document.addEventListener('mousedown', handler)
    window.addEventListener('resize', close)
    return () => {
      document.removeEventListener('keydown', escape)
      document.removeEventListener('mousedown', handler)
      window.removeEventListener('resize', close)
    }
  }, [open, close])

  return (
    <>
      <Button ref={triggerRef} variant="ghost" className={className} aria-label={title} title={title} aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(value => !value)}>{label}</Button>
      {open && createPortal(
        <div ref={menuRef} className="flow-canvas-dropdown" role="menu" style={position}>
          {children(close)}
        </div>,
        document.body,
      )}
    </>
  )
}

export interface FlowCanvasToolbarActions {
  onTemplates?: () => void
  onExport: () => void
  onImport: () => void
  onLayout: () => void
  onAddStep: () => void
  onAddDispatch: () => void
  onBookmark: () => void
  onCopy: () => void
}

/** Editing commands stay shared between embedded canvases and the workflow workspace. */
export function FlowCanvasEditTools({ actions, workspace = false }: { actions: FlowCanvasToolbarActions; workspace?: boolean }) {
  const { t } = useI18n()
  const add = <DropdownMenu label={workspace ? <><Icon name="plus" size={14} />{t('flow.addStepLabel')}</> : `${t('flow.addStep')} ▾`}>
    {close => <>
      <MenuItem icon="plus" onClick={() => { close(); actions.onAddStep() }}>{t(workspace ? 'flow.addStepLabel' : 'flow.addStep')}</MenuItem>
      <MenuItem icon="workflow" onClick={() => { close(); actions.onAddDispatch() }}>{t('flow.addDispatchStep')}</MenuItem>
      <MenuItem icon="bookmark" onClick={() => { close(); actions.onBookmark() }}>{t('flow.bookmark')}</MenuItem>
      <MenuItem icon="copy" onClick={() => { close(); actions.onCopy() }}>{t('flow.copyNodeFromWorkflow')}</MenuItem>
    </>}
  </DropdownMenu>
  const json = <DropdownMenu label={workspace ? <><Icon name="terminal" size={14} />JSON<Icon name="chevron-down" size={12} /></> : 'JSON ▾'}>
    {close => <>
      <MenuItem onClick={() => { close(); actions.onExport() }}>{t('flow.exportJson')}</MenuItem>
      <MenuItem onClick={() => { close(); actions.onImport() }}>{t('flow.importJson')}</MenuItem>
    </>}
  </DropdownMenu>
  const layout = <Button variant="ghost" onClick={actions.onLayout}>
    {workspace && <Icon name="layout-grid" size={14} />}{t(workspace ? 'flow.layoutLabel' : 'flow.layout')}
  </Button>
  return workspace ? <div className="flow-canvas-edit-tools" role="toolbar" aria-label={t('flow.editorTitle')}>
    {add}<span className="flow-canvas-tool-divider" />{layout}{json}
  </div> : <>
    {actions.onTemplates && <Button variant="ghost" onClick={actions.onTemplates}>{t('flow.templates')}</Button>}
    {json}{layout}{add}
  </>
}

export function FlowCanvasWorkspaceToolbar({ title, left, mid, right, dirty, readOnly, actions, onSave, onDebugHistory, saveLabel }: {
  title: ReactNode
  left?: ReactNode
  mid?: ReactNode
  right?: ReactNode
  dirty: boolean
  readOnly: boolean
  actions: FlowCanvasToolbarActions
  onSave: () => void
  onDebugHistory?: () => void
  saveLabel?: string
}) {
  const { t } = useI18n()
  const more = (!readOnly && actions.onTemplates) || onDebugHistory
  return <header className="flow-canvas-toolbar flow-canvas-toolbar--workspace">
    {left && <div className="flow-canvas-workspace-back">{left}</div>}
    <div className="flow-canvas-workspace-context">
      <div className="flow-canvas-workspace-identity">{title}</div>
      {mid && <div className="flow-canvas-workspace-assistant">{mid}</div>}
    </div>
    <div className="flow-canvas-workspace-actions">
      {!readOnly && <span className="flow-canvas-save-state" data-dirty={dirty} role="status" aria-label={t(dirty ? 'flow.unsavedShort' : 'flow.savedShort')} title={t(dirty ? 'flow.unsavedShort' : 'flow.savedShort')}>
        {dirty ? <span className="flow-canvas-unsaved-dot" /> : <Icon name="check" size={12} />}
        <span className="flow-canvas-save-state-label">{t(dirty ? 'flow.unsavedShort' : 'flow.savedShort')}</span>
      </span>}
      {right}
      {more && <DropdownMenu label={<Icon name="ellipsis" size={16} />} title={t('flow.moreActions')} className="flow-canvas-more-button">
        {close => <>
          {onDebugHistory && <MenuItem onClick={() => { close(); onDebugHistory() }}>{t('canvas.debugHistory')}</MenuItem>}
          {!readOnly && actions.onTemplates && <MenuItem onClick={() => { close(); actions.onTemplates?.() }}>{t('flow.templates')}</MenuItem>}
        </>}
      </DropdownMenu>}
      {!readOnly && <Button variant="primary" className="flow-canvas-workspace-save" onClick={onSave}>
        <Icon name="save" size={14} />{saveLabel ?? t('common.save')}
      </Button>}
    </div>
  </header>
}
