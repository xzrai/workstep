import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type PointerEvent, type ReactNode } from 'react'
import type { RoundtableSnapshot } from '../../api/roundtable'
import { thinkingEffortLabel } from '../../utils/thinkingEffort'
import { engineLabel } from '../../engineMeta'
import { useI18n } from '../../i18n'
import Button from '../Button'
import Icon from '../Icon'
import Spinner from '../Spinner'
import RoundtableAvatar, { roundtableRoleDescription } from './RoundtableAvatar'
import RoundtableSeatMenu, { type RoundtableSeatMenuTarget } from './RoundtableSeatMenu'

const WIDTH_KEY = 'workstep:roundtable-aside-width'
const MIN_WIDTH = 256
const MAX_WIDTH = 560
const MESSAGE_MIN_WIDTH = 360
const DIVIDER_WIDTH = 8
const DEFAULT_BOARD_SHARE = 50
const MIN_BOARD_SHARE = 15
const MAX_BOARD_SHARE = 85

const clampBoardShare = (share: number) => Math.min(MAX_BOARD_SHARE, Math.max(MIN_BOARD_SHARE, share))

function saveAsideWidth(width: number | null) {
  try {
    if (width === null) sessionStorage.removeItem(WIDTH_KEY)
    else sessionStorage.setItem(WIDTH_KEY, String(width))
  } catch { /* Optional window preference. */ }
}

