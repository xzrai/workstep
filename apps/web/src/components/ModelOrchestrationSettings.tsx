import { publishOrchestration } from '../hooks/useOrchestrationConfig'
import { useEffect, useRef, useState, type PointerEvent } from 'react'
import { useI18n } from '../i18n'
import Button from './Button'
import { createPortal } from 'react-dom'
import ResponsivePopover from './ResponsivePopover'
import Select from './Select'
import { randomUuid } from '../utils/uuid'
import Input from './Input'
import Icon from './Icon'
import EngineAvatar from './EngineAvatar'
import { engineApi } from '../api/client'
import { ApiError } from '../api/transport'
import { engineLabel } from '../engineMeta'
import type { EngineInfo, QuotaResult } from '../api/engine'
import {
  modelOrchestrationApi,
  type ChainThresholds,
  type OrchestrationEngineEntry,
  type OrchestrationConfig,
  type OrchestrationProviderEntry,
  type OrchestrationProviderOption,
} from '../api/modelOrchestration'
import './ModelOrchestrationSettings.css'

const guideIllustration = new URL('./orchestration-welcome.webp', import.meta.url).href

const key = (engine: string, provider: string) => JSON.stringify([engine, provider])
const usable = (engine: EngineInfo) => engine.installed && engine.enabled !== false
  && (engine.id === 'pydantic_ai' || (engine.verified && engine.supports_coordinator))
const percentage = (row?: QuotaResult) => {
  const quota = row?.quota
  return [quota?.primary, quota?.secondary, quota?.individual_limit]
    .filter(window => window != null).sort((a, b) => a.remaining_percent - b.remaining_percent)[0]
}

function belowLimit(row: QuotaResult | undefined, limits: ChainThresholds, threshold: number) {
  const window = percentage(row)
  if (window) return window.remaining_percent <= 0 || window.remaining_percent < Math.max(threshold, limits.window)
  const credits = row?.quota?.credits
  if (!credits || credits.unlimited) return false
  if (credits.has_credits === false) return true
  if (credits.balance == null || !String(credits.balance).trim()) return false
  const currency = /^(¥|￥|\$|€|£|CNY|RMB|USD|EUR|GBP|元)$/i.test(credits.unit?.trim() ?? '')
  const amount = Number(credits.balance)
  return amount <= 0 || amount < (currency ? limits.balance : limits.credits)
}

