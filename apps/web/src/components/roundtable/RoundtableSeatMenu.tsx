import { useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useI18n } from '../../i18n'
import { SidebarActionItem, SidebarActionMenu } from '../SidebarActionMenu'

export interface RoundtableSeatMenuTarget {
  id: string
  trigger: HTMLButtonElement
  x: number
  y: number
}

export default function RoundtableSeatMenu({ target, name, onClose, onSettings }: {
  target: RoundtableSeatMenuTarget
  name: string
  onClose: () => void
  onSettings: (id: string) => void
}) {
  const { t } = useI18n()
  const menu = useRef<HTMLDivElement>(null)
  const [position, setPosition] = useState({ x: target.x, y: target.y })

  useLayoutEffect(() => {
    const bounds = menu.current!.getBoundingClientRect()
    setPosition({ x: Math.max(8, Math.min(target.x, window.innerWidth - bounds.width - 8)),
      y: Math.max(8, Math.min(target.y, window.innerHeight - bounds.height - 8)) })
    menu.current?.querySelector('button')?.focus({ preventScroll: true })

    const outside = (event: globalThis.PointerEvent) => {
      if (!menu.current?.contains(event.target as Node)) onClose()
    }
    const scroll = (event: Event) => {
      if (event.target instanceof Node && event.target.contains(target.trigger)) onClose()
    }
    document.addEventListener('pointerdown', outside, true)
    window.addEventListener('scroll', scroll, true)
    window.addEventListener('resize', onClose)
    return () => {
      document.removeEventListener('pointerdown', outside, true)
      window.removeEventListener('scroll', scroll, true)
      window.removeEventListener('resize', onClose)
    }
  }, [target, onClose])

  return createPortal(<SidebarActionMenu ref={menu} x={position.x} y={position.y}>
    <div className="roundtable-seat-menu" role="menu" aria-label={name}
      onContextMenu={event => event.preventDefault()}
      onKeyDown={event => {
        if (event.key !== 'Escape' && event.key !== 'Tab') return
        if (event.key === 'Escape') event.preventDefault()
        event.stopPropagation()
        onClose()
        target.trigger.focus({ preventScroll: true })
      }}>
      <SidebarActionItem icon="settings" role="menuitem" onClick={() => {
        onClose()
        target.trigger.focus({ preventScroll: true })
        onSettings(target.id)
      }}>{t('nav.settings')}</SidebarActionItem>
    </div>
  </SidebarActionMenu>, document.body)
}
