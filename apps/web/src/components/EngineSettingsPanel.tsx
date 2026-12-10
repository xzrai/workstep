import SettingsHelpButton from './SettingsHelpButton'
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import Button from './Button'
import Input from './Input'
import Select from './Select'
import Icon from './Icon'
import EngineConfigForm, { ENGINE_CONFIG_ADVANCED_SECTION, type EngineConfigFormHandle, type EngineConfigFormState } from './EngineConfigForm'
import EngineConfigDialog from './EngineConfigDialog'
import ExecutionDefaultSettings from './ExecutionDefaultSettings'
import CustomEngineOnboardingButton from './CustomEngineOnboardingButton'
import CustomEngineControls from './CustomEngineControls'
import EngineRuntimeControl from './EngineRuntimeControl'
import EngineLoginControl from './EngineLoginControl'
import { engineApi, fetchEngineModels, invalidateEngineModels, type EngineConfigField, type EngineInfo, type EngineModel, type EngineTestResult } from '../api/client'
import { DEFAULT_EXECUTION_ENGINE, engineLabel, engineDescription, isBuiltInEngine, publishEngineMetadata, sortExecutionEngines } from '../engineMeta'
import { useI18n } from '../i18n'
import LinkifiedText from './LinkifiedText'
import { publishEngineCatalog } from '../stores/engineAvailabilityStore'
import { useEngineSettingsOrder } from '../hooks/useEngineSettingsOrder'
import './EngineSettingsPanel.css'

import EngineAvatar from './EngineAvatar'

interface Props {
  hidden: boolean
  refreshRevision: number
  preferredProviderProtocol: string
  focusTarget?: 'provider-create' | 'execution-engine'
  onConfigurationChanged?: () => void
  onConversationStarted?: () => void
}

/** 配置弹窗的字段分组：连接、执行权限与可折叠的高级区块。 */
const engineConfigSectionOf = (field: EngineConfigField): string => {
  if (field.category === 'mode') return 'execution'
  if (field.type === 'model_map' || field.type === 'json') return ENGINE_CONFIG_ADVANCED_SECTION
  return 'connection'
}

