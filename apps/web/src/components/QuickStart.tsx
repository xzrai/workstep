import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  engineApi,
  ensureNativeEngineModels,
  invalidateEngineModels,
  providerApi,
  fsApi,
  taskApi,
  type DirectoryBrowseResult,
  type EngineInfo,
  type Project,
  type ProviderTypeMeta,
  type ProviderInfo,
  type EngineModel,
  providerProtocolsMatch,
} from '../api/client'
import { DEFAULT_EXECUTION_ENGINE, engineLabel, publishEngineMetadata } from '../engineMeta'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { useOnboardingStore } from '../stores/onboardingStore'
import { useProjectStore } from '../stores/projectStore'
import { useUserSettingsStore } from '../stores/userSettingsStore'
import { buildStarterWorkflow } from '../utils/onboarding'
import { detectedEngines, validProviderUrl, verifyQuickStartEngine } from '../utils/quickStart'
import ResizablePanel from './ResizablePanel'
import EngineLoginControl from './EngineLoginControl'
import EngineAvatar from './EngineAvatar'
import Icon from './Icon'
import css from './QuickStart.css?inline'
import { createPortal } from 'react-dom'

function Line({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="config-line">
      <span>{label}</span>
      <b>{children}</b>
    </div>
  )
}

function FlowPreview() {
  const { t } = useI18n()
  return (
    <div className="flow-preview">
      <div className="flow-header">
        <Icon name="workflow" />
        <div>
          <small>{t('quickStart.sample')}</small>
          <strong>{t('quickStart.flowName')}</strong>
        </div>
      </div>
      <div className="flow-body">
        <div className="node">
          <Icon name="file" />
          <div>
            <strong>{t('quickStart.analysis')}</strong>
            <small>{t('quickStart.analyseHelp')}</small>
          </div>
        </div>
        <div className="wire">
          <span>{t('quickStart.plan')}</span>
        </div>
        <div className="node">
          <Icon name="play" />
          <div>
            <strong>{t('quickStart.execution')}</strong>
            <small>{t('quickStart.executeHelp')}</small>
          </div>
        </div>
      </div>
    </div>
  )
}

interface QuickStartProps {
  onBegin?: () => void
  /** 向导走完并跳转到任务页时触发，供调用方收尾自己的界面 */
  onFinish?: () => void
  onClose: () => void
}

export default function QuickStart({ onBegin, onClose, onFinish }: QuickStartProps) {
  const [shadow, setShadow] = useState<ShadowRoot | null>(null)
  const host = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    if (host.current) setShadow(host.current.shadowRoot || host.current.attachShadow({ mode: 'open' }))
  }, [])
  return (
    <div ref={host} data-quick-start="">
      {shadow &&
        createPortal(
          <>
            <style>{css}</style>
            <Wizard onBegin={onBegin} onClose={onClose} onFinish={onFinish} />
          </>,
          shadow
        )}
    </div>
  )
}

