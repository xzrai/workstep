import SettingsHelpButton from '../components/SettingsHelpButton'
import { useEffect, useMemo, useState } from 'react'
import Button from '../components/Button'
import Input from '../components/Input'
import Select from '../components/Select'
import Textarea from '../components/Textarea'
import {
  invalidateEngineModels,
  systemSettingsApi,
  type ModelSetting,
  type ModelSettings,
  type ModelType,
} from '../api/client'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { engineLabel } from '../engineMeta'
import ModelOrchestrationSettings from '../components/ModelOrchestrationSettings'
import '../components/ProjectSharingTabs.css'
import './ModelPricingSettings.css'

interface CatalogModel {
  sourceType: 'provider' | 'engine' | 'custom'
  sourceId: string | null
  group: string
  model: string
  description: string
}

const priceKey = (row: Pick<CatalogModel, 'sourceType' | 'sourceId' | 'model'>) =>
  `${row.sourceType}\u0000${row.sourceId || ''}\u0000${row.model}`

const keyFromSetting = (item: Pick<ModelSetting, 'provider_id' | 'engine_id' | 'model'>) => priceKey({
  sourceType: item.provider_id ? 'provider' : item.engine_id ? 'engine' : 'custom',
  sourceId: item.provider_id || item.engine_id,
  model: item.model,
})

const emptyPrice = (row: CatalogModel): ModelSetting => ({
  provider_id: row.sourceType === 'provider' ? row.sourceId : null,
  engine_id: row.sourceType === 'engine' ? row.sourceId : null,
  model: row.model,
  model_type: 'chat',
  supports_multimodal: false,
  input_price: 0,
  output_price: 0,
  cache_price: 0,
})

const MODEL_TYPES: Array<{ value: ModelType; label: 'settings.pricingTypeChat' | 'settings.pricingTypeReasoning' | 'settings.pricingTypeEmbedding' | 'settings.pricingTypeRerank' | 'settings.pricingTypeImage' | 'settings.pricingTypeAudio' }> = [
  { value: 'chat', label: 'settings.pricingTypeChat' },
  { value: 'reasoning', label: 'settings.pricingTypeReasoning' },
  { value: 'embedding', label: 'settings.pricingTypeEmbedding' },
  { value: 'rerank', label: 'settings.pricingTypeRerank' },
  { value: 'image', label: 'settings.pricingTypeImage' },
  { value: 'audio', label: 'settings.pricingTypeAudio' },
]