export default function EngineSettingsPanel({ hidden, refreshRevision, preferredProviderProtocol, focusTarget, onConfigurationChanged, onConversationStarted }: Props) {
  const { t } = useI18n()
  const initialized = useRef(false)
  const [engines, setEngines] = useState<EngineInfo[]>([])
  const enginesRef = useRef<EngineInfo[]>([])
  enginesRef.current = engines
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [visibilitySaving, setVisibilitySaving] = useState<string | null>(null)
  const [testingEngine, setTestingEngine] = useState<string | null>(null)
  const [testResults, setTestResults] = useState<Record<string, EngineTestResult>>({})
  const [models, setModels] = useState<Record<string, EngineModel[]>>({})
  const [defaultModels, setDefaultModels] = useState<Record<string, string>>({})
  const [modelErrors, setModelErrors] = useState<Record<string, string>>({})
  const [modelsLoading, setModelsLoading] = useState<Record<string, boolean>>({})
  const modelRequests = useRef<Record<string, { providerId: string; sequence: number }>>({})
  const modelRequestSequence = useRef(0)
  const [savingModel, setSavingModel] = useState<string | null>(null)
  const [customModelMode, setCustomModelMode] = useState<Record<string, boolean>>({})
  const [modelDrafts, setModelDrafts] = useState<Record<string, string>>({})
  const [editingEngine, setEditingEngine] = useState<string | null>(null)
  const [configDialogEngine, setConfigDialogEngine] = useState<string | null>(null)
  const [runtimePanels, setRuntimePanels] = useState<Record<string, boolean>>({})
  const engineFormRefs = useRef<Record<string, EngineConfigFormHandle | null>>({})
  const [engineFormState, setEngineFormState] = useState<Record<string, EngineConfigFormState>>({})
  const [pathDraft, setPathDraft] = useState('')
  const [pathSaving, setPathSaving] = useState(false)
  const [pathError, setPathError] = useState('')
  // 引擎的安装 / 配置 / 测试状态每次变化都同步给共享可用性，聊天框和步骤引擎下拉
  // 才能立即跟随禁用状态（设置弹框是浮层，不会卸载底下的聊天页）。
  useEffect(() => {
    if (engines.length > 0) publishEngineCatalog(engines)
  }, [engines])

  // 表单内供应商草稿（未保存也实时跟随）：有草稿用草稿，否则用已保存配置。
  const [providerDrafts, setProviderDrafts] = useState<Record<string, string>>({})
  // 模型列表数据源自动跟随引擎的供应商选择：
  // 选了供应商就读该供应商缓存的模型列表，没选则走引擎原生 list_models。
  const resolveEngineProvider = (engineId: string): string => {
    const draft = providerDrafts[engineId]
    if (typeof draft === 'string') return draft
    const engine = engines.find((item) => item.id === engineId)
    const values = engine?.config?.values as Record<string, string> | undefined
    const providerId = values?.provider_id ?? ''
    return typeof providerId === 'string' ? providerId : ''
  }

  // 切换供应商时重新读取其已保存的模型选择，避免复用聊天等入口留下的缓存。
  const handleEngineValuesChange = (engineId: string, values: Record<string, string>) => {
    const next = typeof values.provider_id === 'string' ? values.provider_id : ''
    const changed = next !== resolveEngineProvider(engineId)
    setProviderDrafts((current) => {
      if (current[engineId] === next) return current
      return { ...current, [engineId]: next }
    })
    if (changed && configDialogEngine === engineId) void loadEngineModels(engineId, Boolean(next), next)
  }

  const selectedModel = (engineId: string) => (modelDrafts[engineId] ?? defaultModels[engineId] ?? '').trim()

  const loadEngineModels = async (engineId: string, force = false, providerId?: string) => {
    const effectiveProvider = providerId ?? resolveEngineProvider(engineId)
    const engine = engines.find((item) => item.id === engineId)
    const nativeProvider = !effectiveProvider && Boolean(engine?.config?.fields.some((field) => field.key === 'provider_id'))
    if (modelRequests.current[engineId]?.providerId === effectiveProvider && !force) return
    const sequence = ++modelRequestSequence.current
    modelRequests.current[engineId] = { providerId: effectiveProvider, sequence }
    setModelsLoading((current) => ({ ...current, [engineId]: true }))
    setModels((current) => ({ ...current, [engineId]: [] }))
    let result
    try {
      result = await fetchEngineModels(engineId, force, effectiveProvider, '', nativeProvider)
    } catch (modelError) {
      result = {
        engine_id: engineId,
        models: [],
        default_model: defaultModels[engineId] || '',
        error: modelError instanceof Error ? modelError.message : t('settings.readModelsFailed'),
      }
    }
    if (modelRequests.current[engineId]?.sequence !== sequence) return
    setModels((current) => ({ ...current, [result.engine_id]: result.models }))
    setDefaultModels((current) => ({
      ...current,
      [result.engine_id]: result.default_model,
    }))
    setModelErrors((current) => {
      const next = { ...current }
      if (result.error) next[result.engine_id] = result.error
      else delete next[result.engine_id]
      return next
    })
    setModelsLoading((current) => ({ ...current, [result.engine_id]: false }))
  }

  const clearEngineModelCache = (engineId: string) => {
    delete modelRequests.current[engineId]
    invalidateEngineModels(engineId)
    setModels((current) => {
      const next = { ...current }
      delete next[engineId]
      return next
    })
    setModelErrors((current) => {
      const next = { ...current }
      delete next[engineId]
      return next
    })
  }

  const setVisibility = async (engineId: string, enabled: boolean) => {
    setVisibilitySaving(engineId)
    setError('')
    try {
      const result = await engineApi.setVisibility(engineId, enabled)
      setEngines(result.engines)
      publishEngineCatalog(result.engines)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('settings.saveFailed'))
    } finally {
      setVisibilitySaving(null)
    }
  }

  const loadEngines = async (rescan: boolean) => {
    setLoading(true)
    setError('')
    try {
      const result = rescan
        ? await engineApi.refresh()
        : await engineApi.list()
      publishEngineMetadata(result.engines)
      setEngines(result.engines)
      setDefaultModels((current) => ({
        ...current,
        ...Object.fromEntries(result.engines.map((engine) => [engine.id, engine.default_model || ''])),
      }))
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : t('settings.readEnginesFailed'))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (initialized.current) return
    initialized.current = true
    void loadEngines(false)
  }, [])



  const ensureTestedModels = async (engineId: string) => {
    if (resolveEngineProvider(engineId)) return
    if (models[engineId]?.length) return
    const engine = engines.find((item) => item.id === engineId)
    const nativeProvider = Boolean(engine?.config?.fields.some((field) => field.key === 'provider_id'))
    try {
      const current = await fetchEngineModels(engineId, false, '', '', nativeProvider)
      if (current.models.length > 0) {
        setModels((prev) => (prev[engineId]?.length ? prev : { ...prev, [engineId]: current.models }))
        return
      }
    } catch {
      // Fall through to force refresh after a successful connection test.
    }
    clearEngineModelCache(engineId)
    await loadEngineModels(engineId, true, '')
  }

  const testEngine = async (engineId: string) => {
    setTestingEngine(engineId)
    setTestResults((current) => {
      const next = { ...current }
      delete next[engineId]
      return next
    })
    try {
      const testInput = engineFormRefs.current[engineId]?.getTestInput()
      const result = await engineApi.test(engineId, testInput, selectedModel(engineId))
      setTestResults((current) => ({ ...current, [engineId]: result }))
      if (result.engine) {
        setEngines((current) => current.map((engine) =>
          engine.id === engineId ? { ...result.engine as EngineInfo, config: engine.config } : engine
        ))
      }
      if (result.success) void ensureTestedModels(engineId)
    } catch (testError) {
      setTestResults((current) => ({
        ...current,
        [engineId]: {
          engine_id: engineId,
          success: false,
          message: testError instanceof Error ? testError.message : t('settings.testFailed'),
          duration_ms: 0,
        },
      }))
    } finally {
      setTestingEngine(null)
    }
  }

  const saveDefaultModel = async (engineId: string, model: string) => {
    setSavingModel(engineId)
    setError('')
    try {
      const result = await engineApi.setDefaultModel(engineId, model)
      if (!result.saved) throw new Error(t('settings.saveFailed'))
      setDefaultModels((current) => ({
        ...current,
        [engineId]: result.default_model,
      }))
      clearModelDraft(engineId)
      const { verified } = result
      if (typeof verified === 'boolean') {
        setEngines((current) => current.map((engine) =>
          engine.id === engineId ? { ...engine, verified } : engine
        ))
      }
      onConfigurationChanged?.()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('settings.saveFailed'))
    } finally {
      setSavingModel(null)
    }
  }

  const clearModelDraft = (engineId: string) => {
    setModelDrafts((current) => {
      const next = { ...current }
      delete next[engineId]
      return next
    })
  }

  const selectDefaultModel = (engineId: string, value: string) => {
    if (value === '__custom__') {
      const currentModel = selectedModel(engineId)
      const isBuiltIn = (models[engineId] || []).some(
        (model) => model.id === currentModel
      )
      setModelDrafts((current) => ({
        ...current,
        [engineId]: isBuiltIn ? '' : currentModel,
      }))
      setCustomModelMode((current) => ({ ...current, [engineId]: true }))
      return
    }
    setCustomModelMode((current) => ({ ...current, [engineId]: false }))
    setModelDrafts((current) => ({ ...current, [engineId]: value }))
  }

  const openConfigDialog = (engineId: string) => {
    if (!modelsLoading[engineId]) void loadEngineModels(engineId, false)
    setConfigDialogEngine(engineId)
  }

  const openPathEditor = (engine: EngineInfo) => {
    setEditingEngine(engine.id)
    setPathDraft(engine.configured_path || engine.binary_path || '')
    setPathError('')
  }

  const saveBinaryPath = async (engineId: string) => {
    setPathSaving(true)
    setPathError('')
    try {
      const result = await engineApi.setBinaryPath(engineId, pathDraft)
      if (!result.saved || !result.engine) {
        setPathError(result.message || t('settings.saveFailed'))
        return
      }
      setEngines((current) => current.map((engine) =>
        engine.id === engineId ? result.engine as EngineInfo : engine
      ))
      setEditingEngine(null)
      clearEngineModelCache(engineId)
    } catch (saveError) {
      setPathError(saveError instanceof Error ? saveError.message : t('settings.saveFailed'))
    } finally {
      setPathSaving(false)
    }
  }

  const sortedEngines = useMemo(
    () => sortExecutionEngines(engines),
    [engines],
  )
  const cardEngines = useEngineSettingsOrder(sortedEngines, hidden, loading)
  const installedCount = sortedEngines.filter((engine) => engine.installed).length
  const versionSummary = (version: string | null) =>
    version?.split(/\r?\n/, 1)[0]?.trim() || ''

  const previousRefreshRevision = useRef(refreshRevision)
  useEffect(() => {
    if (previousRefreshRevision.current === refreshRevision) return
    previousRefreshRevision.current = refreshRevision
    const providerEngines = enginesRef.current.filter((engine) => engine.supports_provider || isBuiltInEngine(engine))
    if (providerEngines.length > 0) {
      for (const engine of providerEngines) clearEngineModelCache(engine.id)
    } else {
      clearEngineModelCache(DEFAULT_EXECUTION_ENGINE)
    }
    void loadEngines(false)
  }, [refreshRevision])

  // 配置弹窗内容：登录控制、字段表单（分组 + 高级折叠）、模型行与运行路径编辑。
  const renderConfigDialog = (engine: EngineInfo) => {
    const isTesting = testingEngine === engine.id
    const engineModels = models[engine.id] || []
    const modelValue = modelDrafts[engine.id] ?? defaultModels[engine.id] ?? ''
    const formState = engineFormState[engine.id]
    const modelSaving = savingModel === engine.id || Boolean(formState?.saving)
    const usesCustomModel = Boolean(
      customModelMode[engine.id]
      || (
        modelValue
        && !engineModels.some((model) => model.id === modelValue)
      )
    )
    const modelSelectRow = (
      <>
        <span className="engine-settings-model-label">
          {t('chatInput.model')}
        </span>
        <span className="engine-settings-model-inline">
          <Select
            id={`default-model-${engine.id}`}
            aria-label={t('settings.defaultModelAria', { name: engineLabel(engine.id, t) })}
            title={t('settings.defaultModelTitle')}
            value={usesCustomModel ? '__custom__' : modelValue}
            disabled={Boolean(modelsLoading[engine.id]) || modelSaving}
            onChange={(event) => selectDefaultModel(engine.id, event.target.value)}
            className="engine-settings-model-select"
          >
            <option value="">
              {modelsLoading[engine.id] ? t('settings.readingModels') : t('settings.followEngineDefault')}
            </option>
            {engineModels.map((model) => (
              <option key={model.id} value={model.id}>{model.label?.trim() || model.id}</option>
            ))}
            <option value="__custom__">{t('settings.customModelOption')}</option>
          </Select>
          {savingModel === engine.id && (
            <span className="engine-settings-saving">
              {t('settings.saving')}
            </span>
          )}
          {usesCustomModel && (
            <>
              <span className="engine-settings-model-label engine-settings-custom-label">
                {t('settings.customModel')}
              </span>
              <Input
                id={`custom-model-${engine.id}`}
                value={modelValue}
                placeholder={t('settings.customModelPlaceholder')}
                disabled={modelSaving}
                onChange={(event) => setModelDrafts((current) => ({
                  ...current,
                  [engine.id]: event.target.value,
                }))}
                className="engine-settings-custom-input"
              />
            </>
          )}
        </span>
        {!modelsLoading[engine.id] && (
          <Button
            variant="ghost"
            className="engine-settings-small-action"
            onClick={() => void loadEngineModels(engine.id, true)}
          >
            {t('settings.refresh')}
          </Button>
        )}
      </>
    )
    const onEngineAuthenticated = async () => {
      clearEngineModelCache(engine.id)
      await loadEngines(false)
      await loadEngineModels(engine.id, true)
      onConfigurationChanged?.()
    }
    const loginControl = (control?: ReactNode) => (
      <EngineLoginControl engineId={engine.id} active={!hidden}
        onAuthenticated={onEngineAuthenticated}>{control}</EngineLoginControl>
    )
    const showLogin = engine.installed && engine.supports_login && !resolveEngineProvider(engine.id)
    const standaloneLogin = showLogin && !engine.config?.fields.some(field => field.key === 'provider_id')
    const pathEditButton = !isBuiltInEngine(engine) ? (
      <Button
        variant="ghost"
        className="engine-settings-small-action"
        onClick={() => openPathEditor(engine)}
      >
        {t('settings.editPath')}
      </Button>
    ) : null
    const pathEditor = editingEngine === engine.id ? (
      <div className="engine-settings-path-editor">
        <div className="engine-settings-path-title">
          {t('settings.binaryPath')}
        </div>
        <div className="engine-settings-path-row">
          <Input
            value={pathDraft}
            onChange={(event) => setPathDraft(event.target.value)}
            placeholder={t('settings.binaryPathPlaceholder')}
            autoFocus
            className="engine-settings-path-input"
            aria-invalid={Boolean(pathError)}
          />
          <Button
            variant="ghost"
            disabled={pathSaving}
            onClick={() => setEditingEngine(null)}
          >
            {t('common.cancel')}
          </Button>
          <Button
            variant="primary"
            disabled={pathSaving}
            loading={pathSaving}
            onClick={() => void saveBinaryPath(engine.id)}
          >
            {t('settings.saveAndScan')}
          </Button>
        </div>
        <div className="engine-settings-path-hint" data-error={Boolean(pathError)}>
          {pathError || t('settings.pathHint')}
        </div>
      </div>
    ) : null
    const wipeAvailable = Boolean(engine.config?.fields.some(
      (field) => field.sensitive && Boolean(engine.config?.secrets?.[field.key]),
    ))

    return (
      <EngineConfigDialog
        engine={engine}
        dirty={Boolean(formState?.dirty)}
        saving={modelSaving}
        saveDisabled={isTesting || modelSaving || (engine.config
          ? !formState?.canSave
          : modelValue === (defaultModels[engine.id] || ''))}
        actionsSlot={engine.installed ? (
          <>
            {testResults[engine.id] && (
              <span
                role="status"
                className="engine-settings-test-result"
                data-success={testResults[engine.id].success}
              >
                {testResults[engine.id].success ? '✓' : '×'} <LinkifiedText text={testResults[engine.id].message} />
                {testResults[engine.id].duration_ms > 0 && ` · ${testResults[engine.id].duration_ms}ms`}
              </span>
            )}
            <Button
              variant="ghost"
              className="engine-settings-test-button"
              disabled={testingEngine !== null || modelSaving || formState?.canTest === false}
              loading={testingEngine === engine.id}
              onClick={() => void testEngine(engine.id)}
            >
              {t('settings.test')}
            </Button>
          </>
        ) : undefined}
        onSave={() => engine.config
          ? engineFormRefs.current[engine.id]?.save(engine.installed ? selectedModel(engine.id) : undefined)
          : void saveDefaultModel(engine.id, selectedModel(engine.id))}
        onClose={() => {
          setConfigDialogEngine(null)
          setEditingEngine(null)
        }}
      >
        {engine.installed && engine.supports_quota_login ? (
          <div className="engine-settings-account-logins">
            {standaloneLogin && loginControl()}
            <EngineLoginControl engineId={engine.id} quota active={!hidden}
              onAuthenticated={onEngineAuthenticated} />
          </div>
        ) : standaloneLogin && loginControl()}
        {engine.config && (
          <EngineConfigForm
            ref={(el) => { engineFormRefs.current[engine.id] = el }}
            engineId={engine.id}
            config={engine.config}
            plain
            sectionOf={engineConfigSectionOf}
            sectionTitles={{
              connection: t('settings.sectionModelConnection'),
              execution: t('settings.sectionExecution'),
              [ENGINE_CONFIG_ADVANCED_SECTION]: t('settings.advancedSettings'),
            }}
            advancedSlot={pathEditor || pathEditButton || undefined}
            wipeCustom={wipeAvailable}
            renderFieldControl={(field, control) => field.key === 'provider_id' && showLogin ? loginControl(control) : control}
            modelOptions={engineModels}
            modelOptionsLoading={Boolean(modelsLoading[engine.id])}
            modelOptionsError={modelErrors[engine.id] || ''}
            onRefreshModelOptions={() => void loadEngineModels(engine.id, true)}
            footerSlot={engine.installed ? modelSelectRow : undefined}
            onFormStateChange={(state) => setEngineFormState((current) => ({
              ...current,
              [engine.id]: state,
            }))}
            onValuesChange={(values) => handleEngineValuesChange(engine.id, values)}
            onSaved={(result) => {
              const savedEngine = result.engine as EngineInfo | undefined
              if (savedEngine) {
                setEngines((current) => current.map((item) =>
                  item.id === engine.id ? savedEngine : item
                ))
                setDefaultModels((current) => ({ ...current, [engine.id]: savedEngine.default_model || '' }))
                clearModelDraft(engine.id)
              }
              clearEngineModelCache(engine.id)
              const savedValues = savedEngine?.config?.values as Record<string, string> | undefined
              const savedProvider = typeof savedValues?.provider_id === 'string' ? savedValues.provider_id : undefined
              setProviderDrafts((current) => {
                if (savedProvider === undefined) return current
                if (current[engine.id] === savedProvider) return current
                return { ...current, [engine.id]: savedProvider }
              })
              void loadEngineModels(engine.id, true, savedProvider)
              onConfigurationChanged?.()
            }}
          />
        )}
        {engine.installed && (!engine.config || modelErrors[engine.id]) && (
          <div className="engine-settings-model-footer">
            {!engine.config && (
              <div className="engine-settings-model-row">
                {modelSelectRow}
                {pathEditButton}
              </div>
            )}
            {pathEditor}
            {modelErrors[engine.id] && (
              <div className="engine-settings-model-error">
                {t('settings.modelErrorHint2', { error: modelErrors[engine.id] })}
              </div>
            )}
          </div>
        )}
        {!engine.installed && !isBuiltInEngine(engine) && (
          <div className="engine-settings-model-footer engine-settings-footer-rounded">
            {pathEditButton}
            {pathEditor}
          </div>
        )}
      </EngineConfigDialog>
    )
  }

  const dialogEngine = configDialogEngine
    ? engines.find((item) => item.id === configDialogEngine) || null
    : null

  return (
    <>
        <div className="engine-settings-page" hidden={hidden}>
          <div className="engine-settings-header">
            <div className="engine-settings-header-copy">
              <h1 className="engine-settings-title">{t('settings.enginesTitle')}<SettingsHelpButton section="engines" /></h1>
              <p className="engine-settings-intro">
                {t('settings.enginesIntro')}
              </p>
            </div>
            <CustomEngineOnboardingButton onStarted={onConversationStarted} />
            <Button
              variant="ghost"
              onClick={() => void loadEngines(true)}
              disabled={loading}
              loading={loading}
            >
              <span aria-hidden="true">↻</span>
              {t('settings.rescan')}
            </Button>
          </div>

          <ExecutionDefaultSettings engines={sortedEngines} loading={loading} onChanged={onConfigurationChanged} />
          <div className="engine-settings-section-heading">
            <span className="engine-settings-section-title">
              {t('settings.enginesConfig')}
              {!loading && <span className="engine-settings-count">({installedCount}/{sortedEngines.length})</span>}
            </span>
            <span className="engine-settings-section-hint">
              {t('settings.configFormHint')}
            </span>
          </div>

          {error && (
            <div role="alert" className="engine-settings-error">
              {t('settings.scanFailed', { error })}
            </div>
          )}

          {loading && engines.length === 0 ? (
            <div className="engine-settings-loading">
              {t('settings.readingEngines')}
            </div>
          ) : (
            <div className="engine-settings-list">
              {cardEngines.map((engine) => {
                const testResult = testResults[engine.id]
                const isTesting = testingEngine === engine.id
                const formState = engineFormState[engine.id]
                const modelSaving = savingModel === engine.id || Boolean(formState?.saving)
                const verified = engine.verified && !formState?.connectionDirty && formState?.canTest !== false
                  && selectedModel(engine.id) === (defaultModels[engine.id] || '')
                const onboardingCompatible = Boolean(
                  focusTarget === 'execution-engine'
                  && preferredProviderProtocol
                  && engine.supports_provider
                  && engine.provider_protocols.includes(preferredProviderProtocol),
                )
                const dialogOpen = configDialogEngine === engine.id
                const canConfigure = Boolean(engine.config || engine.installed || !isBuiltInEngine(engine))
                const runtimeOpen = runtimePanels[engine.id] === true
                const badgeState = engine.enabled === false
                  ? 'not-enabled'
                  : verified ? 'verified' : engine.installed ? 'needs-test' : 'not-installed'
                const badgeText = engine.enabled === false
                  ? t('settings.notEnabled')
                  : verified ? t('settings.verified') : engine.installed ? t('engine.needsTest') : t('engine.notInstalled')
                const runtimeToggleButton = engine.runtime_manageable ? (
                  <Button
                    variant="ghost"
                    className="engine-settings-runtime-toggle"
                    aria-expanded={runtimeOpen}
                    onClick={() => setRuntimePanels((current) => ({ ...current, [engine.id]: !runtimeOpen }))}
                  >
                    {runtimeOpen
                      ? t('settings.runtimeCollapse')
                      : engine.installed ? t('settings.update') : t('settings.install')}
                  </Button>
                ) : null

                return (
                <div
                  key={engine.id}
                  className="engine-settings-card"
                  data-engine-id={engine.id}
                  data-installed={engine.installed}
                  data-available={engine.installed || engine.runtime_manageable}
                  data-onboarding-compatible={onboardingCompatible || undefined}
                >
                  <div
                    className="engine-settings-card-summary"
                    role={canConfigure ? 'button' : undefined}
                    tabIndex={canConfigure ? 0 : undefined}
                    aria-haspopup={canConfigure ? 'dialog' : undefined}
                    aria-expanded={canConfigure ? dialogOpen : undefined}
                    title={canConfigure ? t('settings.configure') : undefined}
                    onClick={canConfigure ? () => openConfigDialog(engine.id) : undefined}
                    onKeyDown={canConfigure ? (event) => {
                      if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault()
                        openConfigDialog(engine.id)
                      }
                    } : undefined}
                  >
                    <div className="engine-settings-card-name-row">
                      <EngineAvatar id={engine.id} mode={engine.mode} icon={engine.icon} />
                      <span className="engine-settings-card-name">{engine.name || engineLabel(engine.id, t)}</span>
                      {onboardingCompatible && (
                        <span className="engine-settings-compatible-badge">
                          {t('onboarding.compatibleEngine')}
                        </span>
                      )}
                      {engine.mode && engine.mode !== 'cli' && (
                        <span className="engine-settings-mode-badge">
                          {engine.mode}
                        </span>
                      )}
                      <span className="engine-settings-status" data-state={badgeState}>
                        {badgeText}
                      </span>
                    </div>
                    <div className="engine-settings-card-description">
                      {engine.description || engineDescription(engine.id, t)}
                    </div>
                    {testResult && (
                      <div role="status" className="engine-settings-test-result" data-success={testResult.success}
                        onClick={(event) => event.stopPropagation()}>
                        {testResult.success ? '✓' : '×'} <LinkifiedText text={testResult.message} />
                        {testResult.duration_ms > 0 && ` · ${testResult.duration_ms}ms`}
                      </div>
                    )}
                  </div>
                  <div className="engine-settings-card-foot">
                    <span className="engine-settings-install-state">
                      {engine.installed ? (
                        <>
                          <span
                            className="engine-settings-install-text"
                            title={`${t('settings.runtimeInstalledLabel')}${versionSummary(engine.version) ? ` · ${versionSummary(engine.version)}` : ''}`}
                          >
                            {t('settings.runtimeInstalledLabel')}
                            {versionSummary(engine.version) ? ` · ${versionSummary(engine.version)}` : ''}
                          </span>
                          {runtimeToggleButton}
                        </>
                      ) : (
                        <>
                          {runtimeToggleButton}
                          <span className="engine-settings-install-text" title={t('engine.notInstalled')}>{t('engine.notInstalled')}</span>
                        </>
                      )}
                    </span>
                    <span className="engine-settings-card-actions">
                      {engine.installed && (
                        <Button
                          variant="ghost"
                          className="engine-settings-test-button"
                          disabled={testingEngine !== null || modelSaving || formState?.canTest === false}
                          loading={isTesting}
                          onClick={() => void testEngine(engine.id)}
                        >
                          {t('settings.test')}
                        </Button>
                      )}
                      {canConfigure && (
                        <Button
                          variant="ghost"
                          className="engine-settings-config-button"
                          onClick={() => openConfigDialog(engine.id)}
                        >
                          {t('settings.configure')}
                        </Button>
                      )}
                      <div className="engine-settings-visibility" title={t('engine.visibilityHint')}>
                        <button type="button" className="settings-switch" role="switch"
                          aria-label={`${engine.name || engineLabel(engine.id, t)} · ${t(engine.enabled !== false ? 'engine.visibilityOn' : 'engine.visibilityOff')}`}
                          aria-checked={engine.enabled !== false}
                          disabled={visibilitySaving !== null}
                          onClick={() => void setVisibility(engine.id, engine.enabled === false)}>
                          <span className="settings-switch-thumb" />
                        </button>
                        {visibilitySaving === engine.id && <Icon name="loader-circle" className="engine-settings-visibility-spinner" />}
                      </div>
                    </span>
                  </div>
                  {engine.custom && (
                    <div className="engine-settings-card-extra">
                      <CustomEngineControls engine={engine} onChanged={() => loadEngines(true)} />
                    </div>
                  )}
                  {engine.runtime_manageable && (
                    <EngineRuntimeControl
                      inline
                      engineId={engine.id}
                      open={runtimeOpen}
                      onOpenChange={(next) => setRuntimePanels((current) => ({ ...current, [engine.id]: next }))}
                      onChanged={() => loadEngines(true)}
                    />
                  )}
                </div>
                )
              })}
            </div>
          )}
          {dialogEngine && renderConfigDialog(dialogEngine)}
        </div>
    </>
  )
}