function Quota({ row }: { row?: QuotaResult }) {
  const { t } = useI18n()
  const window = percentage(row)
  const credits = row?.quota?.credits
  if (row?.status === 'unauthenticated') return <span className="orch-invalid">{t('modelOrchestration.authFailed')}</span>
  if (window) {
    const value = Math.round(window.remaining_percent)
    const time = window.resets_at && new Date(window.resets_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    return <>
      <meter min={0} max={100} low={10} high={50} optimum={100} value={value} />
      <span>{value}%{time ? ' · ' + t('modelOrchestration.resetAt', { time }) : ''}</span>
    </>
  }
  if (credits?.unlimited) return <span>{t('modelOrchestration.unlimited')}</span>
  if (credits?.balance != null) return <span>{credits.balance} {credits.unit}</span>
  return <span>{t('modelOrchestration.quotaUnknown')}</span>
}

function Switch({ label, on, change, disabled }: {
  label: string; on: boolean; change: () => void; disabled?: boolean
}) {
  return <button type="button" role="switch" className="settings-switch" aria-label={label}
    aria-checked={on} onClick={change} disabled={disabled}><span className="settings-switch-thumb" /></button>
}

function move<T>(items: T[], from: number, to: number) {
  if (from !== to && to >= 0 && to < items.length) items.splice(to, 0, items.splice(from, 1)[0])
}

type Account = { initial?: string[]; option?: OrchestrationProviderOption; models: string[]; missing: boolean }
type Position = { engine: number; provider?: number }

function legacyModels(p: OrchestrationProviderEntry) {
  return [p.model, p.plan_model, p.fast_model].filter((m): m is string => Boolean(m))
}

function checked(p: OrchestrationProviderEntry, account?: Account) {
  if (p.models) return p.models
  const legacy = legacyModels(p)
  return legacy.length ? [...new Set(legacy)] : account?.initial ?? []
}

function ModelPicker({ options, anchor, close, confirm }: {
  options: string[]
  anchor: DOMRect
  close: () => void
  confirm: (models: string[]) => void
}) {
  const { t } = useI18n()
  const [search, setSearch] = useState('')
  const [pending, setPending] = useState<string[]>([])
  const filtered = options.filter(item => item.toLowerCase().includes(search.trim().toLowerCase()))
  const left = Math.max(8, Math.min(anchor.left, window.innerWidth - 344))
  const top = Math.max(8, Math.min(anchor.bottom + 4, window.innerHeight - 388))
  useEffect(() => {
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') close() }
    document.addEventListener('keydown', escape)
    return () => document.removeEventListener('keydown', escape)
  }, [close])
  return createPortal(
    <ResponsivePopover title={t('modelOrchestration.addModel')} onClose={close}
      className="orch-popover" style={{ left, top }}>
      <div className="orch-picker">
        <Input autoFocus type="search" value={search} aria-label={t('providerSettings.modelsSearchPlaceholder')} placeholder={t('providerSettings.modelsSearchPlaceholder')}
          onInput={event => setSearch(event.currentTarget.value)} />
        <div className="orch-choices">
          {filtered.map(model => <label key={model}>
            <input type="checkbox" checked={pending.includes(model)} onChange={event => {
              setPending(event.target.checked ? [...pending, model] : pending.filter(m => m !== model))
            }} />{model}
          </label>)}
          {!filtered.length && <span>{t('skins.noOptions')}</span>}
        </div>
        <div className="orch-picker-actions">
          <Button onClick={close}>{t('common.cancel')}</Button>
          <Button className="orch-confirm" variant="primary" disabled={!pending.length}
            onClick={() => confirm(pending)}>{t('common.confirm')}{pending.length ? ' (' + pending.length + ')' : ''}</Button>
        </div>
      </div>
    </ResponsivePopover>, document.body)
}

function ChainTitle({ name, rename, remove }: {
  name: string
  rename?: (value: string) => void
  remove?: () => void
}) {
  const { t } = useI18n()
  const [draft, setDraft] = useState<string>()
  const finish = () => {
    if (draft?.trim() && draft.trim() !== name) rename?.(draft.trim())
    setDraft(undefined)
  }
  return <div className="orch-chain-title">
    {draft === undefined ? <>
      <h2 title={name}>{name}</h2>
      {rename && <Button type="button" variant="icon" className="orch-rename"
        aria-label={t('common.rename')} title={t('common.rename')} onClick={() => setDraft(name)}>
        <Icon name="pencil" size={16} />
      </Button>}
    </> : <Input autoFocus value={draft} maxLength={64} aria-label={t('common.rename')}
      onFocus={event => event.currentTarget.select()} onInput={event => setDraft(event.currentTarget.value)}
      onBlur={finish} onKeyDown={event => {
        if (event.nativeEvent.isComposing) return
        if (event.key === 'Enter') { event.preventDefault(); finish() }
        if (event.key === 'Escape') { event.stopPropagation(); setDraft(undefined) }
      }} />}
    {remove && <Button type="button" variant="icon" className="orch-delete"
      aria-label={t('modelOrchestration.deleteChain')} title={t('modelOrchestration.deleteChain')} onClick={remove}>
      <Icon name="trash" size={16} />
    </Button>}
  </div>
}

function ModelChoices({ account, provider, disabled, change }: {
  account?: Account
  provider: OrchestrationProviderEntry
  disabled: boolean
  change: (models: string[], model?: string) => void
}) {
  const { t } = useI18n()
  const [anchor, setAnchor] = useState<DOMRect>()
  const trigger = useRef<HTMLButtonElement>(null)
  const close = () => { setAnchor(undefined); trigger.current?.focus() }
  const selected = checked(provider, account)
  const remaining = account?.models.filter(m => !selected.includes(m)) ?? []
  return <div className="orch-models">
    {selected.map(model => (
      <div key={model} className="orch-selected">
        <button type="button" className="orch-prefer" disabled={disabled}
          aria-pressed={provider.model === model} title={t('modelOrchestration.providerDefault') + ' · ' + model}
          aria-label={t('modelOrchestration.providerDefault') + ' ' + model}
          onClick={() => change(selected, provider.model === model ? undefined : model)}>
          {provider.model === model && <Icon name="bookmark" size={14} />}<span>{model}</span>
        </button>
        <button type="button" className="orch-remove-model" disabled={disabled}
          aria-label={t('common.delete') + ' ' + model} onClick={() =>
            change(selected.filter(m => m !== model), provider.model === model ? undefined : provider.model)}>
          <Icon name="x" size={14} />
        </button>
      </div>
    ))}
    {!!remaining.length && <Button ref={trigger} type="button" className="orch-add-model"
      disabled={disabled} aria-expanded={!!anchor} aria-haspopup="dialog"
      onClick={event => setAnchor(event.currentTarget.getBoundingClientRect())}>
      <Icon name="plus" size={16} />{t('modelOrchestration.addModel')}
    </Button>}
    {!account?.models.length && <span>{t('modelOrchestration.noModels')}</span>}
    {anchor && !disabled && <ModelPicker options={remaining} anchor={anchor} close={close}
      confirm={models => { change([...selected, ...models], provider.model); close() }} />}
  </div>
}

export default function ModelOrchestrationSettings() {
  const { t } = useI18n()
  const [config, setConfig] = useState<OrchestrationConfig>()
  const [engines, setEngines] = useState<EngineInfo[]>([])
  const [accounts, setAccounts] = useState<Record<string, Account>>({})
  const [quotas, setQuotas] = useState<QuotaResult[]>([])
  const [saving, setSaving] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [error, setError] = useState('')
  const drag = useRef<Position | null>(null)

  useEffect(() => {
    let active = true
    async function load() {
      const [next, list] = await Promise.all([modelOrchestrationApi.getConfig(), engineApi.list()])
      if (!active) return
      const available = list.engines.filter(usable)
      const options = new Map(await Promise.all(available.map(async engine => {
        const result = await modelOrchestrationApi.providerOptions(engine.id).catch(() => null)
        return [engine.id, result?.options] as const
      })))
      if (!active) return
      const catalog: Record<string, Account> = {}
      const requests: Array<() => Promise<void>> = []
      function populate(entries: OrchestrationEngineEntry[]) {
        for (const e of available) {
          if (!entries.some(group => group.engine_id === e.id)) {
            entries.push({ engine_id: e.id, enabled: false, providers: [] })
          }
        }
        for (const group of entries) {
          const id = group.engine_id
          const engine = available.find(item => item.id === id)
          const choices = options.get(id)
          const providers = group.providers
          for (const item of choices ?? []) {
            if (!providers.some(p => p.provider_id === item.provider_id)) {
              providers.push({ provider_id: item.provider_id, enabled: false, quota_threshold: 0 })
            }
          }
          if (!providers.length && engine) providers.push({ provider_id: '', enabled: false, quota_threshold: 0 })
          for (const account of providers) {
            const provider = account.provider_id
            const accountKey = key(id, provider)
            const previous = account.models ?? legacyModels(account)
            if (catalog[accountKey]) {
              const cached = catalog[accountKey]
              cached.models = [...new Set([...cached.models, ...previous])]
              continue
            }
            const option = choices?.find(item => item.provider_id === provider)
            const missing = Boolean(provider && choices && !option)
            const record = catalog[accountKey] = { option, missing, models: [...new Set(previous)] }
            if (!engine || missing) continue
            requests.push(async () => {
              const result = await engineApi.models(id, provider, false, '', !provider).catch(() => null)
              if (!active) return
              const ids = result?.models?.map(item => item.id).filter(Boolean) ?? []
              const models = [...new Set([...ids, ...record.models])]
              const first = [result?.default_model, engine.default_model, result?.models?.find(m => m.is_default)?.id]
                .find(m => m && ids.includes(m)) ?? ids[0]
              setAccounts(current => ({ ...current, [accountKey]: { ...record, models, initial: first ? [first] : [] } }))
            })
          }
        }
        entries.sort((a, b) => Number(b.enabled) - Number(a.enabled))
      }
      const draft = structuredClone(next)
      populate(draft.entries)
      draft.chains?.forEach(chain => populate(chain.entries))
      setEngines(available)
      setAccounts(catalog)
      setConfig(draft)
      void engineApi.quotas('', false, { all: true }).then(result => {
        if (active) setQuotas(result.engines)
      }).catch(() => undefined)
      await Promise.all(Array.from({ length: 3 }, async () => {
        while (active && requests.length) await requests.shift()?.()
      }))
    }
    void load().catch(reason => { if (active) setError(String(reason.message || reason)) })
    return () => { active = false }
  }, [])

  if (!config) return <div className="settings-state">{error || t('common.loading')}</div>
  const limits = config.thresholds ?? { window: 0, credits: 0, balance: 0 }
  const update = (change: (draft: OrchestrationConfig) => void) => {
    const draft = structuredClone(config)
    change(draft)
    setConfig(draft)
    setDirty(true)
    setError('')
  }
  const serialize = (entries: OrchestrationEngineEntry[]) => entries.map(group => ({
    ...group, providers: group.providers.map(p => {
      const models = checked(p, accounts[key(group.engine_id, p.provider_id)])
      return models.length || p.models ? { ...p, models } : p
    }),
  }))
  const save = async () => {
    setSaving(true)
    setError('')
    try {
      const saved = await modelOrchestrationApi.saveConfig({
        entries: serialize(config.entries),
        chains: config.chains?.map(chain => ({ ...chain, entries: serialize(chain.entries) })),
        thresholds: limits, enabled_default: config.enabled_default, expected_revision: config.revision,
      })
      publishOrchestration(saved)
      setConfig(saved)
      setDirty(false)
    } catch (err) {
      setError(err instanceof ApiError && err.status === 409
        ? t('modelOrchestration.conflict')
        : err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }
  const renderChain = (chain: { entries: OrchestrationEngineEntry[] }, index: number) => {
    const named = config.chains?.[index - 1]
    const edit = (change: (target: { entries: OrchestrationEngineEntry[] }) => void) =>
      update(d => change(index ? d.chains![index - 1] : d))
    const reorder = ({ engine, provider }: Position, to: number) => edit(draft => {
      if (provider === undefined) {
        if (draft.entries[engine].enabled === draft.entries[to]?.enabled) move(draft.entries, engine, to)
      }
      else move(draft.entries[engine].providers, provider, to)
    })
    const handle = (at: Position, name: string) => (
      <button type="button" className="orch-drag" aria-label={name}
        onKeyDown={event => {
          if (!['ArrowUp', 'ArrowDown'].includes(event.key)) return
          event.preventDefault()
          reorder(at, (at.provider ?? at.engine) + (event.key === 'ArrowUp' ? -1 : 1))
        }}
        onPointerDown={event => {
          drag.current = at
          event.currentTarget.setPointerCapture(event.pointerId)
        }}
        onPointerCancel={() => { drag.current = null }}
        onPointerUp={(event: PointerEvent) => {
          const src = drag.current
          drag.current = null
          if (!src) return
          const target = document.elementFromPoint(event.clientX, event.clientY)
          const group = target?.closest<HTMLElement>('[data-orch-engine]')
          if (!group || group.closest('.orch-chain') !== event.currentTarget.closest('.orch-chain')) return
          const engine = Number(group.dataset.orchEngine)
          const provider = target?.closest<HTMLElement>('[data-orch-provider]')
          if (src.provider === undefined) reorder(src, engine)
          else if (engine === src.engine && provider) reorder(src, Number(provider.dataset.orchProvider))
        }}><Icon name="grip-vertical" size={16} /></button>
    )
    return (
      <div className="orch-chain" key={named?.id ?? 'primary'}>
        <ChainTitle name={named?.name ?? t('modelOrchestration.defaultChain')}
          rename={named ? value => update(d => { d.chains![index - 1].name = value }) : undefined}
          remove={named ? () => update(d => { d.chains!.splice(index - 1, 1) }) : undefined} />
        {!chain.entries.length && t('modelOrchestration.empty')}
        {chain.entries.map((group, engine) => {
          const id = group.engine_id
          const info = engines.find(item => item.id === id)
          const name = info?.name || engineLabel(id, t)
          const quota = (p: OrchestrationProviderEntry) => quotas.find(row =>
            (row.provider_id || '') === p.provider_id && row.engine_id === id)
            ?? (p.provider_id ? quotas.find(row => row.provider_id === p.provider_id) : undefined)
          const enabled = group.providers.filter(p => p.enabled)
          const low = (p: OrchestrationProviderEntry) => belowLimit(quota(p), limits, p.quota_threshold)
          const usableProviders = enabled.filter(p => info && !accounts[key(id, p.provider_id)]?.missing
            && p.models?.length !== 0 && quota(p)?.status !== 'unauthenticated' && !low(p))
          const choices = [...new Set(group.providers.flatMap(p => checked(p, accounts[key(id, p.provider_id)])))]
          const best = Math.max(...usableProviders.map(p => percentage(quota(p))?.remaining_percent ?? -1))
          return (
            <div className={group.enabled ? 'orch-engine' : 'orch-engine orch-off'} key={id} data-orch-engine={engine}>
              <div className="orch-engine-head">
                {handle({ engine }, name)}
                <EngineAvatar id={id} icon={info?.icon} />
                <div className="orch-engine-info">
                  <h3 title={name}>{name}</h3>
                  <span className="orch-meta">{t('modelOrchestration.providerCount', { active: enabled.length, total: group.providers.length })}
                    {!usableProviders.length && ' · ' + t('modelOrchestration.noneAvailable')}
                    {best >= 0 && ' · ' + t('modelOrchestration.best', { percent: Math.round(best) })}</span>
                </div>
                <Select className="orch-default-model" title={t('modelOrchestration.engineDefault')}
                  aria-label={name + ' ' + t('modelOrchestration.engineDefault')}
                  disabled={!group.enabled || !choices.length} value={group.default_model ?? ''}
                  onChange={event => edit(d => { d.entries[engine].default_model = event.target.value || undefined })}>
                  <option value="">{t('modelOrchestration.follow')}</option>
                  {choices.map(model => <option key={model} value={model}>{model}</option>)}
                </Select>
                {!info && <span className="orch-invalid">{t('modelOrchestration.invalidEngine')}</span>}
                <Switch label={name} on={group.enabled} change={() => edit(d => {
                  d.entries[engine].enabled = !group.enabled
                  if (group.enabled) move(d.entries, engine, d.entries.length - 1)
                  else d.entries.sort((a, b) => Number(b.enabled) - Number(a.enabled))
                })} />
              </div>
              <div className="orch-providers">
                {group.providers.map((p, provider) => {
                  const account = accounts[key(id, p.provider_id)]
                  const label = account?.option?.name || p.provider_id || t('modelOrchestration.defaultAccount')
                  return (
                    <div className={p.enabled ? 'orch-provider' : 'orch-provider orch-off'} key={p.provider_id} data-orch-provider={provider}>
                      <div className="orch-account-row">
                        {handle({ engine, provider }, label)}
                        <span className="orch-kind">{t(account?.option?.kind === 'api' ? 'modelOrchestration.kindApi' : 'modelOrchestration.kindAccount')}</span>
                        <span className="orch-name" title={label}>{label}</span>
                        <span className="orch-quota">
                          {account?.missing ? <span className="orch-invalid">{t('modelOrchestration.invalidProvider')}</span> : <>
                            <Quota row={quota(p)} />
                            {p.enabled && low(p) && <span className="orch-invalid">{t('modelOrchestration.quotaLow')}</span>}
                            {p.enabled && p.models?.length === 0 && <span>{t('modelOrchestration.unchecked')}</span>}
                            {p.quota_threshold > limits.window && <span>{t('modelOrchestration.threshold')} {p.quota_threshold}%</span>}
                          </>}
                        </span>
                        <Switch label={label} on={p.enabled} disabled={!group.enabled} change={() => edit(d => {
                          d.entries[engine].providers[provider].enabled = !p.enabled
                        })} />
                      </div>
                      <ModelChoices account={account} provider={p}
                        disabled={!group.enabled || !p.enabled || !!account?.missing || !info}
                        change={(models, model) => edit(d => {
                          const entry = d.entries[engine]
                          Object.assign(entry.providers[provider], { models, model })
                          const current = entry.default_model
                          if (current && !entry.providers.some(item => checked(item, accounts[key(id, item.provider_id)]).includes(current))) {
                            entry.default_model = undefined
                          }
                        })} />
                    </div>
                  )
                })}
              </div>
            </div>
          )
        })}
      </div>
    )
  }
  return (
    <fieldset className="orch-settings" disabled={saving}>
      <section className="orch-guide">
        <div>
          <h2>{t('modelOrchestration.guideTitle')}</h2>
          <p>{t('modelOrchestration.guideDescription')}</p>
        </div>
        <img src={guideIllustration} alt="" width={1200} height={800} />
      </section>
      <div className="orch-default-row">
        <Switch label={t('modelOrchestration.enabledDefault')} on={config.enabled_default}
          change={() => update(d => { d.enabled_default = !d.enabled_default })} />
        <span>{t('modelOrchestration.enabledDefault')}</span>
        <Button type="button" className="orch-add" onClick={() => update(d => {
          const chains = d.chains ??= []
          let n = chains.length + 2
          while (chains.some(item => item.name === t('modelOrchestration.chainName', { n }))) n++
          chains.push({ id: randomUuid(), name: t('modelOrchestration.chainName', { n }), entries: structuredClone(d.entries) })
        })}><Icon name="plus" size={16} />{t('modelOrchestration.addChain')}</Button>
      </div>
      <div className="orch-grid">
        {[config, ...config.chains ?? []].map(renderChain)}
      </div>
      <div className="orch-actions">
        {(['window', 'credits', 'balance'] as const).map(field => (
          <label key={field}>{t(`modelOrchestration.${field}`)}
            <Input type="number" min={0} max={field === 'window' ? 100 : undefined} step={field === 'window' ? 1 : 0.01}
              value={limits[field]} onChange={event => {
                const n = Math.max(0, Number(event.target.value))
                update(d => {
                  d.thresholds = { ...limits, [field]: field === 'window' ? Math.min(100, Math.round(n)) : n }
                  if (field === 'window') [d, ...d.chains ?? []].flatMap(chain => chain.entries).forEach(group => group.providers.forEach(p => { p.quota_threshold = 0 }))
                })
              }} />
          </label>
        ))}
        <Button variant="primary" disabled={!dirty || saving || config.chains?.some(chain => !chain.name.trim())} onClick={save}>{t('common.save')}</Button>
        {error && <span role="alert" className="orch-invalid">{error}</span>}
      </div>
    </fieldset>
  )
}
