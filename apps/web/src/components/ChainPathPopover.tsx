import { useEffect, useRef, useState } from 'react'
import Icon from './Icon'
import { useI18n } from '../i18n'
import { engineLabel } from '../engineMeta'
import type { ChainStep, OrchestrationTrace } from '../api/modelOrchestration'

export default function ChainPathPopover({ engine, model, trace }: {
  engine?: string
  model?: string
  trace: OrchestrationTrace
}) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLSpanElement>(null)
  const change = trace.switch
  const entries: ChainStep[] = trace.path?.length ? trace.path : [
    ...(change?.from_engine ? [{
      engine_id: change.from_engine, provider_id: change.from_provider || '', reason: change.reason || 'chain',
    }] : []),
    { engine_id: engine || change?.to_engine || '', provider_id: change?.to_provider || '', reason: 'selected' },
  ]
  const reasons: Record<string, string> = {
    quota: t('modelOrchestration.quotaLow'),
    exhausted: t('modelOrchestration.quotaLow'),
    auth: t('modelOrchestration.authFailed'),
    rate_limit: t('modelOrchestration.rateLimited'),
    disabled: t('modelOrchestration.disabled'),
    missing: t('modelOrchestration.invalidProvider'),
    unavailable: t('modelOrchestration.invalidEngine'),
    selected: t('modelOrchestration.chainPathCurrent'),
  }

  useEffect(() => {
    if (!open) return
    const outside = (event: MouseEvent) => {
      if (!ref.current?.contains(event.target as Node)) setOpen(false)
    }
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false) }
    document.addEventListener('click', outside, true)
    document.addEventListener('keydown', key)
    return () => {
      document.removeEventListener('click', outside, true)
      document.removeEventListener('keydown', key)
    }
  }, [open])


  return (
    <span ref={ref} className="message-response-orchestration">
      <button
        type="button"
        className="chat-message-action message-response-orchestration-badge"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        aria-label={t('modelOrchestration.badgeTitle')}
        title={t('modelOrchestration.badgeTitle')}
      >
        <Icon name="circle-dollar-sign" size={14} />
      </button>
      {open && (
        <div className="message-response-chain-popover" role="dialog" aria-label={t('modelOrchestration.chainPathTitle')}>
          <div className="message-response-chain-popover-title">{t('modelOrchestration.chainPathTitle')}{model && ` · ${model}`}</div>
          <ol className="message-response-chain-popover-list">
            {entries.map((entry, index) => (
              <li key={index} className={`message-response-chain-popover-item${entry.reason === 'selected' ? ' is-current' : ''}`}>
                <span className="message-response-chain-popover-index">{index + 1}</span>
                <span className="message-response-chain-popover-engine">{engineLabel(entry.engine_id, t)}</span>
                <span className="message-response-chain-popover-providers" title={entry.provider_id}>
                  {entry.provider_id || t('modelOrchestration.defaultAccount')}
                </span>
                {reasons[entry.reason] && <span className="message-response-chain-popover-tag">{reasons[entry.reason]}</span>}
              </li>
            ))}
          </ol>
        </div>
      )}
    </span>
  )
}