export default function ModelSettingsPage() {
  const { t } = useI18n()
  const [tab, setTab] = useState<'basic' | 'chain'>('basic')
  const [visited, setVisited] = useState(false)
  const [settings, setSettings] = useState<ModelSettings>({
    currency: 'USD',
    usd_to_cny_rate: 7.2,
    prices: [],
    providers: [],
    engines: [],
    standalone_models: [],
  })
  const [catalog, setCatalog] = useState<CatalogModel[]>([])
  const [enabledProviderIds, setEnabledProviderIds] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [filterQuery, setFilterQuery] = useState('')
  const [selectedKeys, setSelectedKeys] = useState<Set<string>>(new Set())
  const [bulkPrices, setBulkPrices] = useState({
    input_price: '0',
    output_price: '0',
    cache_price: '0',
  })

  useEffect(() => {
    let cancelled = false
    const load = async () => {
      setLoading(true)
      setError('')
      try {
        const pricing = await systemSettingsApi.modelSettings()
        const providerRows = pricing.providers.flatMap((provider) =>
          provider.models.map((model) => ({
            sourceType: 'provider' as const,
            sourceId: provider.id,
            group: provider.name,
            model: model.id,
            description: model.description ?? '',
          })),
        )
        const engineRows = pricing.engines.flatMap((engine) =>
          engine.models.map((model) => ({
            sourceType: 'engine' as const,
            sourceId: engine.id,
            group: engine.id,
            model: model.id,
            description: model.description ?? '',
          })),
        )
        if (cancelled) return
        setSettings(pricing)
        setEnabledProviderIds(new Set(pricing.providers.map((provider) => provider.id)))
        setCatalog([
          ...providerRows,
          ...engineRows,
        ])
      } catch (reason) {
        if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason))
      } finally {
        if (!cancelled) setLoading(false)
      }
    }
    void load()
    return () => { cancelled = true }
  }, [t])

  const rows = useMemo(() => {
    const byKey = new Map<string, CatalogModel>()
    for (const item of catalog) byKey.set(priceKey(item), item)
    for (const item of [...settings.prices, ...(settings.notes ?? [])]) {
      if (item.provider_id && !enabledProviderIds.has(item.provider_id)) continue
      const key = keyFromSetting(item)
      if (!byKey.has(key)) {
        byKey.set(key, {
          sourceType: item.provider_id ? 'provider' : item.engine_id ? 'engine' : 'custom',
          sourceId: item.provider_id || item.engine_id,
          group: settings.providers.find(provider => provider.id === item.provider_id)?.name
            || item.provider_id || item.engine_id || t('settings.pricingStandalone'),
          model: item.model,
          description: '',
        })
      }
    }
    return Array.from(byKey.values()).sort((a, b) =>
      a.group.localeCompare(b.group) || a.model.localeCompare(b.model)
    )
  }, [catalog, enabledProviderIds, settings.prices, settings.notes, settings.providers, t])

  const prices = useMemo(
    () => new Map(settings.prices.map((item) => [keyFromSetting(item), item])),
    [settings.prices],
  )
  const notes = useMemo(
    () => new Map((settings.notes ?? []).map((item) => [keyFromSetting(item), item.selection_note])),
    [settings.notes],
  )

  const updateNote = (row: CatalogModel, selectionNote: string) => {
    const note = {
      provider_id: row.sourceType === 'provider' ? row.sourceId : null,
      engine_id: row.sourceType === 'engine' ? row.sourceId : null,
      model: row.model,
      selection_note: selectionNote,
    }
    setSettings(current => ({
      ...current,
      notes: [...(current.notes ?? []).filter(item => keyFromSetting(item) !== priceKey(row)), note],
    }))
    setSaved(false)
  }

  const filteredRows = useMemo(() => {
    const query = filterQuery.trim().toLocaleLowerCase()
    if (!query) return rows
    return rows.filter((row) =>
      row.group.toLocaleLowerCase().includes(query)
      || (row.sourceType === 'engine' && engineLabel(row.sourceId || '', t).toLocaleLowerCase().includes(query))
      || row.model.toLocaleLowerCase().includes(query)
    )
  }, [filterQuery, rows, t])

  const validRate = Number.isFinite(settings.usd_to_cny_rate) && settings.usd_to_cny_rate >= .000001
  const validNumbers = validRate && settings.prices.every(item => [item.input_price, item.output_price, item.cache_price].every(value => Number.isFinite(value) && value >= 0))

  const updatePrice = (row: CatalogModel, field: keyof Pick<ModelSetting, 'input_price' | 'output_price' | 'cache_price'>, value: number) => {
    const key = priceKey(row)
    const next = new Map(prices)
    next.set(key, { ...(next.get(key) || emptyPrice(row)), [field]: value })
    setSettings((current) => ({ ...current, prices: Array.from(next.values()) }))
    setSaved(false)
  }

  const updateMetadata = (
    row: CatalogModel,
    patch: Pick<Partial<ModelSetting>, 'model_type' | 'supports_multimodal'>,
  ) => {
    const key = priceKey(row)
    const next = new Map(prices)
    next.set(key, { ...(next.get(key) || emptyPrice(row)), ...patch })
    setSettings((current) => ({ ...current, prices: Array.from(next.values()) }))
    setSaved(false)
  }

  const applyBulkPrices = () => {
    const next = new Map(prices)
    for (const row of rows) {
      const key = priceKey(row)
      if (!selectedKeys.has(key)) continue
      next.set(key, {
        ...(next.get(key) || emptyPrice(row)),
        input_price: Math.max(0, Number(bulkPrices.input_price) || 0),
        output_price: Math.max(0, Number(bulkPrices.output_price) || 0),
        cache_price: Math.max(0, Number(bulkPrices.cache_price) || 0),
      })
    }
    setSettings((current) => ({ ...current, prices: Array.from(next.values()) }))
    setSaved(false)
  }

  const changeCurrency = (currency: 'USD' | 'CNY') => {
    if (currency === settings.currency) return
    const factor = currency === 'CNY' ? settings.usd_to_cny_rate : 1 / settings.usd_to_cny_rate
    setSettings((current) => ({
      ...current,
      currency,
      prices: current.prices.map((item) => ({
        ...item,
        input_price: Number((item.input_price * factor).toFixed(6)),
        output_price: Number((item.output_price * factor).toFixed(6)),
        cache_price: Number((item.cache_price * factor).toFixed(6)),
      })),
    }))
    setSaved(false)
  }

  const save = async () => {
    if (!validNumbers) return
    setSaving(true)
    setError('')
    try {
      const { providers: _providers, engines: _engines, standalone_models: _standaloneModels, ...config } = settings
      const result = await systemSettingsApi.saveModelSettings({
        ...config,
        notes: settings.notes?.filter(item => item.selection_note.trim()),
        prices: settings.prices.filter((item) =>
          (!item.provider_id || enabledProviderIds.has(item.provider_id))
          && (
            item.input_price > 0 || item.output_price > 0 || item.cache_price > 0
            || item.model_type !== 'chat' || item.supports_multimodal
          )
        ),
      })
      invalidateEngineModels()
      setSettings(result)
      setSaved(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="model-pricing-settings">
      <h1 className="model-settings-title">{t('settings.pricingTitle')}<SettingsHelpButton section="pricing" /></h1>
      <div className="project-sharing-tabs model-settings-tabs" role="tablist" aria-label={t('settings.pricingTitle')}>
        {(['basic', 'chain'] as const).map(value => (
          <button type="button" role="tab" key={value} id={`models-tab-${value}`} aria-selected={tab === value}
            aria-controls={`models-panel-${value}`} onClick={() => { setTab(value); if (value === 'chain') setVisited(true) }}>
            {t(value === 'basic' ? 'modelOrchestration.basicTab' : 'modelOrchestration.chainTab')}
          </button>
        ))}
      </div>
      <div role="tabpanel" id="models-panel-chain" aria-labelledby="models-tab-chain" hidden={tab !== 'chain'}>
        {visited && <ModelOrchestrationSettings />}
      </div>
      <div role="tabpanel" id="models-panel-basic" aria-labelledby="models-tab-basic" hidden={tab !== 'basic'}>
      <div className="model-pricing-header">
        <div className="model-pricing-heading">
          <p style={{ color: 'var(--muted)', fontSize: 'calc(13px * var(--font-scale))' }}>{t('settings.pricingIntro')}</p>
        </div>
        <Button variant="primary" onClick={() => void save()} disabled={loading || saving || !validNumbers} loading={saving}>
          {t('common.save')}
        </Button>
      </div>

      <div className="model-pricing-currency">
        <label className="model-pricing-currency-field">
          {t('settings.pricingCurrency')}
          <Select disabled={!validRate} value={settings.currency} onChange={(event) => changeCurrency(event.target.value as 'USD' | 'CNY')} >
            <option value="USD">USD ($)</option>
            <option value="CNY">CNY (¥)</option>
          </Select>
        </label>
        <label className="model-pricing-currency-field">
          {t('settings.pricingRate')}
          <Input type="number" min="0.000001" step="0.01" value={Number.isNaN(settings.usd_to_cny_rate) ? '' : settings.usd_to_cny_rate} onChange={(event) => {
            setSettings((current) => ({ ...current, usd_to_cny_rate: event.target.valueAsNumber }))
            setSaved(false)
          }}  />
        </label>
        <span className="model-pricing-unit">{t('settings.pricingUnit', { currency: settings.currency })}</span>
      </div>

      {error && <div role="alert" style={{ color: 'var(--danger)', fontSize: 'calc(12px * var(--font-scale))', marginBottom: 10 }}>{localizeErrorDisplay(error)}</div>}
      {saved && <div role="status" style={{ color: 'var(--success)', fontSize: 'calc(12px * var(--font-scale))', marginBottom: 10 }}>{t('settings.pricingSaved')}</div>}
      {loading ? (
        <div style={{ padding: 28, textAlign: 'center', color: 'var(--meta)' }}>{t('common.loading')}</div>
      ) : rows.length === 0 ? (
        <div style={{ padding: 28, textAlign: 'center', color: 'var(--meta)', border: '1px solid var(--border)', borderRadius: 10 }}>{t('settings.pricingEmpty')}</div>
      ) : (
        <div>
          <div className="model-pricing-filter">
            <Input
              type="search"
              value={filterQuery}
              onChange={(event) => setFilterQuery(event.target.value)}
              placeholder={t('settings.pricingFilterPlaceholder')}
              aria-label={t('settings.pricingFilterPlaceholder')}

            />
            <span style={{ color: 'var(--meta)', fontSize: 'calc(11px * var(--font-scale))' }}>
              {t('settings.pricingFilterCount', { count: filteredRows.length })}
            </span>
          </div>
          <div className="model-pricing-bulk">
            {(['input_price', 'output_price', 'cache_price'] as const).map((field) => (
              <label key={field}>
                {t(field === 'input_price' ? 'settings.pricingInput' : field === 'output_price' ? 'settings.pricingOutput' : 'settings.pricingCache')}
                <Input
                  type="number"
                  min="0"
                  step="0.000001"
                  value={bulkPrices[field]}
                  onChange={(event) => setBulkPrices((current) => ({ ...current, [field]: event.target.value }))}

                />
              </label>
            ))}
            <Button
              variant="ghost"
              disabled={selectedKeys.size === 0}
              onClick={applyBulkPrices}
            >
              {t('settings.pricingBatchApply', { count: selectedKeys.size })}
            </Button>
          </div>
          <div className="statistics-table-wrap model-pricing-table">
          <table className="statistics-table">
            <thead><tr>
              <th style={{ width: 40 }}>
                <input
                  type="checkbox"
                  aria-label={t('settings.pricingSelectAll')}
                      checked={filteredRows.length > 0 && filteredRows.every((row) => selectedKeys.has(priceKey(row)))}
                      onChange={(event) => setSelectedKeys(event.target.checked
                        ? new Set(filteredRows.map((row) => priceKey(row)))
                        : new Set())}
                />
              </th>
              <th style={{ textAlign: 'left' }}>{t('settings.pricingSource')}</th>
              <th className="model-pricing-model">{t('statistics.model')} · {t('settings.modelSelectionNote')}</th>
              <th style={{ textAlign: 'left' }}>{t('settings.pricingModelType')}</th>
              <th>{t('settings.pricingMultimodal')}</th>
              <th>{t('settings.pricingInput')}</th>
              <th>{t('settings.pricingOutput')}</th>
              <th>{t('settings.pricingCache')}</th>
            </tr></thead>
                <tbody>{filteredRows.length === 0 ? (
                  <tr><td colSpan={8} style={{ textAlign: 'center', color: 'var(--meta)', padding: 24 }}>{t('settings.pricingFilterEmpty')}</td></tr>
                ) : filteredRows.map((row) => {
              const price = prices.get(priceKey(row)) || emptyPrice(row)
              const sourceName = row.sourceType === 'engine' && row.sourceId
                ? engineLabel(row.sourceId, t)
                : row.group
              return (
                <tr key={priceKey(row)}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={`${sourceName} ${row.model}`}
                      checked={selectedKeys.has(priceKey(row))}
                      onChange={(event) => setSelectedKeys((current) => {
                        const next = new Set(current)
                        const key = priceKey(row)
                        if (event.target.checked) next.add(key)
                        else next.delete(key)
                        return next
                      })}
                    />
                  </td>
                  <td className="model-pricing-source">
                    <span className="model-pricing-source-label">
                      <span style={{ padding: '2px 7px', borderRadius: 999, background: 'var(--surface)', color: 'var(--meta)', fontSize: 'calc(10px * var(--font-scale))' }}>
                        {t(row.sourceType === 'provider' ? 'settings.pricingSourceProvider' : row.sourceType === 'engine' ? 'settings.pricingSourceEngine' : 'settings.pricingSourceCustom')}
                      </span>
                      <span>{sourceName}</span>
                    </span>
                  </td>
                  <td className="model-pricing-model">
                    <span className="model-pricing-model-id">{row.model}</span>
                    <Textarea
                      className="model-pricing-model-note"
                      aria-label={t('settings.modelSelectionNoteFor', { source: sourceName, model: row.model })}
                      placeholder={t('settings.modelSelectionNote')}
                      value={notes.get(priceKey(row)) ?? row.description}
                      rows={2}
                      maxLength={240}
                      disabled={saving}
                      onChange={event => updateNote(row, event.target.value)}
                    />
                  </td>
                  <td style={{ textAlign: 'left' }}>
                    <Select
                      value={price.model_type}
                      aria-label={`${row.model} ${t('settings.pricingModelType')}`}
                      onChange={(event) => updateMetadata(row, { model_type: event.target.value as ModelType })}
                      style={{ width: 112 }}
                    >
                      {MODEL_TYPES.map((type) => <option key={type.value} value={type.value}>{t(type.label)}</option>)}
                    </Select>
                  </td>
                  <td>
                    <button
                      type="button"
                      className="settings-switch"
                      role="switch"
                      aria-checked={price.supports_multimodal}
                      aria-label={`${row.model} ${t('settings.pricingMultimodal')}`}
                      onClick={() => updateMetadata(row, { supports_multimodal: !price.supports_multimodal })}
                      style={{ background: price.supports_multimodal ? 'var(--accent)' : 'var(--border)' }}
                    >
                      <span className="settings-switch-thumb" />
                    </button>
                  </td>
                  {(['input_price', 'output_price', 'cache_price'] as const).map((field) => (
                    <td key={field}><Input type="number" min="0" step="0.000001" value={Number.isNaN(price[field]) ? '' : price[field]} onChange={(event) => updatePrice(row, field, event.target.valueAsNumber)} style={{ width: 120, textAlign: 'right' }} /></td>
                  ))}
                </tr>
              )
                })}</tbody>
          </table>
          </div>
        </div>
      )}
      </div>
    </div>
  )
}
