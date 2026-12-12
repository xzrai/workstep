import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import Icon from './Icon'
import EngineAvatar from './EngineAvatar'
import { useI18n } from '../i18n'
import { engineLabel } from '../engineMeta'
import type { EngineQuota, EngineQuotaWindow, QuotaResult } from '../api/client'

/** 余额型额度在触发按钮上舍弃小数、只保留个位，不向上取整虚报余额，也避免小数位挤占按钮宽度。 */
function balanceSummary(credits?: EngineQuota['credits']): string | undefined {
  if (!credits || credits.unlimited) return undefined
  const raw = credits.balance?.trim()
  if (!raw) return undefined
  const value = Number(raw)
  if (!Number.isFinite(value)) return undefined
  const rounded = Math.trunc(value)
  const unit = credits.unit?.trim()
  return unit ? `${rounded} ${unit}` : String(rounded)
}

export default function EngineQuotaPopover({ entries, selectedEngine = '', refreshing = false, error = false,
  alwaysVisible = false, inline = false, collectedAt, onRefresh, selectedProvider, onShowAll }: {
  entries: QuotaResult[]; selectedEngine?: string; refreshing?: boolean; error?: boolean
  alwaysVisible?: boolean; inline?: boolean; collectedAt?: number; onRefresh?: () => void
  selectedProvider?: string; onShowAll?: (all: boolean) => void
}) {
  const { t, locale } = useI18n()
  const [open, setOpen] = useState(false)
  const [now, setNow] = useState(Date.now)
  const [all, setAll] = useState(false)
  const [position, setPosition] = useState<CSSProperties>()
  const ref = useRef<HTMLSpanElement>(null)
  const uid = useId()
  const selected = entries.find(entry => selectedProvider
    ? entry.provider_id === selectedProvider && (!selectedEngine || entry.engine_id === selectedEngine)
    : !entry.provider_id && entry.engine_id === selectedEngine)
  const focused = selected || ((!onShowAll || (!selectedEngine && !selectedProvider)) && entries.length === 1 ? entries[0] : undefined)
  const visible = all || (!focused && !onShowAll) ? entries : focused ? [focused] : []
  const showCountdown = (inline || open) && visible.some(entry => entry.quota)
  useEffect(() => {
    if (!showCountdown) return
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), 15_000)
    return () => window.clearInterval(timer)
  }, [showCountdown])
  const changeTab = (value: boolean) => { setAll(value); onShowAll?.(value) }
  const primaryRemaining = selected?.quota?.primary?.remaining_percent
  const triggerRemaining = primaryRemaining === undefined ? undefined : Math.round(primaryRemaining)
  const triggerBalance = balanceSummary(selected?.quota?.credits)
  const tabbed = Boolean(onShowAll) || (Boolean(focused) && entries.length > 1)
  const tabs = tabbed ? [
    { key: 'focused', all: false, label: focused?.name || (onShowAll
      ? t(selectedProvider ? 'chatInput.quotaShort' : 'chatInput.quotaDefault')
      : focused ? engineLabel(focused.engine_id, t) : t('chatInput.quotaShort')) },
    { key: 'all', all: true, label: t('chatInput.quotaAll') },
  ] : []
  const moveTab = (event: ReactKeyboardEvent<HTMLButtonElement>, index: number) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
    event.preventDefault()
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
      : (index + (event.key === 'ArrowLeft' ? tabs.length - 1 : 1)) % tabs.length
    changeTab(tabs[next].all)
    ref.current?.querySelector<HTMLButtonElement>(`[data-quota-tab="${tabs[next].key}"]`)?.focus()
  }
  const label = triggerRemaining === undefined
    ? triggerBalance === undefined
      ? t('chatInput.quotaShort')
      : t('chatInput.quotaCredits', {balance: triggerBalance})
    : t('chatInput.quotaCompact', {remaining: triggerRemaining})
  // 按钮只有图标加数值：百分比优先，其次为取整余额，两者都没有时只留图标。
  const triggerValue = triggerRemaining === undefined ? triggerBalance : `${triggerRemaining}%`
  useEffect(() => { setAll(false); onShowAll?.(false) }, [selectedEngine, selectedProvider, onShowAll])
  useLayoutEffect(() => {
    if (!open) return
    const update = () => {
      const rect = ref.current?.getBoundingClientRect()
      if (!rect) return
      const viewport = window.visualViewport
      const viewportLeft = viewport?.offsetLeft ?? 0
      const viewportTop = viewport?.offsetTop ?? 0
      const viewportWidth = viewport?.width ?? window.innerWidth
      const viewportHeight = viewport?.height ?? window.innerHeight
      const viewportBottom = viewportTop + viewportHeight
      const width = Math.min(320, Math.max(0, viewportWidth - 32))
      const belowTop = Math.max(viewportTop + 48, rect.bottom + 8)
      const aboveBottom = Math.min(viewportBottom - 16, rect.top - 8)
      const spaceBelow = viewportBottom - 16 - belowTop
      const spaceAbove = aboveBottom - viewportTop - 16
      const below = spaceBelow > spaceAbove
      setPosition({
        left: Math.max(viewportLeft + 16, Math.min(rect.left, viewportLeft + viewportWidth - width - 16)),
        width,
        maxHeight: Math.min(420, Math.max(0, below ? spaceBelow : spaceAbove)),
        ...(below
          ? { top: belowTop }
          : { bottom: window.innerHeight - aboveBottom }),
      })
    }
    const outside = (event: MouseEvent) => { if (!ref.current?.contains(event.target as Node)) setOpen(false) }
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') { setOpen(false); ref.current?.querySelector('button')?.focus() } }
    update()
    document.addEventListener('click', outside, true)
    document.addEventListener('keydown', key)
    window.addEventListener('resize', update)
    window.visualViewport?.addEventListener('resize', update)
    window.visualViewport?.addEventListener('scroll', update)
    return () => {
      document.removeEventListener('click', outside, true)
      document.removeEventListener('keydown', key)
      window.removeEventListener('resize', update)
      window.visualViewport?.removeEventListener('resize', update)
      window.visualViewport?.removeEventListener('scroll', update)
    }
  }, [open])
  if (!alwaysVisible && !entries.length) return null
  const collectedDate = collectedAt === undefined ? null : new Date(collectedAt * 1000)
  const resetCountdown = (reset?: number | null) => {
    if (!reset || !Number.isFinite(reset) || reset * 1000 <= now) return null
    const minutes = Math.floor((reset * 1000 - now) / 60_000)
    const units = [
      [Math.floor(minutes / 1440), 'datetime.day'],
      [Math.floor(minutes / 60) % 24, 'datetime.hour'],
      [minutes % 60, 'datetime.minute'],
    ] as const
    const duration = units.filter(([value]) => value > 0).map(([value, unit]) => `${value}${t(unit)}`).join(' ')
    return <span className="engine-quota-reset" title={t('chatInput.quotaReset', {reset: new Date(reset * 1000).toLocaleString(locale)})}>
      {duration ? t('chatInput.quotaResetsIn', {duration}) : t('chatInput.quotaResetsSoon')}
    </span>
  }
  const windowLabel = (window: EngineQuotaWindow) => window.label
    || (window.kind === 'weekly' || window.window_duration_mins === 10080 ? t('chatInput.quotaWeekly')
      : window.kind === 'five-hour' || window.window_duration_mins === 300 ? t('chatInput.quotaFiveHour')
        : window.window_duration_mins ? t('chatInput.quotaMinutes', {minutes: window.window_duration_mins})
          : window.kind || t('chatInput.quotaTitle'))
  const failureText = (entry: QuotaResult) => {
    if (entry.status === 'unauthenticated') return t('chatInput.quotaLogin')
    switch (entry.reason) {
      case 'timeout': return t('chatInput.quotaTimeout')
      case 'command_failed': return t('chatInput.quotaCommandFailed')
      case 'invalid_report': return t('chatInput.quotaInvalidReport')
      default: return t('chatInput.quotaUnavailable')
    }
  }
  // The percentage sits beside the bar it describes rather than above it, so the
  // label row carries only the window name and its reset countdown.
  const windowRow = (window: EngineQuotaWindow, index: number) => <span className="engine-quota-window" key={index}>
    <span className="engine-quota-window-info">
      <span>{windowLabel(window)}</span>
      {resetCountdown(window.resets_at)}
    </span>
    <span className="engine-quota-meter-row">
      <span className="engine-quota-meter" role="progressbar" aria-label={windowLabel(window)}
        aria-valuemin={0} aria-valuemax={100} aria-valuenow={window.remaining_percent}>
        <i style={{width: `${Math.min(100, Math.max(0, window.remaining_percent))}%`}} />
      </span>
      <strong>{Math.round(window.remaining_percent)}%</strong>
    </span>
  </span>
  const heading = <span className="chat-input-quota-heading">
    {collectedDate && Number.isFinite(collectedDate.getTime()) && <time className="engine-quota-updated" dateTime={collectedDate.toISOString()}
      title={t('chatInput.quotaLastRefresh', {time: collectedDate.toLocaleString(locale)})}>
      {t('chatInput.quotaLastRefresh', {time: collectedDate.toLocaleTimeString(locale, {hour: 'numeric', minute: '2-digit'})})}
    </time>}
    {onRefresh && <button type="button" className="chat-input-quota-refresh" data-quota-refresh="" disabled={refreshing}
      aria-label={t('common.refresh')} title={t('common.refresh')} onClick={onRefresh}>
      {refreshing ? <span className="task-status-spinner" aria-hidden="true" /> : <Icon name="refresh" size={14} />}
    </button>}
  </span>
  const cards = <span className="engine-quota-cards" id={`${uid}-panel`} {...(tabbed ? { role: 'tabpanel', 'aria-labelledby': `${uid}-${all ? 'all' : 'focused'}` } : {})}>
    {error && <span className="engine-quota-status" role="status">{t('chatInput.quotaUnavailable')}</span>}
    {!visible.length && (refreshing || !error) && <span className="engine-quota-status" role="status">{refreshing
      ? <><span className="task-status-spinner" />{t('chatInput.quotaLoading')}</> : t('chatInput.quotaEmpty')}</span>}
    {visible.map(entry => {
      const updated = entry.collected_at ? new Date(entry.collected_at * 1000) : null
      const credits = entry.quota?.credits
      const rawBalance = credits?.balance
      const numericBalance = Number(rawBalance)
      const balance = rawBalance?.trim() && Number.isFinite(numericBalance)
        ? numericBalance.toFixed(2) : rawBalance
      const title = entry.name || engineLabel(entry.engine_id, t)
      return <span className={`engine-quota-card${inline ? ' engine-quota-card--inline' : ''}`} data-quota-engine={entry.engine_id} key={entry.provider_id || entry.engine_id}>
        {(!inline || updated) && <span className="engine-quota-card-heading">{!inline && <EngineAvatar id={entry.engine_id} />}
          {!inline && <strong>{title}</strong>}
          {/* The refresh time belongs on the engine's own line: on its own line it
              read as a separate block and pushed the quota rows down. */}
          {updated && all && <time className="engine-quota-updated" dateTime={updated.toISOString()}>
            {t('chatInput.quotaLastRefresh', {time: updated.toLocaleTimeString(locale, {hour: 'numeric', minute: '2-digit'})})}
          </time>}</span>}
        {(entry.status !== 'ok' || !entry.quota) && <span className="engine-quota-status">{failureText(entry)}</span>}
        {entry.quota && <>
          {entry.quota.limit_name && entry.quota.limit_name !== title && <span className="engine-quota-limit-name">{entry.quota.limit_name}</span>}
          {(entry.quota.groups?.length ? entry.quota.groups : [{name: '', windows: [
            entry.quota.primary, entry.quota.secondary,
          ].filter((window): window is EngineQuotaWindow => Boolean(window))}]).map((group, index) => <span className="chat-input-quota-group" key={index}>
            {group.name && <strong>{group.name}</strong>}{group.windows.map(windowRow)}
          </span>)}
          {credits && <span className="engine-quota-balance">{credits.unlimited ? t('chatInput.quotaCreditsUnlimited')
            : t('chatInput.quotaCredits', {balance: [balance, credits.unit].filter(Boolean).join(' ')})}</span>}
          {entry.quota.individual_limit && <span className="engine-quota-balance">{resetCountdown(entry.quota.individual_limit.resets_at)}
            {t('chatInput.quotaIndividual', {
            used: entry.quota.individual_limit.used, limit: entry.quota.individual_limit.limit,
            remaining: Math.round(entry.quota.individual_limit.remaining_percent),
          })}</span>}
        </>}
      </span>
    })}
  </span>
  if (inline) return <span className="provider-settings-account-quota">
    {heading}
    {cards}
  </span>
  return <span ref={ref} className={`chat-input-context chat-input-quota${open ? ' is-tip-open' : ''}`}
    aria-label={label} onClick={event => { if (event.target === event.currentTarget) setOpen(value => !value) }}>
    <button className="engine-quota-trigger" type="button" aria-label={label} aria-expanded={open}
      onClick={() => setOpen(value => !value)}>
      <Icon name="circle-dollar-sign" size={14} />
      {triggerValue !== undefined && <span>{triggerValue}</span>}
    </button>
    <span className="chat-input-quota-tip engine-quota-panel" style={position} role="dialog" aria-label={t('chatInput.quotaTitle')}
      hidden={!open} onClick={event => event.stopPropagation()}>
      <span className="engine-quota-top-row">
        {tabbed && <span className="engine-quota-tabs" role="tablist" aria-label={t('chatInput.quotaTitle')}>
          {tabs.map((tab, index) => <button key={tab.key} id={`${uid}-${tab.key}`} type="button" role="tab" title={tab.label}
            aria-selected={all === tab.all} aria-controls={`${uid}-panel`} tabIndex={all === tab.all ? 0 : -1}
            data-quota-tab={tab.key} {...(tab.all ? { 'data-quota-all': '' } : {})}
            onClick={() => changeTab(tab.all)} onKeyDown={event => moveTab(event, index)}>{tab.label}</button>)}
        </span>}
        <span className="engine-quota-meta">
          {heading}
        </span>
      </span>
      {cards}
    </span>
  </span>
}