function Wizard({ onBegin, onClose, onFinish }: QuickStartProps) {
  const { t, fallbackLocale } = useI18n()
  const names = [
    t('quickStart.chooseEngine'),
    t('quickStart.testEngine'),
    t('quickStart.connectProject'),
    t('quickStart.createFlow'),
    t('quickStart.createFirstTask'),
  ]
  const hints = [
    t('quickStart.chooseHint'),
    t('quickStart.testHint'),
    t('quickStart.projectHint'),
    t('quickStart.flowHint'),
    t('quickStart.taskHint'),
  ]

  const navigate = useNavigate()
  const shell = useRef<HTMLDialogElement>(null)
  const chooser = useRef<HTMLDialogElement>(null)
  const lock = useRef(false)
  const [step, setStep] = useState(-1)
  const [engines, setEngines] = useState<EngineInfo[]>([])
  const [engine, setEngine] = useState<EngineInfo>()
  const [types, setTypes] = useState<ProviderTypeMeta[]>([])
  const [provider, setProvider] = useState<ProviderTypeMeta>()
  const [providerId, setProviderId] = useState('')
  const [url, setUrl] = useState('')
  const [secret, setSecret] = useState('')
  const [savedProviders, setSavedProviders] = useState<ProviderInfo[]>([])
  const [existing, setExisting] = useState<ProviderInfo>()
  const [models, setModels] = useState<EngineModel[]>([])
  const [model, setModel] = useState('')
  const [values, setValues] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [tested, setTested] = useState(false)
  const [directory, setDirectory] = useState<DirectoryBrowseResult>()
  const [project, setProject] = useState<Project>()
  const [flow, setFlow] = useState('')
  const [task, setTask] = useState('')
  const title = t('quickStart.sampleTitle')
  const description = t('quickStart.sampleDescription')
  const [setupProvider, setSetupProvider] = useState(false)
  const userName = useUserSettingsStore((state) => state.userName)
  const displayName = userName || t('quickStart.localUser')
  const local = engines.length > 0 && !setupProvider
  const titles = [local ? names[0] : t('quickStart.setupProvider'), ...names.slice(1)]
  const engineName = engine ? engine.name || engineLabel(engine.id, t) : ''
  const store = useProjectStore.getState
  const defaultDirectory = useUserSettingsStore((state) => state.defaultProjectDirectory)
  const canConfigure =
    existing || (provider && validProviderUrl(url) && (secret.trim() || provider.auth === 'none'))
  const allowed = [local ? !!engine : !!canConfigure, tested, !!project, !!flow, !!task, true][step]
  const authFields = local
    ? engine?.config?.fields.filter(
        (field) => field.key === 'provider_id' || (field.sensitive && field.type === 'password')
      ) || []
    : []

  function authLabel(field: {key: string; label: string}) {
    if (field.key === 'provider_id') return t('quickStart.provider')
    if (field.key === 'api_key') return t('quickStart.apiKey')
    if (field.key === 'personal_access_token') return t('quickStart.accessToken')
    return field.label
  }
  async function run(work: () => Promise<void>) {
    if (lock.current) return
    lock.current = true
    setBusy(true)
    setError('')
    try {
      await work()
    } catch (reason) {
      setError(localizeErrorDisplay(reason instanceof Error ? reason.message : String(reason)))
    } finally {
      lock.current = false
      setBusy(false)
    }
  }
  function changeProvider(item: ProviderTypeMeta) {
    setError('')
    setExisting(undefined)
    setProvider(item)
    setUrl(item.default_base_url)
    setSecret('')
    setModel('')
    setProviderId('')
  }
  async function loadProviders(item: EngineInfo) {
    const catalog = await providerApi.list()
    const compatible = catalog.types.filter((type) =>
      type.default_protocols.some((protocol) => item.provider_protocols.includes(protocol))
    )
    if (!compatible.length) throw new Error(t('quickStart.catalogUnavailable'))
    setTypes(compatible)
    const saved = catalog.providers.filter(p => p.enabled && providerProtocolsMatch(p, item.provider_protocols))
    setSavedProviders(saved)
    changeProvider(compatible.find((type) => type.id === 'openai') || compatible[0])
    setExisting(saved[0])
  }
  function scan() {
    return run(async () => {
      const result = await engineApi.refresh()
      publishEngineMetadata(result.engines)
      const available = detectedEngines(result.engines)
      setEngines(available)
      if (!available.length) {
        const builtin = result.engines.find((item) => item.id === DEFAULT_EXECUTION_ENGINE)
        if (!builtin) throw new Error(t('quickStart.catalogUnavailable'))
        await loadProviders(builtin)
        setEngine(builtin)
      } else {
        await preselectCurrentEngine(available)
      }
      setStep(0)
    })
  }
  // 重新打开向导时沿用当前已验证的执行引擎，不再要求重选一次
  async function preselectCurrentEngine(available: EngineInfo[]) {
    const config = await engineApi.executionConfig().catch(() => null)
    const current = config?.engine
      ? available.find((item) => item.id === config.engine && item.verified)
      : undefined
    if (current) preselect(current)
  }
  useLayoutEffect(() => {
    shell.current?.showModal()
  }, [])
  useEffect(() => {
    void scan()
  }, [])
  useEffect(() => {
    shell.current?.querySelector('.panel')?.scrollTo(0, 0)
  }, [step])
  function go(next: number) {
    if (next <= 1) setTested(false)
    setError('')
    setStep(next)
  }
  function preselect(item: EngineInfo) {
    setEngine(item)
    setTested(false)
    const field = item.config?.fields.find((field) => field.key === 'provider_id')
    const providers = field?.options?.filter(option => option.value) || []
    const saved = item.config?.values.provider_id
    const initialProvider = field?.required
      ? providers.find(option => option.value === saved)?.value || providers[0]?.value || ''
      : ''
    setValues(field ? { provider_id: initialProvider } : {})
  }
  function selectEngine(item: EngineInfo) {
    preselect(item)
    const field = item.config?.fields.find((field) => field.key === 'provider_id')
    const providers = field?.options?.filter(option => option.value) || []
    if (field?.required && !providers.length) {
      void run(async () => {
        await loadProviders(item)
        setSetupProvider(true)
        go(0)
      })
    } else go(1)
  }
  function prepareProvider() {
    if (!engine || !provider || !canConfigure) return
    void run(async () => {
      let source = existing
      if (!source) {
        const saved = await providerApi.save({
          id: providerId || undefined, name: provider.label, type: provider.id,
          base_url: url.trim(), protocols: provider.default_protocols, api_key: secret.trim(), enabled: true,
        })
        if (!saved.saved || !saved.provider) throw new Error(saved.message || t('quickStart.providerSaveFailed'))
        source = saved.provider
        setProviderId(source.id)
      }
      const protocols = source.protocols?.length ? source.protocols : [source.protocol]
      const protocol = protocols.find(value => engine.provider_protocols.includes(value))
      let list = await providerApi.models(source.id, !existing, protocol)
      if (existing && !source.managed && !list.models.length) list = await providerApi.models(source.id, true, protocol)
      if (list.error || !list.models.length) throw new Error(list.error || t('quickStart.noModels'))
      setModels(list.models)
      const preferred = list.models.find(item => item.id === model) || list.models.find(item => item.is_default) || list.models[0]
      setModel(preferred.id)
      go(1)
    })
  }

  async function testConnection() {
    if (!engine) return
    await run(async () => {
      setTested(false)
      const config = local ? values : {provider_id: existing?.id || providerId}
      await verifyQuickStartEngine(engineApi, engine, config, local ? '' : model, t)
      const effectiveProvider = (config.provider_id || engine.config?.values.provider_id || '').trim()
      if (local && !effectiveProvider) {
        const nativeProvider = Boolean(engine.config?.fields.some((field) => field.key === 'provider_id'))
        void ensureNativeEngineModels(engine.id, nativeProvider)
      }
      setTested(true)
      const onboarding = useOnboardingStore.getState()
      if (effectiveProvider) onboarding.recordProvider(effectiveProvider)
      onboarding.recordEngine(engine.id)
      go(2)
    })
  }
  async function browse(path?: string) {
    await run(async () => {
      const result = await fsApi.browse(path)
      setDirectory(result)
      if (!chooser.current?.open) chooser.current?.showModal()
    })
  }
  async function ensureLocalIdentity() {
    if (userName.trim()) return
    onBegin?.()
    if (!(await useUserSettingsStore.getState().saveUserName(displayName.trim()))) {
      throw new Error(useUserSettingsStore.getState().error || t('quickStart.nameRequired'))
    }
  }

  function dismiss() {
    void run(async () => {
      await ensureLocalIdentity()
      onClose()
    })
  }
  function chooseFolder() {
    if (!directory) return
    void run(async () => {
      await ensureLocalIdentity()
      const selected = await store().initProject(directory.path)
      setProject(selected)
      store().setActiveProject(selected)
      useOnboardingStore.getState().recordProject(selected.id)
      chooser.current?.close()
    })
  }
  function createFlow() {
    if (!project || !engine || flow) return
    void run(async () => {
      const result = await store().createWorkflow(
        project.id,
        t('quickStart.flowName'),
        undefined,
        buildStarterWorkflow(engine.id, local ? engine.default_model : model, t)
      )
      setFlow(result.id)
      useOnboardingStore.getState().recordWorkflow(result.id)
    })
  }
  function createTask() {
    if (!project || !engine || !flow || task) return
    void run(async () => {
      const result = await taskApi.create(
        title.trim(),
        project.path,
        project.id,
        engine.id,
        description.trim(),
        null,
        null,
        flow,
        false
      )
      setTask(result.id)
      useOnboardingStore.getState().recordTask(result.id)
    })
  }
  function finish() {
    if (!project) return
    void run(async () => {
      store().setActiveProject(store().projects.find((item) => item.id === project.id) || project)
      await store().setActiveWorkflow(flow || null)
      navigate(
        '/tasks?' + new URLSearchParams({ project: project.name, ...(flow ? { workflow: flow } : {}) }),
        { replace: true }
      )
      onFinish?.()
      onClose()
    })
  }
  const brand = <img className="brand-logo" src="/favicon.svg" alt="" />
  const avatar = engine && <EngineAvatar id={engine.id} mode={engine.mode} icon={engine.icon} />
  function action(text: string, callback: () => void, disabled = false) {
    return (
      <div className="inline-actions">
        <button
          id="action"
          className={step === 3 ? '' : 'primary'}
          disabled={disabled}
          aria-disabled={busy || disabled}
          onClick={callback}
        >
          {text}
        </button>
      </div>
    )
  }
  return (
    <dialog
      ref={shell}
      className="quick-start-shell"
      dir={fallbackLocale === 'ar' ? 'rtl' : 'ltr'}
      aria-label={t('quickStart.title')}
      onCancel={(event) => event.preventDefault()}
    >
      <main>
        <ResizablePanel
          className={'wizard-window ' + (step === 1 ? 'connection-page' : step === 5 ? 'finish-page' : '')}
          minWidth={560}
          minHeight={450}
        >
          <header>
            {brand}
            <strong>WorkStep</strong>
            <span>{t('quickStart.title')}</span>
            {step < 5 && (
              <button
                className="dismiss"
                disabled={busy}
                onClick={dismiss}
                aria-label={t('common.close')}
              >
                ×
              </button>
            )}
          </header>
          <div className="meter" aria-hidden="true">
            {titles.map((name, i) => (
              <i key={name} className={'track ' + (i < step ? 'past' : i === step ? 'current' : '')} />
            ))}
          </div>
          <section>
            <nav>
              {step >= 0 &&
                step < 5 &&
                titles.map((name, i) => (
                  <div key={name} className={step === i ? 'active' : step > i ? 'done' : ''}>
                    <b>{step > i ? '✓' : String(i + 1).padStart(2, '0')}</b>
                    {name}
                  </div>
                ))}
            </nav>
            <div className="panel">
              {step < 0 && (
                <div className="scan" role="status">
                  <div className="scan-mark">
                    {busy && <i className="spinner" />}
                    {brand}
                  </div>
                  <h1>{error ? t('quickStart.scanFailed') : t('quickStart.scanning')}</h1>
                  <small>{error || t('quickStart.scanHint')}</small>
                  {error && action(t('quickStart.rescan'), scan)}
                </div>
              )}
              {step >= 0 && step < 5 && (
                <>
                  <small>{t('quickStart.stepCount', { step: step + 1 })}</small>
                  <h1>{titles[step]}</h1>
                  <p className="help">
                    {!local && step === 0
                      ? engines.length
                        ? t('quickStart.providerForEngine', { engine: engineName })
                        : t('quickStart.providerHint')
                      : hints[step]}
                  </p>
                </>
              )}
              {step === 0 &&
                (local ? (
                  engines.map((item) => (
                    <button
                      className="choice"
                      disabled={busy}
                      data-engine={item.id}
                      key={item.id}
                      aria-pressed={engine?.id === item.id}
                      onClick={() => selectEngine(item)}
                    >
                      <EngineAvatar id={item.id} mode={item.mode} icon={item.icon} />
                      <span>
                        <strong>{item.name || engineLabel(item.id, t)}</strong>
                        <small>{t('quickStart.detected')}</small>
                      </span>
                      <span className="selection">{engine?.id === item.id ? '✓' : '○'}</span>
                    </button>
                  ))
                ) : (
                  <>
                    <label className="field">
                      {t('quickStart.provider')}
                      <select
                        disabled={busy}
                        value={existing ? 'saved:'+existing.id : provider?.id}
                        onChange={e => {
                          const saved = savedProviders.find(p => 'saved:'+p.id === e.target.value)
                          if (saved) { setExisting(saved); setModel(''); setError('') }
                          else changeProvider(types.find(item => item.id === e.target.value)!)
                        }}
                      >
                        {savedProviders.map(p => <option key={p.id} value={'saved:'+p.id}>{p.name} · {t('quickStart.saved')}</option>)}
                        {types.map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    {!existing && <details key={provider?.id} open={!provider?.default_base_url || undefined}>
                      <summary>{t('quickStart.url')}</summary>
                      <input aria-label={t('quickStart.url')} disabled={busy} value={url} onChange={e=>setUrl(e.target.value)} />
                    </details>}
                    {!existing && provider?.auth !== 'none' && (
                      <label className="field">
                        {t('quickStart.apiKey')}
                        <input
                          id="key" disabled={busy}
                          type="password"
                          autoComplete="off"
                          value={secret}
                          onChange={(e) => setSecret(e.target.value)}
                        />
                      </label>
                    )}

                  </>
                ))}
              {step === 1 && (
                <>
                  <div className="connection-config">
                    <div className="connection-engine">
                      {avatar}
                      <div>
                        <small>{t('quickStart.currentEngine')}</small>
                        <strong>{engineName}</strong>
                      </div>
                    </div>
                    <dl>
                      <div>
                        <dt>{t('quickStart.auth')}</dt>
                        <dd>
                          {!local
                            ? t('quickStart.providerKey')
                            : authFields.some((f) => f.sensitive)
                            ? authLabel(authFields.find((f) => f.sensitive)!)
                            : values.provider_id ?? engine?.config?.values.provider_id
                            ? t('quickStart.providerKey')
                            : t('quickStart.localAuth', { engine: engineName })}
                        </dd>
                      </div>
                      {!local && (
                        <>
                          <div>
                            <dt>{t('quickStart.modelProvider')}</dt>
                            <dd>{existing?.name || provider?.label}</dd>
                          </div>
                          <div>
                            <dt>{t('quickStart.url')}</dt>
                            <dd>{existing?.base_url || url}</dd>
                          </div>
                        </>
                      )}
                      {authFields.map((field) => (
                        <div key={field.key}>
                          <dt>
                            <label htmlFor={field.key}>{authLabel(field)}</label>
                          </dt>
                          <dd>
                            {field.type === 'select' ? (
                              <select
                                id={field.key}
                                disabled={busy}
                                value={values[field.key] ?? engine?.config?.values[field.key] ?? ''}
                                onChange={(e) => setValues({ ...values, [field.key]: e.target.value })}
                              >
                                {field.key === 'provider_id' && !field.required && (
                                  <option value="">{t('quickStart.localProvider')}</option>
                                )}
                                {field.options?.filter(option => field.key !== 'provider_id' || option.value).map((option) => (
                                  <option key={option.value} value={option.value}>
                                    {option.label}
                                  </option>
                                ))}
                              </select>
                            ) : (
                              <input
                                id={field.key}
                                type="password"
                                disabled={busy}
                                autoComplete="off"
                                placeholder={
                                  engine?.config?.secrets[field.key]
                                    ? t('quickStart.saved')
                                    : authLabel(field)
                                }
                                value={values[field.key] || ''}
                                onChange={(e) => setValues({ ...values, [field.key]: e.target.value })}
                              />
                            )}
                          </dd>
                        </div>
                      ))}
                      {local &&
                        engine?.supports_login &&
                        !(values.provider_id ?? engine.config?.values.provider_id) && (
                          <div>
                            <dt>{t('quickStart.optionalLogin')}</dt>
                            <dd>
                              <EngineLoginControl
                                key={engine.id}
                                engineId={engine.id}
                                active={!busy}
                                onAuthenticated={() => {
                                  invalidateEngineModels(engine.id)
                                  setError('')
                                }}
                              />
                            </dd>
                          </div>
                        )}
                      <div>
                        <dt>{t('quickStart.usingModel')}</dt>
                        <dd>{local ? engine?.default_model || t('quickStart.defaultModel') : <select id="model" aria-label={t('quickStart.model')} disabled={busy} value={model} onChange={e=>setModel(e.target.value)}>{models.map(item=><option key={item.id} value={item.id}>{item.label || item.id}</option>)}</select>}</dd>
                      </div>
                    </dl>
                  </div>
                  {action(t('quickStart.test'), testConnection)}
                  <div
                    className="test-result"
                    data-state={busy ? 'busy' : error ? 'failed' : 'idle'}
                    role="status"
                  >
                    <span className="status-icon">{error ? '!' : ''}</span>
                    <div>
                      <strong className="status-heading">
                        {busy
                          ? t('quickStart.testing')
                          : error
                          ? t('quickStart.failed')
                          : t('quickStart.waiting')}
                      </strong>
                      <span className="status-copy">
                        {error
                          ? /401|unauthenticated|authentication|认证|密钥/i.test(error)
                            ? t('quickStart.retryAuth')
                            : /timeout|timed out|超时/i.test(error)
                            ? t('quickStart.retryTimeout')
                            : error
                          : busy
                          ? t('quickStart.responsePending')
                          : t('quickStart.testPrompt')}
                      </span>
                    </div>
                  </div>
                </>
              )}
              {step === 2 && (
                <>
                  <button
                    id="pick-folder"
                    className="folder-well"
                    disabled={busy || !!flow}
                    onClick={() => void browse(project?.path || defaultDirectory || undefined)}
                  >
                    <span className="folder-art">
                      <Icon name="folder" />
                    </span>
                    <strong>{project?.name || t('quickStart.chooseFolder')}</strong>
                    <small>{project ? t('quickStart.connectedFolder') : t('quickStart.folderHint')}</small>
                  </button>
                  <Line label={t('quickStart.defaultEngine')}>{engineName}</Line>
                </>
              )}
              {step === 3 && (
                <>
                  <FlowPreview />
                  <Line label={t('quickStart.project')}>{project?.name}</Line>
                  {action(
                    flow ? t('quickStart.createdFlow') : t('quickStart.createExample'),
                    createFlow,
                    !!flow || busy
                  )}
                </>
              )}
              {step === 4 && (
                <>
                  <div className="summary">
                    <strong>{t('quickStart.flowName')}</strong>
                    {t('quickStart.projectSummary', { name: project?.name || '' })}
                  </div>
                  <div className="summary"><strong>{title}</strong>{description}</div>
                  {action(
                    task ? t('quickStart.createdTask') : t('quickStart.createTask'),
                    createTask,
                    !!task || busy || !title.trim() || !description.trim()
                  )}
                </>
              )}
              {step === 5 && (
                <>
                  <div className="finish-heading">
                    <span>
                      <Icon name="check" />
                    </span>
                    <h1>{t('quickStart.congrats')}</h1>
                    <p>{t('quickStart.finishHint')}</p>
                  </div>
                  <div className="receipt">
                    <div className="project-identity">
                      <Icon name="folder" />
                      <div>
                        <small>{t('quickStart.yourProject')}</small>
                        <strong>{project?.name}</strong>
                      </div>
                    </div>
                    <Line label={t('quickStart.engine')}>{engineName}</Line>
                    {flow && <Line label={t('quickStart.workflow')}>{t('quickStart.flowName')}</Line>}
                    {task && (
                      <Line label={t('quickStart.firstTask')}>{t('quickStart.waitingTask', { title })}</Line>
                    )}
                  </div>
                </>
              )}
            </div>
          </section>
          <footer>
            <span id="reason" role="status">
              {step === 0 && (error || busy) ? error || t('providerSettings.models')+'…' : step > 1
                ? error || (!allowed && step >= 3 ? t('quickStart.createOrSkip') : '')
                : step === 0 && !allowed
                ? local
                  ? t('quickStart.selectEngine')
                  : t('quickStart.fillProvider')
                : ''}
            </span>
            <div>
              {step < 5 && (
                <button
                  id="prev"
                  disabled={busy || (step <= 0 && !setupProvider) || (step === 2 && !!flow)}
                  onClick={() => {
                    if (step === 0 && setupProvider) {
                      setSetupProvider(false)
                      setEngine(undefined)
                    } else go(step - 1)
                  }}
                >
                  {t('quickStart.previous')}
                </button>
              )}
              {((step === 3 && !flow) || (step === 4 && !task)) && (
                <button id="skip" disabled={busy} onClick={() => go(5)}>
                  {t('quickStart.skip')}
                </button>
              )}
              <button
                id="next"
                className="primary"
                disabled={busy || !allowed}
                onClick={() => (step === 5 ? finish() : step === 0 && !local ? prepareProvider() : go(step + 1))}
              >
                {step === 5 ? t('quickStart.finish') : t('quickStart.next')}
              </button>
            </div>
          </footer>
        </ResizablePanel>
      </main>
      <dialog
        id="chooser"
        ref={chooser}
        onCancel={(e) => {
          e.stopPropagation()
          if (busy) e.preventDefault()
        }}
      >
        <h2>{t('quickStart.chooseFolder')}</h2>
        <small>{directory?.path}</small>
        <div id="directory-list">
          {directory?.parent && (
            <button disabled={busy} onClick={() => void browse(directory.parent!)}>
              {t('quickStart.parent')}
            </button>
          )}
          {directory?.entries
            .filter((entry) => entry.type === 'directory')
            .map((entry) => (
              <button key={entry.path} disabled={busy} onClick={() => void browse(entry.path)}>
                <Icon name="folder" />
                {entry.name}
                <span>›</span>
              </button>
            ))}
        </div>
        {error && <p role="alert">{error}</p>}
        <div className="picker-actions">
          <button disabled={busy} onClick={() => chooser.current?.close()}>
            {t('quickStart.cancel')}
          </button>
          <button
            id="use-folder"
            className="primary"
            disabled={busy || !directory || !displayName.trim()}
            onClick={chooseFolder}
          >
            {t('quickStart.useFolder')}
          </button>
        </div>
      </dialog>
    </dialog>
  )
}