export default function RoundtableHistoryAside({
  id, expanded, members, activeAgentIds, coordinator, board, latestMessageByMember, onLocate, onSettings, onAdd, memberActions,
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
  onAdd?: () => void
  memberActions?: ReactNode
}) {
  const { t } = useI18n()
  const settingsLabel = t('nav.settings')
  const resizeBoardLabel = t('roundtable.resizeBoard')
  const [boardShare, setBoardShare] = useState(DEFAULT_BOARD_SHARE)
  const boardDrag = useRef<{ id: number; startY: number; share: number; height: number } | null>(null)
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
  const orderedMembers = [
    ...members.filter(member => member.enabled !== false && member.role === 'host'),
    ...members.filter(member => member.enabled !== false && member.role !== 'host'),
    ...members.filter(member => member.enabled === false),
  ]
  const memberIds = orderedMembers.map(member => member.id).join('\u001f')
  const [visibleMembers, setVisibleMembers] = useState<Array<{ member: RoundtableSnapshot['members'][number]; phase: 'stable' | 'enter' | 'exit' }>>(
    () => orderedMembers.map(member => ({ member, phase: 'stable' })),
  )
  useEffect(() => {
    const incoming = new Set(orderedMembers.map(member => member.id))
    setVisibleMembers(current => {
      const previous = new Map(current.map(item => [item.member.id, item]))
      return [
        ...orderedMembers.map(member => ({ member,
          phase: !previous.has(member.id) || previous.get(member.id)?.phase === 'exit' ? 'enter' as const : previous.get(member.id)!.phase })),
        ...current.filter(item => !incoming.has(item.member.id)).map(item => ({ ...item, phase: 'exit' as const })),
      ]
    })
  }, [memberIds])
  useEffect(() => {
    if (!visibleMembers.some(item => item.phase !== 'stable')) return
    const delay = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 0 : 220
    const timer = window.setTimeout(() => setVisibleMembers(current => current
      .filter(item => item.phase !== 'exit').map(item => ({ ...item, phase: 'stable' }))), delay)
    return () => window.clearTimeout(timer)
  }, [visibleMembers])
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

  const select = (memberId: string) => {
    setSelectedId(memberId)
    const messageId = latestMessageByMember.get(memberId)
    if (messageId) onLocate(messageId)
  }

  const startBoardResize = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || boardDrag.current) return
    const divider = event.currentTarget
    const height = (divider.previousElementSibling?.clientHeight ?? 0) + (divider.nextElementSibling?.clientHeight ?? 0)
    if (!height) return
    event.preventDefault()
    divider.setPointerCapture(event.pointerId)
    boardDrag.current = { id: event.pointerId, startY: event.clientY, height, share: boardShare }
  }

  const finishBoardResize = (event: PointerEvent<HTMLDivElement>) => {
    if (boardDrag.current?.id === event.pointerId) boardDrag.current = null
  }

  return <><aside ref={aside} id={id} className="roundtable-history-aside" data-expanded={expanded}
    aria-label={t('roundtable.members')} style={{ '--roundtable-aside-width': `${width}px`,
      '--roundtable-board-track': `${boardShare}fr`, '--roundtable-members-track': `${100 - boardShare}fr`,
    } as CSSProperties}>
    {board && <>
      <div id={`${id}-board`} className="roundtable-aside-board">{board}</div>
      <div className="roundtable-board-divider" role="separator" tabIndex={0} aria-orientation="horizontal"
        aria-label={resizeBoardLabel} title={resizeBoardLabel} aria-controls={`${id}-board`}
        aria-valuemin={MIN_BOARD_SHARE} aria-valuemax={MAX_BOARD_SHARE} aria-valuenow={Math.round(boardShare)}
        onPointerDown={startBoardResize}
        onPointerMove={event => {
          const current = boardDrag.current
          if (!current || current.id !== event.pointerId) return
          setBoardShare(clampBoardShare(current.share + (event.clientY - current.startY) / current.height * 100))
        }}
        onPointerUp={finishBoardResize} onPointerCancel={finishBoardResize} onLostPointerCapture={finishBoardResize}
        onDoubleClick={() => setBoardShare(DEFAULT_BOARD_SHARE)}
        onKeyDown={event => {
          if (event.key === 'Home') setBoardShare(DEFAULT_BOARD_SHARE)
          else if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
            const step = event.key === 'ArrowDown' ? 5 : -5
            setBoardShare(share => clampBoardShare(share + step))
          } else return
          event.preventDefault()
        }} />
    </>}
    <section className="roundtable-member-section" aria-labelledby={`${id}-members`}>
      <div className="roundtable-member-section-heading"><h3 id={`${id}-members`}>
        {t('roundtable.members')}{' '}<span className="roundtable-member-count">{members.length}</span>
      </h3><div className="roundtable-member-section-actions">{memberActions}
        {onAdd && <Button size="sm" variant="ghost" onClick={onAdd}><Icon name="plus" />{t('roundtable.addMember')}</Button>}
      </div></div>
      <ul className="roundtable-member-list" role="list">
        {visibleMembers.map(item => {
          const member = orderedMembers.find(candidate => candidate.id === item.member.id) ?? item.member
          const name = label(member)
          const note = roundtableRoleDescription(member.role, member.name) ?? member.prompt.trim()
          const engine = engineLabel(member.engine ?? 'tau', t)
          const model = member.model || t('chatInput.defaultModel')
          const effort = member.thinking_effort ? thinkingEffortLabel(member.thinking_effort, t) : t('coord.thinkingEffortDefault')
          const detailsId = `${id}-member-${member.id}`
          return <li key={member.id} className="roundtable-member-branch" data-member-id={member.id}
            data-phase={item.phase} data-enabled={member.enabled !== false}>
            <div className="roundtable-member-item">
              <Button size="sm" variant="ghost" className="roundtable-member-row"
                aria-label={name} aria-describedby={detailsId} aria-haspopup="menu" aria-expanded={seatMenu?.id === member.id}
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
                <span className="roundtable-member-avatar">
                  <RoundtableAvatar appearance={member} role={member.role} name={member.name} compact />
                  {activeAgentIds?.has(member.id) && <span className="roundtable-member-progress"><Spinner size="100%" /></span>}
                </span>
                <span className="roundtable-member-content">
                  <span className="roundtable-member-heading">
                    <span className="roundtable-member-name" title={name}>{name}</span>
                    {member.enabled === false && <span className="roundtable-member-disabled">{t('roundtable.disabled')}</span>}
                  </span>
                  <span id={detailsId} className="roundtable-member-details">
                    {note && <span className="roundtable-member-note" title={note}>{note}</span>}
                    <span className="roundtable-member-config" title={`${engine} · ${model} · ${effort}`}>
                      <span className="roundtable-member-engine">{engine}</span>
                      <span aria-hidden="true"> · </span>
                      <span className="roundtable-member-model">{model}</span>
                      <span aria-hidden="true"> · </span>
                      <span>{effort}</span>
                    </span>
                  </span>
                </span>
              </Button>
              <Button size="sm" variant="ghost" className="roundtable-member-settings"
                aria-label={`${name} · ${settingsLabel}`} title={settingsLabel} aria-haspopup="dialog"
                onClick={() => onSettings(member.id)}>
                <Icon name="settings" />
              </Button>
            </div>
          </li>
        })}
      </ul>
    </section>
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
