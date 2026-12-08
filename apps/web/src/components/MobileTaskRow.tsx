import { useEffect, useRef, useState, type PointerEvent, type ReactNode } from 'react'
import { useI18n } from '../i18n'
import MobileSheet from './MobileSheet'
import Button from './Button'
import Icon from './Icon'
import TaskCopyButton from './TaskCopyButton'

export default function MobileTaskRow({ title, status, archived, canArchive, canDelete, onOpen, onArchive, onRestore, onDelete, projectId, taskId, canStart = false, starting = false, readOnly = false, onStart, selectionMode = false, selected = false, current = false, selectionDisabled = false, onSelect, children }: {
  selectionMode?: boolean
  selected?: boolean
  current?: boolean
  selectionDisabled?: boolean
  onSelect?: () => void
  projectId?: string
  taskId?: string
  canStart?: boolean
  starting?: boolean
  readOnly?: boolean
  onStart?: () => void
  title: string
  status: string
  archived: boolean
  canArchive: boolean
  canDelete: boolean
  onOpen: () => void
  onArchive: () => void
  onRestore: () => void
  onDelete: () => void
  children: ReactNode
}) {
  const { t } = useI18n()
  const [menuOpen, setMenuOpen] = useState(false)
  const pending = useRef<{ timer: ReturnType<typeof setTimeout>; x: number; y: number } | null>(null)
  const suppressClick = useRef(false)
  const allowArchive = canArchive && (archived || status !== 'running')
  const allowDelete = canDelete && status !== 'running'
  const allowStart = canStart && !archived && !['running', 'queued'].includes(status) && Boolean(onStart)
  const cancel = () => {
    if (pending.current) clearTimeout(pending.current.timer)
    pending.current = null
  }
  useEffect(() => {
    window.addEventListener('scroll', cancel, true)
    return () => { cancel(); window.removeEventListener('scroll', cancel, true) }
  }, [])
  const openMenu = () => {
    suppressClick.current = true
    setMenuOpen(true)
  }
  const start = (event: PointerEvent<HTMLButtonElement>) => {
    cancel()
    suppressClick.current = false
    if (selectionMode) return
    if (event.button !== 0 || event.pointerType === 'mouse') return
    pending.current = {
      x: event.clientX, y: event.clientY,
      timer: setTimeout(() => {
        pending.current = null
        openMenu()
      }, 500),
    }
  }
  const closeMenu = () => {
    suppressClick.current = false
    setMenuOpen(false)
  }
  const action = (callback: () => void) => {
    closeMenu()
    callback()
  }
  return <>
    <button type="button" className="mobile-task-row" aria-haspopup={selectionMode ? undefined : 'dialog'}
      aria-pressed={selectionMode ? selected : undefined}
      aria-current={!selectionMode && current ? true : undefined}
      aria-disabled={selectionMode && selectionDisabled || undefined}
      data-selecting={selectionMode || undefined}
      data-selected={selected || undefined} data-board-task-id={taskId}
      onKeyDown={event => {
        if (!selectionMode && (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10'))) {
          event.preventDefault()
          cancel()
          openMenu()
        }
      }}
      onPointerDown={start}
      onPointerMove={event => {
        if (pending.current && Math.hypot(event.clientX - pending.current.x, event.clientY - pending.current.y) > 10) cancel()
      }}
      onPointerUp={cancel} onPointerCancel={cancel} onPointerLeave={cancel}
      onContextMenu={event => {
        event.preventDefault()
        const heldTouch = Boolean(pending.current)
        cancel()
        const pointerType = (event.nativeEvent as MouseEvent & { pointerType?: string }).pointerType
        if (!selectionMode && (heldTouch || pointerType !== 'touch')) openMenu()
      }}
      onClick={() => {
        if (suppressClick.current) { suppressClick.current = false; return }
        if (selectionMode) { if (!selectionDisabled) onSelect?.(); return }
        onOpen()
      }}>
      {selectionMode && <span className="mobile-task-selection-mark" aria-hidden="true">
        {selected && <Icon name="check" size={12} />}
      </span>}
      {children}
    </button>
    <MobileSheet open={menuOpen} title={title} onClose={closeMenu}>
      <div className="mobile-task-menu mobile-task-row-menu">
        {allowStart && <Button data-task-action="start" disabled={starting} loading={starting} onClick={() => action(onStart!)}>
          <Icon name="play" size={16} />{t('taskList.startTask')}
        </Button>}
        <Button onClick={() => action(onOpen)}>
          <Icon name={readOnly ? 'eye' : 'pencil'} size={16} />{t(readOnly ? 'common.view' : 'common.edit')}
        </Button>
        {projectId && taskId && <TaskCopyButton taskId={taskId} projectId={projectId} title={title} presentation="menu" onCopied={closeMenu} />}
        {onSelect && !selectionDisabled && <Button data-task-action="select" onClick={() => action(onSelect)}>
          <Icon name="list-checks" size={16} />{t('taskList.selectTasks')}
        </Button>}
        {allowArchive && <Button onClick={() => action(archived ? onRestore : onArchive)}>
          <Icon name={archived ? 'rotate-ccw' : 'archive'} size={16} />{t(archived ? 'taskList.restoreToBoard' : 'taskList.archiveTask')}
        </Button>}
        {allowDelete && <Button className="mobile-task-delete" onClick={() => action(onDelete)}>
          <Icon name="trash" size={16} />{t('common.delete')}
        </Button>}
      </div>
    </MobileSheet>
  </>
}
