import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useI18n, type TKey } from '../i18n'
import Button from './Button'
import Icon from './Icon'
import './WorkspaceSpotlight.css'

const steps: { target: string; label: TKey }[] = [
  { target: 'providers', label: 'providerSettings.nav' },
  { target: 'engines', label: 'settings.enginesNav' },
  { target: 'close-settings', label: 'settings.closeSettings' },
  { target: 'project', label: 'nav.addProject' },
  { target: 'workflow', label: 'layout.addWorkflowTitle' },
  { target: 'task', label: 'onboarding.steps.task.title' },
]

function visible(selector: string) {
  return Array.from(document.querySelectorAll<HTMLElement>(selector)).find(el => {
    const rect = el.getBoundingClientRect()
    return rect.width && rect.height &&
      getComputedStyle(el).visibility === 'visible' && !el.matches(':disabled') &&
      !el.closest('[inert]')
  })
}

export default function WorkspaceSpotlight({ paused, onExit }: { paused: boolean; onExit: () => void }) {
  const { t } = useI18n()
  const [index, setIndex] = useState(0)
  const [anchor, setAnchor] = useState<{ el: HTMLElement; left: number; top: number; width: number; height: number; label: string } | null>(null)
  const card = useRef<HTMLDivElement>(null)
  const exit = useRef(onExit)
  exit.current = onExit
  const step = steps[index]
  function advance() {
    if (index === steps.length - 1) exit.current()
    else setIndex(index + 1)
  }
  useLayoutEffect(() => {
    if (paused) return
    let previous: HTMLElement | undefined
    let frame = 0
    const update = () => {
      const returnButton = index >= 3 ? visible('.digital-home-back') : undefined
      const actual = returnButton ? undefined : visible(`[data-tour="${step.target}"]`)
      let el = returnButton || actual
      if (!el && index >= 3) {
        el = visible('.mobile-navigation-float[aria-expanded="false"]') || visible('.mobile-header [aria-controls="workstep-navigation"][aria-expanded="false"]')
        el ||= visible('.layout-sidebar-toggle[aria-expanded="false"]')
        el ||= visible('.layout-sidebar-section-toggle[aria-controls="workspace-projects-content"][aria-expanded="false"]')
        if (!el && index >= 4) el = visible('.layout-sidebar-nested-label:not(.layout-sidebar-session-label)[data-open="false"]')
        if (!el && index === 4) el = visible('[data-tour="project-row"][aria-expanded="false"]')
        if (!el && index === 5) el = visible('.layout-workflow-row[data-deleted="false"]') || visible('[data-tour="project-row"][aria-expanded="false"][data-has-workflows="true"]')
      }
      if (el !== previous) {
        previous = el
        el?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
        el?.focus({ preventScroll: true })
      }
      if (!el) { setAnchor(null); return }
      const r = el.getBoundingClientRect()
      const label = el === actual ? t(step.label) : el.getAttribute('aria-label') || el.innerText.trim()
      setAnchor(old => old?.el === el && old.left === r.left && old.top === r.top && old.width === r.width && old.height === r.height && old.label === label
        ? old : { el, left: r.left, top: r.top, width: r.width, height: r.height, label })
    }
    const schedule = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(update) }
    const onClick = (event: MouseEvent) => {
      // 高亮可能回退到别的入口，点了高亮处就必须前进，否则卡片一直说「点击高亮处继续」
      if (previous?.contains(event.target as Node)) advance()
      else schedule()
    }
    update()
    const observer = new window.MutationObserver(records => {
      if (records.some(record => !(record.target as Element).closest?.('.workspace-tour'))) schedule()
    })
    observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['class','style','aria-expanded','disabled'] })
    document.addEventListener('click', onClick, true)
    window.addEventListener('resize', schedule)
    window.addEventListener('scroll', schedule, true)
    document.addEventListener('transitionend', schedule)
    return () => {
      cancelAnimationFrame(frame); observer.disconnect()
      document.removeEventListener('click', onClick, true)
      window.removeEventListener('resize', schedule); window.removeEventListener('scroll', schedule, true)
      document.removeEventListener('transitionend', schedule)
    }
  }, [index, paused, step, t])
  useEffect(() => {
    if (paused) return
    function key(event: KeyboardEvent) {
      if (event.key === 'Escape') { event.preventDefault(); event.stopImmediatePropagation(); exit.current(); return }
      if (event.key !== 'Tab') return
      const controls = [...(anchor ? [anchor.el] : []), ...Array.from(card.current?.querySelectorAll('button') ?? [])]
      if (!controls.length) return
      event.preventDefault()
      event.stopImmediatePropagation()
      const position = controls.indexOf(document.activeElement as HTMLElement)
      controls[(position + (event.shiftKey ? -1 : 1) + controls.length) % controls.length].focus()
    }
    window.addEventListener('keydown', key, true)
    return () => window.removeEventListener('keydown', key, true)
  }, [anchor, paused])
  if (paused) return createPortal(<div className="workspace-tour workspace-tour--paused" role="status">
    <div className="workspace-tour-paused">
      <span>{t('settings.tourPaused')} · {index + 1} / {steps.length}</span>
      <Button variant="icon" aria-label={t('common.close')} onClick={onExit}><Icon name="x" /></Button>
    </div>
  </div>, document.body)
  const w = window.innerWidth, h = window.innerHeight
  const x = anchor ? Math.max(0, anchor.left - 4) : 0
  const y = anchor ? Math.max(0, anchor.top - 4) : 0
  const right = anchor ? Math.min(w, anchor.left + anchor.width + 4) : 0
  const bottom = anchor ? Math.min(h, anchor.top + anchor.height + 4) : 0
  const width = Math.min(304, w - 24)
  const top = anchor ? (bottom + 180 < h ? bottom + 12 : Math.max(8, y - 165)) : Math.max(8, (h - 124) / 2)
  return createPortal(<div className="workspace-tour">
    {anchor && <svg width="100%" height="100%" aria-hidden="true"><path fillRule="evenodd" d={`M0 0H${w}V${h}H0Z M${x} ${y}H${right}V${bottom}H${x}Z`}/></svg>}
    {anchor && <div className="workspace-tour-ring" style={{ left:x, top:y, width:right-x, height:bottom-y }}/>}
    <div ref={card} className="workspace-tour-card" role="region" aria-live="polite" style={{ width, top, left:Math.max(12,Math.min(w-width-12,anchor ? x : (w-width)/2)) }}>
      <header>
        <small>{t('settings.onboardingTitle')} · {index + 1} / {steps.length}</small>
        <Button variant="icon" aria-label={t('common.close')} onClick={onExit}><Icon name="x" /></Button>
      </header>
      <strong>{anchor?.label || t(step.label)}</strong>
      <p>{t(anchor ? 'settings.tourClick' : 'settings.tourUnavailable')}</p>
      <footer>
        <span className="workspace-tour-progress" aria-hidden="true">
          {steps.map((item, position) => <i key={item.target} data-filled={position <= index} />)}
        </span>
        {(!anchor || index >= 3) && <Button variant="ghost" onClick={advance}>{t('settings.tourSkip')}</Button>}
      </footer>
    </div>
  </div>, document.body)
}
