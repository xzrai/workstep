import './FloatingMenu.css'
import { SKIN_EVENT } from '../skins/runtime'
import { useCompactLayout } from '../hooks/useCompactLayout'
import MobileSheet from './MobileSheet'
import { useI18n } from '../i18n'
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import Icon from './Icon'

/* ══════════════════════════════════════════
   FloatingMenu — Codex-style option menu.

   Anchored to the trigger button's bounding rect and opens to the right of
   it (flipping when it would overflow the viewport). Positioned with
   `position: fixed` and rendered through a portal into <body> so it never
   gets clipped by overflowing containers (e.g. the ChatInput config
   popover). Used by the engine/model picker and the permission selector.
   ══════════════════════════════════════════ */

export interface FloatingMenuOption {
  value: string
  label: string
  description?: string
  disabled?: boolean
  /** Per-entry leading icon (e.g. an engine avatar); falls back to the menu-level icon. */
  icon?: ReactNode
  /** Allow a menu entry to reveal another level without dismissing the menu. */
  keepOpen?: boolean
  /** Multiple independent engine configuration fields can be selected. */
  selected?: boolean
  hasChildren?: boolean
}

export interface AnchorRect {
  left: number
  top: number
  width: number
  height: number
}

export interface FloatingMenuProps {
  anchor: AnchorRect
  options: FloatingMenuOption[]
  value: string
  onSelect: (value: string) => void
  onClose: () => void
  /** Trigger button: clicks on it do not close the menu (toggle handled by the caller). */
  triggerRef?: RefObject<HTMLElement | null>
  /** Which way the menu opens from the trigger. */
  side?: 'right' | 'top' | 'bottom'
  /** Called with true/false while the pointer enters/leaves the menu (hover flyouts). */
  onHoverChange?: (hovering: boolean) => void
  icon?: 'terminal' | 'sparkles' | 'sliders-horizontal' | 'image' | 'shield' | 'zap'
  width?: number
  title?: string
  /** Show a filter input. Defaults to true when there are more than 7 options. */
  searchable?: boolean
}

export function useFloatingMenu() {
  const [anchor, setAnchor] = useState<AnchorRect | null>(null)
  const openFrom = (element: HTMLElement | null) => {
    if (!element) return
    const rect = element.getBoundingClientRect()
    setAnchor({ left: rect.left, top: rect.top, width: rect.width, height: rect.height })
  }
  const close = () => setAnchor(null)
  return { anchor, openFrom, close }
}

/** Case-insensitive substring match over label + description + value. */
export function filterMenuOptions(options: FloatingMenuOption[], query: string) {
  const normalized = query.trim().toLowerCase()
  if (!normalized) return options
  return options.filter((option) =>
    `${option.label} ${option.description ?? ''} ${option.value}`.toLowerCase().includes(normalized),
  )
}

