import { useEffect, useRef, useState, type PointerEvent } from 'react'
import { createPortal } from 'react-dom'
import { useI18n } from '../../i18n'
import { digitalBrowserApi, type BrowserPanelAction, type BrowserPanelKey, type BrowserPanelFrame, type BrowserPanelScope } from '../../api/digitalPersonBrowser'
import Button from '../Button'
import ConfirmDialog from '../ConfirmDialog'
import Icon from '../Icon'
import ResizablePanel from '../ResizablePanel'
import { useCompactLayout } from '../../hooks/useCompactLayout'
import { useOverlay } from '../../hooks/useOverlay'
import './DigitalBrowserPanel.css'

interface Props extends BrowserPanelScope {
  popup: boolean
  onTogglePopup: () => void
  onClose: () => void
}

export default function DigitalBrowserPanel({ project, session, popup, onTogglePopup, onClose }: Props) {
  const { t } = useI18n()
  const compact = useCompactLayout()
  const sidebar = useRef<HTMLElement>(null)
  const dialog = useRef<HTMLDivElement>(null)
  const modeButton = useRef<HTMLButtonElement>(null)
  const [viewer] = useState(() => Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join(''))
  const [frame, setFrame] = useState<BrowserPanelFrame>({})
  const [address, setAddress] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [connected, setConnected] = useState(false)
  const [settings, setSettings] = useState(false)
  const [confirmClear, setConfirmClear] = useState(false)
  const [note, setNote] = useState('')
  const inFlight = useRef(false)
  const requestGeneration = useRef(0)
  const touchStart = useRef<{ x: number; y: number; frame_version?: string } | null>(null)
  const surface = useRef<HTMLImageElement>(null)
  const keyboard = useRef<HTMLTextAreaElement>(null)
  const composing = useRef(false)
  const pendingInput = useRef(Promise.resolve())
  const queuedScrolls = useRef(0)
  const mounted = useRef(false)
  const control = useRef(false)
  control.current = Boolean(frame.controlling)
  const [keyboardPoint, setKeyboardPoint] = useState({ x: 0, y: 0 })
  useOverlay(compact && !popup, onClose, sidebar)
  useOverlay(popup, onClose, dialog, compact, true, modeButton)

  useEffect(() => {
    mounted.current = true
    let active = true
    let clock: ReturnType<typeof setTimeout>
    async function poll() {
      if (!document.hidden && !inFlight.current) {
        const generation = requestGeneration.current
        try {
          const next = await digitalBrowserApi.panel(viewer, { project, session }, { operation: 'frame' })
          if (active && generation === requestGeneration.current) {
            setFrame(next)
            setConnected(true)
          }
        } catch {
          if (active && generation === requestGeneration.current) setConnected(false)
        }
      }
      if (active) clock = setTimeout(() => void poll(), 400)
    }
    void poll()
    return () => {
      active = false
      mounted.current = false
      clearTimeout(clock)
      void digitalBrowserApi.panel(viewer, { project, session }, { operation: 'release' }, true).catch(() => {})
    }
  }, [viewer, project, session])

  async function act(action: BrowserPanelAction) {
    if (inFlight.current) return false
    requestGeneration.current++
    inFlight.current = true
    setBusy(true)
    setError('')
    setNote('')
    try {
      await digitalBrowserApi.panel(viewer, { project, session }, action)
      if (action.operation === 'clear') {
        setAddress('')
        setSettings(false)
        setConfirmClear(false)
        setNote(t('browserPanel.cleared'))
      }
      try {
        setFrame(await digitalBrowserApi.panel(viewer, { project, session }, { operation: 'frame' }))
        setConnected(true)
      } catch {
        // The action succeeded. Polling will refresh the preview after navigation settles.
      }
      return true
    } catch (err) {
      setError(err instanceof Error ? err.message : t('browserPanel.disconnected'))
      return false
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  function forward(action: BrowserPanelAction) {
    if (action.operation === 'scroll') {
      if (queuedScrolls.current >= 2) return
      queuedScrolls.current++
    }
    pendingInput.current = pendingInput.current.then(async () => {
      try {
        if (mounted.current && control.current) await act(action)
      } finally {
        if (action.operation === 'scroll') queuedScrolls.current--
      }
    })
  }

  function commitText(element: HTMLTextAreaElement) {
    const value = element.value
    element.value = ''
    for (let start = 0; start < value.length;) {
      let end = Math.min(start + 4096, value.length)
      if (end < value.length && /[\uD800-\uDBFF]/.test(value[end - 1])) end--
      forward({ operation: 'text', text: value.slice(start, end) })
      start = end
    }
  }

  function point(clientX: number, clientY: number) {
    const rect = surface.current?.getBoundingClientRect()
    if (!rect || !rect.width || !rect.height) return { x: .5, y: .5 }
    const range = (v: number) => Math.max(0, Math.min(1, v))
    return { x: range((clientX - rect.left) / rect.width), y: range((clientY - rect.top) / rect.height) }
  }

  function pointerUp(event: PointerEvent<HTMLImageElement>) {
    const start = touchStart.current
    touchStart.current = null
    if (!start || !frame.controlling || event.button !== 0) return
    const { clientX, clientY } = event
    const dx = start.x - clientX
    const dy = start.y - clientY
    if (event.pointerType === 'touch' && Math.hypot(dx, dy) > 8) {
      forward({ operation: 'scroll', frame_version: start.frame_version, ...point(start.x, start.y), dx: Math.max(-1200, Math.min(1200, dx * 2)), dy: Math.max(-1200, Math.min(1200, dy * 2)) })
    } else {
      forward({ operation: 'click', frame_version: start.frame_version, ...point(clientX, clientY) })
    }
  }

  const modeLabel = t(popup ? 'browserPanel.dock' : 'browserPanel.popup')
  const content = <>
    <form className="digital-browser-panel-bar" data-dialog-drag-handle={popup || undefined} onSubmit={event => {
      event.preventDefault()
      if (address.trim()) void act({ operation: 'navigate', url: address.trim() }).then(ok => {
        if (ok) setAddress('')
      })
    }}>
      <input type="url" aria-label={t('browserPanel.address')} placeholder={frame.url || 'https://'}
        value={address} onChange={event => setAddress(event.target.value)} disabled={!frame.controlling} required />
      {frame.controlling && <textarea ref={keyboard} className="digital-browser-panel-keyboard"
        style={{ left: keyboardPoint.x, top: keyboardPoint.y }}
        aria-label={t('browserPanel.text')} tabIndex={popup ? 0 : -1} autoComplete="off" autoCapitalize="off" spellCheck={false}
        onCompositionStart={() => { composing.current = true }}
        onCompositionEnd={event => { composing.current = false; commitText(event.currentTarget) }}
        onBlur={() => { composing.current = false }}
        onChange={event => { if (!composing.current) commitText(event.currentTarget) }}
        onKeyDown={event => {
          if (composing.current || event.nativeEvent.isComposing || event.keyCode === 229) return
          if (event.metaKey || event.ctrlKey || event.altKey) return
          const key = event.key === 'Tab' && event.shiftKey ? 'Shift+Tab' : event.key
          if (['Enter', 'Tab', 'Shift+Tab', 'Backspace', 'Delete', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(key)) {
            event.preventDefault()
            forward({ operation: 'key', key: key as BrowserPanelKey })
          }
        }}
      />}
      <Button type="submit" disabled={!frame.controlling || !address.trim() || busy}>{t('browserPanel.open')}</Button>
      <div className="digital-browser-panel-actions">
        <Button type="button" variant="ghost" className="digital-browser-panel-control"
          title={t(frame.controlling ? 'browserPanel.release' : 'browserPanel.take')}
          aria-label={t(frame.controlling ? 'browserPanel.release' : 'browserPanel.take')} loading={busy} disabled={!connected || frame.available === false}
          onClick={() => void act({ operation: frame.controlling ? 'release' : 'take' })}>
          {t(frame.controlling ? 'browserPanel.release' : 'browserPanel.take')}
        </Button>
        <Button type="button" variant="icon" ref={modeButton} aria-label={modeLabel} title={modeLabel} onClick={onTogglePopup}>
          <Icon name={popup ? 'minimize-2' : 'maximize-2'} />
        </Button>
        <Button type="button" variant="icon" aria-label={t('nav.settings')} aria-expanded={settings} onClick={() => setSettings(!settings)}><Icon name="settings" /></Button>
        <Button type="button" variant="icon" aria-label={t('common.close')} onClick={onClose}><Icon name="x" /></Button>
      </div>
    </form>
    {settings && <div className="digital-browser-panel-settings">
      <Button variant="ghost" disabled={!connected || frame.available === false || busy}
        onClick={() => setConfirmClear(true)}>{t('browserPanel.clear')}</Button>
    </div>}
    {error && <p className="digital-browser-panel-feedback" role="alert">{error}</p>}
    {note && <p className="digital-browser-panel-feedback" role="status">{note}</p>}
    <div className="digital-browser-panel-surface" data-controlling={Boolean(frame.controlling)}>
      {connected && frame.image ? <img ref={surface} alt={t('browserPanel.title')} draggable={false}
        src={'data:image/jpeg;base64,' + frame.image}
        onPointerDown={event => {
          if (!frame.controlling || event.button !== 0) return
          touchStart.current = { x: event.clientX, y: event.clientY, frame_version: frame.frame_version }
          event.currentTarget.setPointerCapture?.(event.pointerId)
        }}
        onClick={event => {
          if (!frame.controlling) return
          setKeyboardPoint({ x: event.clientX, y: event.clientY })
          keyboard.current?.focus({ preventScroll: true })
        }}
        onPointerCancel={() => { touchStart.current = null }}
        onPointerUp={pointerUp}
        onWheel={event => {
          if (frame.controlling) forward({ operation: 'scroll', frame_version: frame.frame_version, ...point(event.clientX, event.clientY),
            dx: Math.max(-1200, Math.min(1200, event.deltaX)), dy: Math.max(-1200, Math.min(1200, event.deltaY)) })
        }}
      /> : <p role="status">{t(!connected ? 'browserPanel.disconnected' : frame.tab_reclaimed ? 'browserPanel.tabReclaimed' : frame.resource_limit ? 'browserPanel.resourceLimit' : frame.tab_limit ? 'browserPanel.tabLimit' : 'browserPanel.empty')}</p>}
    </div>
    <ConfirmDialog open={confirmClear} title={t('browserPanel.clear')} message={t('browserPanel.clearMessage')}
      danger loading={busy} confirmText={t('browserPanel.clear')} onCancel={() => { if (!busy) setConfirmClear(false) }}
      onConfirm={() => void act({ operation: 'clear' })} />
  </>

  if (popup) return createPortal(
    <div className="modal-overlay digital-browser-popup-backdrop" onClick={onClose}>
      <ResizablePanel ref={dialog} className="modal digital-browser-panel digital-browser-panel--popup"
        role="dialog" aria-modal="true" aria-label={t('browserPanel.title')} tabIndex={-1}
        minWidth={360} minHeight={240} onClick={event => event.stopPropagation()}>
        {content}
      </ResizablePanel>
    </div>,
    document.body,
  )

  return <aside ref={sidebar} className="digital-browser-panel" role={compact ? 'dialog' : undefined}
    aria-modal={compact || undefined} tabIndex={-1} aria-label={t('browserPanel.title')}>
    {content}
  </aside>
}
