import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import {
  engineApi,
  type EngineConfigField,
  type EngineModel,
  type EngineConfigPayload,
  type EngineConfigSaveInput,
  type EngineConfigSchema,
} from '../api/client'
import Button from './Button'
import ConfirmDialog from './ConfirmDialog'
import Input from './Input'
import ModelMapEditor from './ModelMapEditor'
import Select from './Select'
import Textarea from './Textarea'
import { useI18n } from '../i18n'
import { visiblePermissionFields, permissionFormValues } from '../utils/permissionLabels'
import { engineConfigOptionLabel, engineConfigOptionDescription } from '../utils/thinkingEffort'
import './EngineConfigForm.css'

export interface EngineConfigFormHandle {
  save: (model?: string) => void
  getTestInput: () => EngineConfigSaveInput
}

/** Returns an i18n error key when a json field's value is not a valid object. */
function jsonFieldError(value: string): 'engineForm.jsonInvalid' | 'engineForm.jsonNotObject' | '' {
  const text = value.trim()
  if (!text) return ''
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    return 'engineForm.jsonInvalid'
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return 'engineForm.jsonNotObject'
  }
  return ''
}

/** Returns an i18n error when a number field is not an integer or falls outside its declared bounds. */
function numberFieldError(
  value: string,
  field: EngineConfigField,
): { key: 'engineForm.numberInvalid' | 'engineForm.numberRange'; params?: Record<string, string> } | null {
  const text = String(value ?? '').trim()
  if (!text) return null
  const parsed = Number(text)
  if (!Number.isInteger(parsed)) return { key: 'engineForm.numberInvalid' }
  if (field.number_min !== undefined && field.number_max !== undefined
    && (parsed < field.number_min || parsed > field.number_max)) {
    return { key: 'engineForm.numberRange', params: { min: String(field.number_min), max: String(field.number_max) } }
  }
  return null
}

interface Props {
  engineId: string
  /** Config template + masked values, embedded in /api/engine/list. */
  config: EngineConfigPayload | null
  /** Extra controls rendered in the footer row. */
  footerSlot?: ReactNode
  renderFieldControl?: (field: EngineConfigField, control: ReactNode) => ReactNode
  onSaved?: (result: EngineConfigSchema) => void
  /** Reports draft values upward (panel uses provider_id to follow supplier for model list). */
  onValuesChange?: (values: Record<string, string>) => void
  /** Reports save availability so an external save button stays in sync. */
  onFormStateChange?: (state: EngineConfigFormState) => void
  modelOptions?: EngineModel[]
  modelOptionsLoading?: boolean
  modelOptionsError?: string
  onRefreshModelOptions?: () => void
  /** Renders without the card surface wrapper (used inside the config dialog). */
  plain?: boolean
  /** Groups fields into titled sections; return undefined for ungrouped fields. */
  sectionOf?: (field: EngineConfigField) => string | undefined
  /** Section id → display title; sections without a title render without a heading. */
  sectionTitles?: Record<string, string>
  /** Extra content (path editor, wipe row) appended inside the "advanced" section. */
  advancedSlot?: ReactNode
  /** Shows the "clear all custom config" row with confirmation inside the advanced section. */
  wipeCustom?: boolean
}

/** Section id used for the collapsible advanced block. */
export const ENGINE_CONFIG_ADVANCED_SECTION = 'advanced'

export interface EngineConfigFormState {
  saving: boolean
  canSave: boolean
  canTest: boolean
  dirty: boolean
  connectionDirty: boolean
}

/**
 * Schema-driven engine configuration form.
 *
 * The backend embeds each engine's config template (fields + masked values)
 * in /api/engine/list, so this component renders controls directly from the
 * ``config`` prop without extra requests. Saving goes through
 * PUT /api/engine/{id}/config and the returned engine entry refreshes the
 * embedded payload.
 */