export default function FloatingMenu({
  anchor,
  options,
  value,
  onSelect,
  onClose,
  triggerRef,
  side = 'right',
  onHoverChange,
  icon,
  width = 240,
  title,
  searchable,
}: FloatingMenuProps) {
  useEffect(() => {
    const closeOnSkinChange = () => onClose()
    window.addEventListener(SKIN_EVENT, closeOnSkinChange)
    return () => window.removeEventListener(SKIN_EVENT, closeOnSkinChange)
  }, [onClose])
  const compact = useCompactLayout()
  const { t } = useI18n()
  const menuRef = useRef<HTMLDivElement>(null)
  const [position, setPosition] = useState({ left: 0, top: 0 })
  const [query, setQuery] = useState('')
  const showSearch = searchable ?? options.length > 7
  const visibleOptions = filterMenuOptions(options, query)

  useLayoutEffect(() => {
    if (compact) return
    const menu = menuRef.current
    if (!menu) return
    const menuWidth = menu.offsetWidth || width
    const menuHeight = menu.offsetHeight || options.length * 32 + 12
    const gutter = 8
    let left: number
    let top: number
    if (side === 'top' || side === 'bottom') {
      // Open vertically, right-aligned with the trigger, flipping at the viewport edge.
      left = anchor.left + anchor.width - menuWidth
      if (left < gutter) left = Math.max(gutter, anchor.left)
      if (left + menuWidth > window.innerWidth - gutter) {
        left = Math.max(gutter, window.innerWidth - menuWidth - gutter)
      }
      top = side === 'top' ? anchor.top - menuHeight - 6 : anchor.top + anchor.height + 6
      if (side === 'top' && top < gutter) top = anchor.top + anchor.height + 6
      if (side === 'bottom' && top + menuHeight > window.innerHeight - gutter) top = Math.max(gutter, anchor.top - menuHeight - 6)
    } else {
      // Open to the right of the trigger; when that would overflow the
      // viewport, open to its left instead (kept adjacent, never covering
      // the trigger/panel).
      left = anchor.left + anchor.width + 6
      if (left + menuWidth > window.innerWidth - gutter) {
        left = anchor.left - menuWidth - 6
        if (left < gutter) left = Math.max(gutter, window.innerWidth - menuWidth - gutter)
      }
      top = anchor.top
      if (top + menuHeight > window.innerHeight - gutter) {
        top = Math.max(gutter, window.innerHeight - menuHeight - gutter)
      }
    }
    setPosition({ left, top })
  }, [anchor, options.length, visibleOptions.length, showSearch, width, side, compact])

  useLayoutEffect(() => {
    if (compact) return
    const closeOnOutside = (event: globalThis.MouseEvent) => {
      if (menuRef.current?.contains(event.target as Node)) return
      if (triggerRef?.current?.contains(event.target as Node)) return
      onClose()
    }
    const closeWhenAnchorScrolls = (event: Event) => {
      const trigger = triggerRef?.current
      const scrollTarget = event.target
      if (trigger && scrollTarget instanceof Node && !scrollTarget.contains(trigger)) return
      onClose()
    }
    window.addEventListener('mousedown', closeOnOutside)
    window.addEventListener('resize', onClose)
    window.addEventListener('scroll', closeWhenAnchorScrolls, true)
    return () => {
      window.removeEventListener('mousedown', closeOnOutside)
      window.removeEventListener('resize', onClose)
      window.removeEventListener('scroll', closeWhenAnchorScrolls, true)
    }
  }, [onClose, triggerRef, compact])

  const menu = (
    <div
      ref={menuRef}
      className={compact ? "mobile-menu-options" : "chat-input-menu"}
      role="dialog"
      style={compact ? { width: '100%' } : {
        position: 'fixed', left: position.left, top: position.top, zIndex: 2101, width,
        transformOrigin: side === 'top' ? 'bottom right' : 'top left',
      }}
      onMouseEnter={() => onHoverChange?.(true)}
      onMouseLeave={() => onHoverChange?.(false)}
    >
      {title && !compact && <div className="chat-input-menu-label">{title}</div>}
      {showSearch && (
        <label className="chat-input-menu-search" onMouseDown={(event) => event.stopPropagation()}>
          <Icon name="search" size={13} strokeWidth={2} />
          <input
            autoFocus
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t('common.searchOptions')}
            aria-label={t('common.searchOptions')}
          />
        </label>
      )}
      <div className="chat-input-menu-list" role="listbox">
      {visibleOptions.map((option) => {
        const selected = (option.selected ?? (option.value === value))
        return (
          <button
            key={option.value}
            type="button"
            className="chat-input-menu-item"
            data-selected={selected}
            disabled={option.disabled}
            onClick={() => {
              onSelect(option.value)
              if (!option.keepOpen) onClose()
            }}
            style={{
              height: 'auto', minHeight: 30, paddingTop: 5, paddingBottom: 5,
              opacity: option.disabled ? 0.5 : 1,
              cursor: option.disabled ? 'not-allowed' : 'pointer',
            }}
          >
            {(option.icon || icon) && (
              <span className="chat-input-menu-icon">
                {option.icon ?? <Icon name={icon!} size={13} strokeWidth={1.8} />}
              </span>
            )}
            <span style={{ flex: 1, minWidth: 0 }}>
              <span style={{ display: 'block', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {option.label}
              </span>
              {option.description && (
                <span className="chat-input-menu-description">
                  {option.description}
                </span>
              )}
            </span>
            {option.hasChildren && <Icon name="chevron-right" size={12} strokeWidth={1.8} />}
            {selected && (
              <span className="chat-input-menu-check">
                <Icon name="check" size={13} strokeWidth={2.2} />
              </span>
            )}
          </button>
        )
      })}
      {visibleOptions.length === 0 && (
        <div className="chat-input-menu-empty">{t('common.noMatchingOptions')}</div>
      )}
      </div>
    </div>
  )
  if (compact) return <MobileSheet open title={title || t('common.select')} onClose={onClose}>{menu}</MobileSheet>
  return createPortal(menu, document.body)
}
