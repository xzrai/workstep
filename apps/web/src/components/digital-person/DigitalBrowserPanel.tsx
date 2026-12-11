import { useEffect, useId, useRef, useState, type PointerEvent } from 'react'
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
  const [dockWidth, setDockWidth] = useState<number>()
  const resize = useRef<{ pointerId: number; x: number; width: number; max: number } | null>(null)
  const [resizing, setResizing] = useState(false)
  useEffect(() => {
    if (compact || popup) {
      resize.current = null
      setResizing(false)
    }
  }, [compact, popup])
  const dialog = useRef<HTMLDivElement>(null)
  const tabList = useRef<HTMLDivElement>(null)
  const modeButton = useRef<HTMLButtonElement>(null)
  const [viewer] = useState(() => Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join(''))
  const panelId = useId()
  const tabId = useRef('')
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
  const viewport = useRef<HTMLDivElement>(null)
  const supportsViewport = useRef(false)
  supportsViewport.current = Boolean(frame.adaptive_viewport)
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

  function frameAction(): BrowserPanelAction {
    const element = viewport.current
    if (!supportsViewport.current || !element || !control.current || resize.current) return { operation: 'frame' }
    const { clientWidth: width, clientHeight: height } = element
    if (width < 240 || height < 160) return { operation: 'frame' }
    const scale = Math.min(1, 1920 / width, 1800 / height)
    return {
      operation: 'frame',
      viewport_width: Math.max(240, Math.floor(width * scale)),
      viewport_height: Math.max(160, Math.floor(height * scale)),
    }
  }

  useEffect(() => {
    mounted.current = true
    let active = true
    let clock: ReturnType<typeof setTimeout>
    async function poll() {
      if (!document.hidden && !inFlight.current) {
        const generation = requestGeneration.current
        try {
          const next = await digitalBrowserApi.panel(viewer, { project, session, tab_id: tabId.current }, frameAction())
          if (active && generation === requestGeneration.current) {
            if (tabId.current && next.tabs && !next.tabs.some(tab => tab.id === tabId.current)) {
              tabId.current = ''
              setAddress('')
            }
            setFrame(current => next.frame_pending && current.image ? { ...current, ...next } : next)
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
      void digitalBrowserApi.panel(viewer, { project, session, tab_id: tabId.current }, { operation: 'release' }, true).catch(() => {})
    }
  }, [viewer, project, session])

  async function act(action: BrowserPanelAction, target = tabId.current) {
    if (inFlight.current) return false
    requestGeneration.current++
    inFlight.current = true
    setBusy(true)
    setError('')
    setNote('')
    try {
      const result = await digitalBrowserApi.panel(viewer, { project, session, tab_id: target }, action)
      const remainingTabs = result.tabs?.filter(tab => tab.id !== target)
      const nextTab = action.operation === 'clear' ? ''
        : action.operation === 'new_tab' ? result.tab_id ?? tabId.current
          : action.operation === 'close_tab' && target === tabId.current
            ? remainingTabs?.[selectedTab]?.id ?? remainingTabs?.at(-1)?.id ?? ''
            : tabId.current
      if (nextTab !== tabId.current || (action.operation === 'close_tab' && target === tabId.current)) {
        if (action.operation === 'new_tab') await releaseTab()
        tabId.current = nextTab
        setAddress('')
        setFrame({ tabs: result.tabs })
      } else if (action.operation === 'close_tab') {
        setFrame(current => ({ ...current, tabs: result.tabs }))
      }
      if (action.operation === 'clear') {
        setAddress('')
        setSettings(false)
        setConfirmClear(false)
        setNote(t('browserPanel.cleared'))
      }
      try {
        const next = await digitalBrowserApi.panel(viewer, { project, session, tab_id: tabId.current }, frameAction())
        setFrame(current => next.frame_pending && current.image ? { ...current, ...next } : next)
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

  async function releaseTab() {
    await digitalBrowserApi.panel(viewer, { project, session, tab_id: tabId.current },
      { operation: 'release' }, true).catch(() => {})
  }

  async function selectTab(id: string) {
    if (id === tabId.current || inFlight.current) return
    requestGeneration.current++
    inFlight.current = true
    setBusy(true)
    try {
      await releaseTab()
      if (!mounted.current) return
      tabId.current = id
      setAddress('')
      setError('')
      setNote('')
      setFrame(current => ({ tabs: current.tabs }))
      const next = await digitalBrowserApi.panel(viewer, { project, session, tab_id: id }, { operation: 'frame' })
      setFrame(next)
      setConnected(true)
    } catch {
      setConnected(false)
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  function forward(action: BrowserPanelAction) {
    const tab = tabId.current
    if (action.operation === 'scroll') {
      if (queuedScrolls.current >= 2) return
      queuedScrolls.current++
    }
    pendingInput.current = pendingInput.current.then(async () => {
      try {
        if (mounted.current && control.current && tab === tabId.current) await act(action)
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
  const tabs = frame.tabs ?? [{ id: '', label: '', title: undefined }]
  const selectedTab = Math.max(0, tabs.findIndex(tab => tab.id === tabId.current))
  const activeTab = tabId.current
  useEffect(() => {
    const list = tabList.current
    if (!list) return
    const showSelected = () => {
      list.querySelector('[data-selected=true]')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
    }
    showSelected()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(showSelected)
    observer.observe(list)
    return () => observer.disconnect()
  }, [activeTab, selectedTab])
  const content = <>
    <div className="digital-browser-panel-tabbar" data-dialog-drag-handle={popup || undefined}>
      <div ref={tabList} className="digital-browser-panel-tabs" role="tablist" aria-label={t('browserPanel.tabs')}
        onKeyDown={event => {
          const offset = event.key === 'ArrowLeft' ? -1 : event.key === 'ArrowRight' ? 1 : 0
          if (!offset && event.key !== 'Home' && event.key !== 'End') return
          event.preventDefault()
          if (busy) return
          const index = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
            : (selectedTab + offset + tabs.length) % tabs.length
          event.currentTarget.querySelectorAll<HTMLButtonElement>('[role=tab]')[index]?.focus()
          void selectTab(tabs[index].id)
        }}>
        {tabs.map(({ id, label, title }, index) => {
          const name = title || (label ? label.replace(/^https?:\/\//, '') : index === 0 ? t('browserPanel.title') : t('browserPanel.newTab'))
          const selected = activeTab === id
          return <div key={id} className="digital-browser-panel-tab" data-selected={selected} role="presentation">
            <Button id={panelId + '-tab-' + id} className="digital-browser-panel-tab-label"
              type="button" role="tab" aria-selected={selected} aria-controls={panelId}
              tabIndex={selected ? 0 : -1} title={title && label ? title + '\n' + label : label || name} onClick={() => void selectTab(id)}>
              <span>{name}</span>
            </Button>
            {(id || (frame.adaptive_viewport && label)) && <Button type="button" variant="icon" className="digital-browser-panel-tab-close"
              disabled={busy || !connected} title={t('browserPanel.closeTab')}
              aria-label={t('browserPanel.closeTab') + ' ' + name}
              onClick={event => {
                const button = event.currentTarget
                void act({ operation: 'close_tab' }, id).then(ok => {
                  if (ok && !button.isConnected && document.activeElement === document.body) {
                    tabList.current?.querySelector<HTMLButtonElement>('[aria-selected=true]')?.focus()
                  }
                })
              }}><Icon name="x" /></Button>}
          </div>
        })}
      </div>
      {frame.tabs && <Button type="button" variant="icon" disabled={busy || !connected}
        title={t('browserPanel.newTab')} aria-label={t('browserPanel.newTab')}
        onClick={() => void act({ operation: 'new_tab' })}><Icon name="plus" /></Button>}
      <Button type="button" variant="icon" title={t('common.close')} aria-label={t('common.close')} onClick={onClose}>
        <Icon name="x" />
      </Button>
    </div>
    <form className="digital-browser-panel-bar" data-dialog-drag-handle={popup || undefined} onSubmit={event => {
      event.preventDefault()
      if (address.trim()) void act({ operation: 'navigate', url: address.trim() }).then(ok => {
        if (ok) setAddress('')
      })
    }}>
      <div className="digital-browser-panel-history">
        <Button type="button" variant="icon" title={t('browserPanel.back')} aria-label={t('browserPanel.back')}
          disabled={!connected || !frame.controlling || !frame.can_go_back || busy}
          onClick={() => { setAddress(''); void act({ operation: 'back' }) }}><Icon name="chevron-left" /></Button>
        <Button type="button" variant="icon" title={t('browserPanel.forward')} aria-label={t('browserPanel.forward')}
          disabled={!connected || !frame.controlling || !frame.can_go_forward || busy}
          onClick={() => { setAddress(''); void act({ operation: 'forward' }) }}><Icon name="chevron-right" /></Button>
      </div>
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
      </div>
    </form>
    {settings && <div className="digital-browser-panel-settings">
      <Button variant="ghost" disabled={!connected || frame.available === false || busy}
        onClick={() => setConfirmClear(true)}>{t('browserPanel.clear')}</Button>
    </div>}
    {error && <p className="digital-browser-panel-feedback" role="alert">{error}</p>}
    {note && <p className="digital-browser-panel-feedback" role="status">{note}</p>}
    <div ref={viewport} className="digital-browser-panel-surface" id={panelId} role="tabpanel" aria-labelledby={panelId + '-tab-' + tabId.current} data-controlling={Boolean(frame.controlling)}>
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

  function dockLimits() {
    const panel = sidebar.current
    const width = panel?.getBoundingClientRect().width ?? 300
    const main = panel?.parentElement?.querySelector('.layout-main')
    return { width, max: Math.max(300, width + (main?.getBoundingClientRect().width ?? 240) - 240) }
  }

  return <aside ref={sidebar} className="digital-browser-panel" role={compact ? 'dialog' : undefined}
    style={!compact && dockWidth !== undefined ? { flexBasis: dockWidth } : undefined}
    data-resizing={resizing || undefined}
    aria-modal={compact || undefined} tabIndex={-1} aria-label={t('browserPanel.title')}>
    {!compact && <div className="digital-browser-panel-resizer" role="separator" aria-orientation="vertical"
      aria-label={t('browserPanel.title')} tabIndex={0}
      onPointerDown={event => {
        if (event.button !== 0 || !event.isPrimary) return
        event.preventDefault()
        event.currentTarget.setPointerCapture(event.pointerId)
        resize.current = { pointerId: event.pointerId, x: event.clientX, ...dockLimits() }
        setResizing(true)
      }}
      onPointerMove={event => {
        const start = resize.current
        if (start?.pointerId !== event.pointerId) return
        setDockWidth(Math.min(start.max, Math.max(300, start.width + start.x - event.clientX)))
      }}
      onLostPointerCapture={() => {
        resize.current = null
        setResizing(false)
      }}
      onKeyDown={event => {
        if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
        event.preventDefault()
        const { width, max } = dockLimits()
        setDockWidth(Math.min(max, Math.max(300, width + (event.key === 'ArrowLeft' ? 16 : -16))))
      }} />}
    {content}
  </aside>
}