const EngineConfigForm = forwardRef<EngineConfigFormHandle, Props>(function EngineConfigForm(
  {
    engineId,
    config,
    footerSlot,
    renderFieldControl,
    onSaved,
    onValuesChange,
    onFormStateChange,
    modelOptions = [],
    modelOptionsLoading = false,
    modelOptionsError = '',
    onRefreshModelOptions,
    plain = false,
    sectionOf,
    sectionTitles,
    advancedSlot,
    wipeCustom = false,
  },
  ref,
) {
  const { t } = useI18n()
  const fields = visiblePermissionFields(engineId, config?.fields ?? [])
  const [values, setValues] = useState<Record<string, string>>(() => permissionFormValues(engineId, config?.values ?? {}))
  const [secrets, setSecrets] = useState<Record<string, boolean>>({})
  const [revealed, setRevealed] = useState<Record<string, boolean>>({})
  const [clearKeys, setClearKeys] = useState<Record<string, boolean>>({})
  const [saving, setSaving] = useState(false)
  const [revealing, setRevealing] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const [messageKind, setMessageKind] = useState<'error' | 'success' | ''>('')
  const [confirmation, setConfirmation] = useState<{ fields: EngineConfigField[]; model?: string } | null>(null)
  const [wipeConfirmation, setWipeConfirmation] = useState(false)
  const reportedSaveState = useRef<EngineConfigFormState | null>(null)
  const providerField = fields.find((field) => field.key === 'provider_id')
  const providerId = values.provider_id
  const unavailableProvider = Boolean(providerId && providerField && !providerField.options?.some((option) => option.value === providerId))
  const requiredGap = (field: EngineConfigField) => field.required
    && !String(values[field.key] ?? '').trim() && !(secrets[field.key] && !clearKeys[field.key])
  const canTest = !unavailableProvider && !fields.some((field) => (
    (field.type !== 'password' && requiredGap(field))
    || (field.type === 'json' && jsonFieldError(values[field.key] ?? '') !== '')
    || (field.type === 'number' && numberFieldError(values[field.key] ?? '', field) !== null)
  ))
  const validFields = canTest && !fields.some(requiredGap)

  // Sync form state whenever the embedded payload changes (mount or after save).
  useEffect(() => {
    setValues(permissionFormValues(engineId, config?.values ?? {}))
    setSecrets(config?.secrets ?? {})
    setRevealed({})
    setClearKeys({})
  }, [config, engineId])

  // Bubble draft values so the panel can follow supplier selection live.
  const valuesChangeRef = useRef(onValuesChange)
  valuesChangeRef.current = onValuesChange
  useEffect(() => {
    valuesChangeRef.current?.(values)
  }, [values])

  const doSave = async (model?: string, confirmed: EngineConfigField[] = []) => {
    setSaving(true)
    setMessage('')
    setMessageKind('')
    try {
      const result = await engineApi.saveConfig(engineId, {
        values,
        clear: clearKeys,
        confirmed: Object.fromEntries(confirmed.map(field => [field.key, true])),
        ...(model === undefined ? {} : { model }),
      })
      if (!result.saved || !result.engine) {
        setMessage(result.message || t('engineForm.saveFailed'))
        setMessageKind('error')
        return
      }
      setValues(result.values)
      setSecrets(result.secrets)
      setRevealed({})
      setClearKeys({})
      setMessage(t('engineForm.saved'))
      setMessageKind('success')
      onSaved?.(result)
    } catch (saveError) {
      setMessage(saveError instanceof Error ? saveError.message : t('engineForm.saveFailed'))
      setMessageKind('error')
    } finally {
      setSaving(false)
      setConfirmation(null)
    }
  }

  const save = (model?: string) => {
    if (!config || fields.length === 0 || !validFields || saving) return
    const riskyFields = fields.filter(field => field.confirm_values.includes(values[field.key] ?? ''))
    if (riskyFields.length) {
      setConfirmation({ fields: riskyFields, model })
      return
    }
    void doSave(model)
  }

  const toggleReveal = async (field: EngineConfigField) => {
    if (revealed[field.key]) {
      setRevealed((current) => {
        const next = { ...current }
        delete next[field.key]
        return next
      })
      return
    }
    const typed = (values[field.key] || '').trim()
    if (typed || !secrets[field.key]) {
      setRevealed((current) => ({ ...current, [field.key]: true }))
      return
    }
    setRevealing(field.key)
    try {
      const result = await engineApi.revealConfig(engineId, field.key)
      setValues((current) => ({ ...current, [field.key]: result.value || '' }))
      setRevealed((current) => ({ ...current, [field.key]: true }))
    } catch (revealError) {
      setMessage(revealError instanceof Error ? revealError.message : t('engineForm.revealFailed'))
      setMessageKind('error')
    } finally {
      setRevealing(null)
    }
  }

  const setFieldValue = (key: string, value: string) => {
    setValues((current) => ({ ...current, [key]: value }))
    if (clearKeys[key]) {
      setClearKeys((current) => {
        const next = { ...current }
        delete next[key]
        return next
      })
    }
  }

  // Stored secrets are the only persisted engine config; wiping marks them all
  // for clearing so the user still confirms via the regular save action.
  const sensitiveSecretFields = fields.filter((field) => field.sensitive && secrets[field.key])
  const wipeCustomConfig = () => {
    setClearKeys(Object.fromEntries(sensitiveSecretFields.map((field) => [field.key, true])))
    setValues((current) => {
      const next = { ...current }
      for (const field of sensitiveSecretFields) next[field.key] = ''
      return next
    })
    setWipeConfirmation(false)
  }

  useEffect(() => {
    const baseline = permissionFormValues(engineId, config?.values ?? {})
    const isFieldDirty = (field: EngineConfigField) =>
      Boolean(clearKeys[field.key])
      || String(values[field.key] ?? '') !== String(baseline[field.key] ?? '')
    const next = {
      saving,
      canSave: Boolean(config && fields.length > 0) && !saving && validFields,
      canTest: !saving && canTest,
      dirty: fields.some(isFieldDirty),
      connectionDirty: fields.some((field) =>
        (field.affects_connection ?? field.category !== 'mode') && isFieldDirty(field)),
    }
    const prev = reportedSaveState.current
    if (
      !prev
      || prev.saving !== next.saving
      || prev.canSave !== next.canSave
      || prev.canTest !== next.canTest
      || prev.dirty !== next.dirty
      || prev.connectionDirty !== next.connectionDirty
    ) {
      reportedSaveState.current = next
      onFormStateChange?.(next)
    }
  })

  useImperativeHandle(ref, () => ({
    save,
    getTestInput: () => ({
      values: Object.fromEntries(fields.map((field) => [field.key, values[field.key] ?? ''])),
      clear: { ...clearKeys },
    }),
  }))

  if (!config || fields.length === 0) return null

  const renderField = (field: EngineConfigField) => {
    const value = String(values[field.key] ?? '')
    const isSelect = field.type === 'select'
    const isPassword = field.type === 'password'
    const isCheckbox = field.type === 'checkbox'
    const isTextarea = field.type === 'textarea'
    const isJson = field.type === 'json'
    const isModelMap = field.type === 'model_map'
    const options = field.options || []
    const selectControl = isSelect ? (
      <Select id={`engine-config-${engineId}-${field.key}`} value={value} disabled={saving}
        onChange={(event) => setFieldValue(field.key, event.target.value)}>
        <option value="">{field.placeholder || (field.required ? t('engineForm.selectPlaceholder') : '')}</option>
        {field.key === 'provider_id' && unavailableProvider && (
          <option value={value} disabled>{t('engineForm.providerUnavailable')}</option>
        )}
        {options.map((option) => <option key={option.value} value={option.value}
          data-description={engineConfigOptionDescription(field, option, t, engineId)}>
          {engineConfigOptionLabel(field, option, t, engineId)}
        </option>)}
      </Select>
    ) : null

    return (
      <div key={field.key} style={{ minWidth: 0, gridColumn: isModelMap || isTextarea || isJson ? '1 / -1' : undefined }}>
        <label
          htmlFor={`engine-config-${engineId}-${field.key}`}
          style={{ display: 'block', marginBottom: 4, fontSize: 'calc(11px * var(--font-scale))', fontWeight: 600 }}
        >
          {field.label}
          {field.required && <span style={{ color: 'var(--danger)', marginLeft: 2 }}>*</span>}
        </label>
        {isSelect ? (renderFieldControl ? renderFieldControl(field, selectControl) : selectControl) : isPassword ? (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <Input
              id={`engine-config-${engineId}-${field.key}`}
              type={revealed[field.key] ? 'text' : 'password'}
              autoComplete="off"
              value={value}
              disabled={saving || revealing === field.key}
              onChange={(event) => setFieldValue(field.key, event.target.value)}
              placeholder={
                field.placeholder
                || (secrets[field.key] ? t('engineForm.savedHint') : '')
              }
              style={{ flex: 1, minWidth: 0 }}
            />
            <Button
              variant="ghost"
              disabled={saving || revealing === field.key}
              loading={revealing === field.key}
              onClick={() => void toggleReveal(field)}
              style={{ minWidth: 54, height: 30, justifyContent: 'center' }}
            >
              {revealed[field.key] ? t('engineForm.hide') : t('engineForm.show')}
            </Button>
            {field.sensitive && secrets[field.key] && (
              <label
                title={t('engineForm.clearSavedWithLabel', { label: field.label })}
                style={{
                  display: 'inline-flex', alignItems: 'center', gap: 5,
                  flexShrink: 0, cursor: 'pointer', fontSize: 'calc(11px * var(--font-scale))',
                  color: 'var(--muted)', whiteSpace: 'nowrap',
                }}
              >
                <input
                  type="checkbox"
                  checked={Boolean(clearKeys[field.key])}
                  disabled={saving}
                  onChange={(event) => {
                    setClearKeys((current) => ({
                      ...current,
                      [field.key]: event.target.checked,
                    }))
                    if (event.target.checked) setFieldValue(field.key, '')
                  }}
                  style={{
                    width: 14, height: 14, padding: 0, margin: 0,
                    flexShrink: 0, accentColor: 'var(--accent)',
                  }}
                />
                {t('engineForm.clearSaved')}
              </label>
            )}
          </div>
        ) : isCheckbox ? (
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, minHeight: 28 }}>
            <input
              id={`engine-config-${engineId}-${field.key}`}
              type="checkbox"
              checked={value === 'true'}
              disabled={saving}
              onChange={(event) => setFieldValue(
                field.key,
                event.target.checked ? 'true' : 'false',
              )}
              style={{
                width: 16, height: 16, padding: 0, margin: 0,
                accentColor: 'var(--accent)',
              }}
            />
            <span style={{ fontSize: 'calc(11px * var(--font-scale))', color: 'var(--muted)' }}>
              {field.placeholder || field.label}
            </span>
          </div>
        ) : isTextarea ? (
          <Textarea
            id={`engine-config-${engineId}-${field.key}`}
            value={value}
            disabled={saving}
            onChange={(event) => setFieldValue(field.key, event.target.value)}
            placeholder={field.placeholder}
            rows={3}
            style={{ resize: 'vertical' }}
          />
        ) : isJson ? (
          <Textarea
            id={`engine-config-${engineId}-${field.key}`}
            value={value}
            disabled={saving}
            onChange={(event) => setFieldValue(field.key, event.target.value)}
            placeholder={field.placeholder}
            rows={5}
            spellCheck={false}
            aria-invalid={jsonFieldError(value) !== ''}
            style={{
              resize: 'vertical',
              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
            }}
          />
        ) : isModelMap ? (
          <ModelMapEditor
            id={`engine-config-${engineId}-${field.key}`}
            value={value}
            disabled={saving}
            modelOptions={modelOptions}
            modelOptionsLoading={modelOptionsLoading}
            modelOptionsError={modelOptionsError}
            onChange={(nextValue) => setFieldValue(field.key, nextValue)}
            onRefresh={onRefreshModelOptions}
          />
        ) : (
          <Input
            id={`engine-config-${engineId}-${field.key}`}
            type={field.type === 'number' ? 'number' : 'text'}
            value={value}
            disabled={saving}
            onChange={(event) => setFieldValue(field.key, event.target.value)}
            placeholder={field.placeholder}
          />
        )}
        {field.sensitive && secrets[field.key] && !isPassword && (
          <label
            style={{
              display: 'inline-flex', alignItems: 'center', gap: 6,
              marginTop: 4, cursor: 'pointer', fontSize: 'calc(11px * var(--font-scale))',
              color: 'var(--muted)',
            }}
          >
            <input
              type="checkbox"
              checked={Boolean(clearKeys[field.key])}
              disabled={saving}
              onChange={(event) => {
                setClearKeys((current) => ({
                  ...current,
                  [field.key]: event.target.checked,
                }))
                if (event.target.checked) setFieldValue(field.key, '')
              }}
              style={{
                width: 14, height: 14, padding: 0, margin: 0,
                flexShrink: 0, accentColor: 'var(--accent)',
              }}
            />
            {t('engineForm.clearSavedWithLabel', { label: field.label })}
          </label>
        )}
        {field.help && (
          <div style={{ marginTop: 4, fontSize: 'calc(11px * var(--font-scale))', color: 'var(--meta)' }}>
            {field.help}
          </div>
        )}
        {field.required && !value.trim() && !(secrets[field.key] && !clearKeys[field.key]) && (
          <div style={{ marginTop: 4, fontSize: 'calc(11px * var(--font-scale))', color: 'var(--danger)' }}>
            {t('engineForm.requiredField')}
          </div>
        )}
        {isJson && jsonFieldError(value) !== '' && (
          <div
            role="alert"
            style={{ marginTop: 4, fontSize: 'calc(11px * var(--font-scale))', color: 'var(--danger)' }}
          >
            {t(jsonFieldError(value) as 'engineForm.jsonInvalid' | 'engineForm.jsonNotObject')}
          </div>
        )}
        {field.type === 'number' && numberFieldError(value, field) !== null && (
          <div
            role="alert"
            style={{ marginTop: 4, fontSize: 'calc(11px * var(--font-scale))', color: 'var(--danger)' }}
          >
            {(() => {
              const numberError = numberFieldError(value, field)!
              return numberError.params ? t(numberError.key, numberError.params) : t(numberError.key)
            })()}
          </div>
        )}
      </div>
    )
  }

  const renderGrid = (items: EngineConfigField[]) => (
    <div className="engine-config-form-grid">{items.map((field) => renderField(field))}</div>
  )

  const renderAdvanced = (items: EngineConfigField[]) => (
    <details className="engine-config-advanced">
      <summary>{sectionTitles?.[ENGINE_CONFIG_ADVANCED_SECTION] ?? t('settings.advancedSettings')}</summary>
      {items.length > 0 && renderGrid(items)}
      {wipeCustom && sensitiveSecretFields.length > 0 && (
        <div className="engine-config-wipe-row">
          <Button variant="ghost" className="engine-config-wipe-button" onClick={() => setWipeConfirmation(true)}>
            {t('settings.clearCustomConfig')}
          </Button>
          <span className="engine-config-wipe-note">{t('settings.clearCustomConfigNote')}</span>
        </div>
      )}
      {advancedSlot}
    </details>
  )

  const renderBody = () => {
    if (!sectionOf) {
      return (
        <>
          {renderGrid(fields)}
          {footerSlot && (
            <div className="engine-config-section">
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>{footerSlot}</div>
            </div>
          )}
        </>
      )
    }
    const order: (string | undefined)[] = []
    const buckets = new Map<string | undefined, EngineConfigField[]>()
    for (const field of fields) {
      const id = sectionOf(field)
      if (!buckets.has(id)) { buckets.set(id, []); order.push(id) }
      buckets.get(id)!.push(field)
    }
    const hasAdvancedExtras = Boolean(advancedSlot) || (wipeCustom && sensitiveSecretFields.length > 0)
    if (hasAdvancedExtras && !buckets.has(ENGINE_CONFIG_ADVANCED_SECTION)) {
      buckets.set(ENGINE_CONFIG_ADVANCED_SECTION, [])
    }
    // Advanced settings always render as the last section, regardless of field order.
    const advancedIdx = order.indexOf(ENGINE_CONFIG_ADVANCED_SECTION)
    if (advancedIdx >= 0) {
      order.splice(advancedIdx, 1)
      order.push(ENGINE_CONFIG_ADVANCED_SECTION)
    }
    const sectionNode = (id: string | undefined) => {
      const items = buckets.get(id) ?? []
      const title = id ? sectionTitles?.[id] : undefined
      return (
        <div key={id ?? 'general'} className="engine-config-section">
          {title && <h3 className="engine-config-section-title">{title}</h3>}
          {renderGrid(items)}
        </div>
      )
    }
    const hasAdvanced = order.includes(ENGINE_CONFIG_ADVANCED_SECTION)
    return (
      <>
        {order.filter((id) => id !== ENGINE_CONFIG_ADVANCED_SECTION).map(sectionNode)}
        {footerSlot && (
          <div key="footer-slot" className="engine-config-section">
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>{footerSlot}</div>
          </div>
        )}
        {hasAdvanced && (
          <div key={ENGINE_CONFIG_ADVANCED_SECTION}>
            {renderAdvanced(buckets.get(ENGINE_CONFIG_ADVANCED_SECTION) ?? [])}
          </div>
        )}
      </>
    )
  }

  return (
    <div style={plain ? undefined : {
      padding: '10px 14px 12px',
      borderTop: '1px solid var(--border-soft)',
      background: 'var(--surface)',
    }}>
      {renderBody()}
      <div style={{
        marginTop: 8, display: 'flex', alignItems: 'center', gap: 8,
        flexWrap: 'wrap', rowGap: 8,
        color: 'var(--muted)', fontSize: 'calc(11px * var(--font-scale))',
      }}>
        <div
          role="status"
          style={{
            flex: '1 1 auto', minWidth: 0, minHeight: 18,
            color: messageKind === 'error'
              ? 'var(--danger)'
              : messageKind === 'success'
                ? 'var(--success)'
                : 'var(--muted)',
          }}
        >
          {message}
        </div>
      </div>

      <ConfirmDialog
        open={confirmation !== null}
        title={t('engineForm.confirmTitle', { label: confirmation?.fields.map(field => field.label).join(' / ') ?? '' })}
        message={t('engineForm.confirmMessage', { label: confirmation?.fields.map(field => field.label).join(' / ') ?? '' })}
        confirmText={t('engineForm.confirmSave')}
        danger
        onConfirm={() => confirmation && void doSave(confirmation.model, confirmation.fields)}
        onCancel={() => setConfirmation(null)}
      />

      <ConfirmDialog
        open={wipeConfirmation}
        title={t('settings.clearCustomConfigConfirm')}
        message={t('settings.clearCustomConfigNote')}
        confirmText={t('settings.clearCustomConfig')}
        danger
        onConfirm={wipeCustomConfig}
        onCancel={() => setWipeConfirmation(false)}
      />
    </div>
  )
})

export default EngineConfigForm
