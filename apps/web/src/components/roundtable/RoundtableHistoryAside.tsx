import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent, type ReactNode } from 'react'
import type { RoundtableSnapshot } from '../../api/roundtable'
import { useI18n } from '../../i18n'
import Button from '../Button'
import Spinner from '../Spinner'
import RoundtableAvatar from './RoundtableAvatar'
import RoundtableSeatMenu, { type RoundtableSeatMenuTarget } from './RoundtableSeatMenu'

const WIDTH_KEY = 'workstep:roundtable-aside-width'
const MIN_WIDTH = 256
const MAX_WIDTH = 560
const MESSAGE_MIN_WIDTH = 360
const DIVIDER_WIDTH = 8

function saveAsideWidth(width: number | null) {
  try {
    if (width === null) sessionStorage.removeItem(WIDTH_KEY)
    else sessionStorage.setItem(WIDTH_KEY, String(width))
  } catch { /* Optional window preference. */ }
}

export default function RoundtableHistoryAside({
  id, expanded, members, activeAgentIds, coordinator, board, latestMessageByMember, onLocate, onSettings,
}: {
  id: string
  expanded: boolean
  members: RoundtableSnapshot['members']
  activeAgentIds?: ReadonlySet<string>
  coordinator: string
  board?: ReactNode
  latestMessageByMember: ReadonlyMap<string, string>
  onLocate: (id: string) => void
  onSettings: (memberId: string) => void
}) {
  const { t } = useI18n()
  const [selectedId, setSelectedId] = useState<string>()
  const [seatMenu, setSeatMenu] = useState<RoundtableSeatMenuTarget | null>(null)
  const press = useRef<{ trigger: HTMLButtonElement; pointerId: number; x: number; y: number; timer: number } | null>(null)
  const suppressClick = useRef<HTMLButtonElement | null>(null)
  const [preferredWidth, setPreferredWidth] = useState<number | null>(() => {
    try {
      const width = Number(sessionStorage.getItem(WIDTH_KEY))
      return Number.isFinite(width) && width >= MIN_WIDTH ? width : null
    } catch { return null }
  })
  const [dragWidth, setDragWidth] = useState<number | null>(null)
  const [paneWidth, setPaneWidth] = useState(0)
  const aside = useRef<HTMLElement>(null)
  const drag = useRef<{ id: number; startX: number; startWidth: number; width: number; direction: number } | null>(null)
  const ring = useRef<HTMLDivElement>(null)
  const label = (member: RoundtableSnapshot['members'][number]) => member.role === 'host' ? coordinator : member.name
  const menuMember = seatMenu && members.find(member => member.id === seatMenu.id)
  const maxWidth = paneWidth ? Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, paneWidth - MESSAGE_MIN_WIDTH - DIVIDER_WIDTH)) : MAX_WIDTH
  const clampWidth = (width: number) => Math.round(Math.min(maxWidth, Math.max(MIN_WIDTH, width)))
  const width = clampWidth(dragWidth ?? preferredWidth ?? (members.length > 6 ? 416 : 360))

  const closeSeatMenu = useCallback(() => setSeatMenu(null), [])
  const cancelPress = useCallback(() => {
    if (press.current) window.clearTimeout(press.current.timer)
    press.current = null
  }, [])
  useEffect(() => {
    const scroll = (event: Event) => {
      if (press.current && event.target instanceof Node && event.target.contains(press.current.trigger)) cancelPress()
    }
    window.addEventListener('scroll', scroll, true)
    return () => { cancelPress(); window.removeEventListener('scroll', scroll, true) }
  }, [cancelPress])

  const openFromSeat = (id: string, trigger: HTMLButtonElement) => {
    const rect = trigger.getBoundingClientRect()
    setSeatMenu({ id, trigger, x: rect.left, y: rect.bottom + 4 })
  }
  const startPress = (event: PointerEvent<HTMLButtonElement>, id: string) => {
    if (!event.isPrimary) return
    cancelPress()
    suppressClick.current = null
    if (event.button !== 0 || event.pointerType !== 'touch') return
    const trigger = event.currentTarget
    press.current = { trigger, pointerId: event.pointerId, x: event.clientX, y: event.clientY,
      timer: window.setTimeout(() => {
        press.current = null
        if (!trigger.isConnected) return
        suppressClick.current = trigger
        openFromSeat(id, trigger)
      }, 500) }
  }
  const endPress = (event: PointerEvent<HTMLButtonElement>) => {
    if (event.pointerId === press.current?.pointerId) cancelPress()
  }

  useLayoutEffect(() => {
    const pane = aside.current?.parentElement
    if (!pane) return
    const measure = () => setPaneWidth(pane.clientWidth)
    measure()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    observer?.observe(pane)
    return () => observer?.disconnect()
  }, [])

  const finishResize = (event: PointerEvent<HTMLDivElement>) => {
    const current = drag.current
    if (!current || current.id !== event.pointerId) return
    drag.current = null
    setDragWidth(null)
    if (current.width !== current.startWidth) {
      const next = clampWidth(current.width)
      setPreferredWidth(next)
      saveAsideWidth(next)
    }
  }

  const positions = useMemo(() => Array.from({ length: members.length }, (_, i) => {
    // Space upright name tags by their horizontal or vertical clearance in each
    // octant. This leaves a little extra room for seats beside the diagonals.
    const octants = 8 * i / members.length
    const octant = Math.floor(octants)
    const t = octants - octant
    const diagonal = Math.PI / 4
    const offset = octant % 2 === 0 ? Math.asin(t * Math.SQRT1_2)
      : diagonal - Math.asin((1 - t) * Math.SQRT1_2)
    const angle = octant * diagonal + offset
    return { x: Math.sin(angle), y: -Math.cos(angle) }
  }), [members.length])

  // Each seat keeps its natural label width. Grow the circle until adjacent
  // upright buttons have a gap, including when a name wraps or fonts change.
  useLayoutEffect(() => {
    const element = ring.current
    if (!element) return
    const seats = Array.from(element.querySelectorAll<HTMLDivElement>('.roundtable-seat-group'))
    function measure() {
      if (!element || !element.clientWidth || !seats.length) return
      const boxes = seats.map((seat, i) => ({ ...positions[i], w: seat.offsetWidth, h: seat.offsetHeight }))
      const gap = seats.length > 8 ? 2 : 4
      let radius = Math.max(68, seats.length * 9)
      for (const [i, a] of boxes.entries()) {
        for (const b of boxes.slice(i + 1)) {
          const horizontal = ((a.w + b.w) / 2 + gap) / Math.abs(a.x - b.x)
          const vertical = ((a.h + b.h) / 2 + gap) / Math.abs(a.y - b.y)
          radius = Math.max(radius, Math.min(horizontal, vertical))
        }
      }
      radius = Math.ceil(radius)
      const extentX = Math.max(...boxes.map(b => Math.abs(b.x) * radius + b.w / 2))
      const clearance = boxes.map(b => Math.hypot(
        Math.max(0, Math.abs(b.x) * radius - b.w / 2), Math.max(0, Math.abs(b.y) * radius - b.h / 2),
      ))
      const tableRadius = Math.max(28, Math.min(...clearance) - 2)
      const top = Math.max(tableRadius, ...boxes.map(b => -b.y * radius + b.h / 2))
      const bottom = Math.max(tableRadius, ...boxes.map(b => b.y * radius + b.h / 2))
      element.style.setProperty('--ring-radius', radius + 'px')
      element.style.setProperty('--ring-width', Math.ceil(2 * extentX + 4) + 'px')
      element.style.setProperty('--ring-height', Math.ceil(top + bottom + 4) + 'px')
      element.style.setProperty('--ring-center-y', Math.ceil(top + 2) + 'px')
      element.style.setProperty('--table-diameter', 2 * tableRadius + 'px')
    }
    measure()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    seats.forEach(seat => observer?.observe(seat))
    if (element.parentElement) observer?.observe(element.parentElement)
    return () => observer?.disconnect()
  }, [members, positions])

  const select = (memberId: string) => {
    setSelectedId(memberId)
    const messageId = latestMessageByMember.get(memberId)
    if (messageId) onLocate(messageId)
  }

  return <><aside ref={aside} id={id} className="roundtable-history-aside" data-expanded={expanded}
    aria-label={t('roundtable.members')} style={{ '--roundtable-aside-width': `${width}px` } as CSSProperties}>
    <section className="roundtable-seating-section" data-many={members.length > 6}>
      <div className="roundtable-seating">
        <div ref={ring} className="roundtable-seat-map">
          <div className="roundtable-seat-table">
            <div className="roundtable-seat-count"><strong>{members.length}</strong><h3>{t('roundtable.members')}</h3></div>
          </div>
          {members.map((member, index) => {
            const { x, y } = positions[index]
            const position = { '--seat-x': x, '--seat-y': y } as CSSProperties
            const name = label(member)
            return <div key={member.id} className="roundtable-seat-group" style={position}>
              <Button size="sm" variant="ghost" className="roundtable-seat"
                aria-label={name} title={name} aria-haspopup="menu" aria-expanded={seatMenu?.id === member.id}
                aria-pressed={member.id === selectedId}
                onPointerDown={event => startPress(event, member.id)}
                onPointerMove={event => {
                  const current = press.current
                  if (current?.pointerId === event.pointerId && Math.hypot(event.clientX - current.x, event.clientY - current.y) > 10) cancelPress()
                }}
                onPointerUp={endPress} onPointerCancel={endPress} onPointerLeave={endPress}
                onContextMenu={event => {
                  event.preventDefault()
                  event.stopPropagation()
                  if ((event.nativeEvent as globalThis.PointerEvent).pointerType === 'touch' || press.current || suppressClick.current === event.currentTarget) return
                  setSeatMenu({ id: member.id, trigger: event.currentTarget, x: event.clientX, y: event.clientY })
                }}
                onKeyDown={event => {
                  if (event.key !== 'ContextMenu' && !(event.shiftKey && event.key === 'F10')) return
                  event.preventDefault()
                  openFromSeat(member.id, event.currentTarget)
                }}
                onClick={event => {
                  if (event.detail > 0 && suppressClick.current === event.currentTarget) {
                    suppressClick.current = null
                    return
                  }
                  select(member.id)
                }}>
                <span className="roundtable-seat-avatar">
                  <RoundtableAvatar role={member.role} name={member.name} compact />
                  {activeAgentIds?.has(member.id) && <span className="roundtable-seat-progress"><Spinner size="100%" /></span>}
                </span>
                <span className="roundtable-seat-name">{name}</span>
              </Button>
            </div>
          })}
        </div>
      </div>
    </section>
    {board && <div className="roundtable-aside-board">{board}</div>}
  </aside>
    {seatMenu && menuMember && <RoundtableSeatMenu target={seatMenu} name={label(menuMember)} onClose={closeSeatMenu} onSettings={onSettings} />}
    <div className="roundtable-aside-divider" role="separator" tabIndex={0}
      aria-label={t('roundtable.resizeAside')} title={t('roundtable.resizeAside')}
      aria-orientation="vertical" aria-controls={id} aria-valuemin={MIN_WIDTH} aria-valuemax={maxWidth} aria-valuenow={width}
      onPointerDown={event => {
        if (event.button !== 0 || drag.current) return
        event.preventDefault()
        event.stopPropagation()
        const direction = getComputedStyle(event.currentTarget).direction === 'rtl' ? -1 : 1
        drag.current = { id: event.pointerId, startX: event.clientX, startWidth: width, width, direction }
        event.currentTarget.setPointerCapture(event.pointerId)
      }}
      onPointerMove={event => {
        const current = drag.current
        if (!current || event.pointerId !== current.id) return
        const next = clampWidth(current.startWidth + (event.clientX - current.startX) * current.direction)
        if (next === current.width) return
        current.width = next
        setDragWidth(next)
      }}
      onPointerUp={finishResize} onPointerCancel={finishResize} onLostPointerCapture={finishResize}
      onKeyDown={event => {
        const direction = getComputedStyle(event.currentTarget).direction === 'rtl' ? -1 : 1
        let next: number
        switch (event.key) {
          case 'ArrowLeft': next = width - 16 * direction; break
          case 'ArrowRight': next = width + 16 * direction; break
          case 'Home': next = MIN_WIDTH; break
          case 'End': next = maxWidth; break
          default: return
        }
        event.preventDefault()
        const clamped = clampWidth(next)
        setPreferredWidth(clamped)
        saveAsideWidth(clamped)
      }}
      onDoubleClick={() => { setPreferredWidth(null); saveAsideWidth(null) }} />
  </>
}
