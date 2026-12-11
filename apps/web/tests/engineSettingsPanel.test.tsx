import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import { access } from 'node:fs/promises'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { engineApi, fetchEngineModels, getCachedEngineModels, invalidateEngineModels, type EngineInfo, type EngineModelsResult } from '../src/api/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import EngineSettingsPanel from '../src/components/EngineSettingsPanel'
import EngineSelect from '../src/components/EngineSelect'
import { resetEngineAvailabilityStoreForTests, useCoordinatorEngines } from '../src/stores/engineAvailabilityStore'

test('Execution engine settings cards use their registered brand icons', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = { list: engineApi.list, executionConfig: engineApi.executionConfig }
  engineApi.list = async () => ({ engines: [
    { id: 'codebuddy', installed: true, config: null },
    { id: 'pydantic_ai', mode: 'agent', installed: true, config: null },
    { id: 'grok_build', mode: 'acp', installed: true, config: null },
  ] as EngineInfo[] })
  engineApi.executionConfig = async () => ({ engine: '' })
  try {
    await act(async () => root.render(<I18nProvider><EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" /></I18nProvider>))
    const logo = container.querySelector<HTMLImageElement>('[data-engine-id="codebuddy"] .engine-settings-icon img')
    assert.match(logo?.src ?? '', /\/engine-icons\/codebuddy\.png$/)
    const pydanticLogo = container.querySelector<HTMLImageElement>('[data-engine-id="pydantic_ai"] .engine-settings-icon img')
    const pydanticLogoUrl = pydanticLogo?.src ?? ''
    assert.match(pydanticLogoUrl, /\/engine-icons\/pydantic-ai\.svg$/)
    await access(new URL(pydanticLogoUrl))
    const grokCard = container.querySelector('[data-engine-id="grok_build"]')!
    const grokLogo = grokCard.querySelector<HTMLImageElement>('.engine-settings-icon img')?.src ?? ''
    assert.match(grokLogo, /\/engine-icons\/cursor\.png$/)
    await access(new URL(grokLogo))
    assert.equal(grokCard.querySelector('.engine-settings-icon-mode') === null, true)
  } finally {
    Object.assign(engineApi, original)
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('engine-declared login appears only for installed capable engines', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { list: engineApi.list, executionConfig: engineApi.executionConfig, models: engineApi.models,
    loginStatus: engineApi.loginStatus }
  const reads: string[] = []
  engineApi.list = async () => ({ engines: [
    { id:'antigravity', installed:true, supports_login:true, config:null },
    { id:'claude', mode:'cli', installed:true, supports_login:true, config:null },
    { id:'claude_agent_sdk', mode:'sdk', installed:true, supports_login:true, config:null },
    { id:'future-native', installed:false, supports_login:true, config:null },
    { id:'other', installed:true, config:null },
  ] as EngineInfo[] })
  engineApi.executionConfig = async () => ({ engine:'' })
  engineApi.models = async id => ({ engine_id:id, models:[], default_model:'', error:null })
  engineApi.loginStatus = async id => { reads.push(id); return null }
  try {
    await act(async () => root.render(<I18nProvider><EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" /></I18nProvider>))
    const cliIcon = document.querySelector('[data-engine-id="claude"] .engine-settings-icon')!
    const sdkIcon = document.querySelector('[data-engine-id="claude_agent_sdk"] .engine-settings-icon')!
    assert.ok(cliIcon.querySelector('img')?.getAttribute('src'))
    assert.equal(cliIcon.querySelector('img')?.src, sdkIcon.querySelector('img')?.src)
    assert.equal(cliIcon.textContent, 'CLI')
    assert.equal(sdkIcon.textContent, '')
    assert.deepEqual(reads, [])
    const card = document.querySelector('[data-engine-id="antigravity"]')!
    await act(async () => card.querySelector<HTMLButtonElement>('.engine-settings-config-button')!.click())
    assert.deepEqual(reads, ['antigravity'])
    assert.equal(document.querySelectorAll('.engine-login-control').length, 1)
    for (const id of ['claude', 'claude_agent_sdk']) {
      await act(async () => document.querySelector<HTMLButtonElement>(`[data-engine-id="${id}"] .engine-settings-config-button`)!.click())
      assert.equal(document.querySelectorAll('.engine-login-control').length, 1)
      assert.ok(reads.includes(id))
    }
    assert.equal(document.querySelectorAll('.engine-login-control').length, 1)
    await act(async () => document.querySelector<HTMLButtonElement>('[data-engine-id="other"] .engine-settings-config-button')!.click())
    assert.equal(document.querySelectorAll('.engine-login-control').length, 0)
    await act(async () => document.querySelector<HTMLButtonElement>('[data-engine-id="future-native"] .engine-settings-config-button')!.click())
    assert.equal(document.querySelectorAll('.engine-login-control').length, 0)
  } finally {
    Object.assign(engineApi, original)
    invalidateEngineModels('antigravity')
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('Antigravity uses the shared runtime version installer instead of a shell installer', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = { list: engineApi.list, executionConfig: engineApi.executionConfig,
    runtime: engineApi.runtime, runtimeOperation: engineApi.runtimeOperation,
    startRuntimeOperation: engineApi.startRuntimeOperation }
  const submitted: unknown[] = []
  engineApi.list = async () => ({ engines: [{ id:'antigravity', installed:false,
    runtime_manageable:true, installable:false, config:null } as EngineInfo] })
  engineApi.executionConfig = async () => ({ engine: '' })
  engineApi.runtimeOperation = async () => null
  engineApi.runtime = async () => ({ engine_id:'antigravity', current_version:null, default_version:'1.2.0',
    versions:[{version:'1.2.0',size_bytes:1024,prerelease:false}], history:[], requires_terms:false,
    requires_restart:false, configured_path:null, rollback_version:null, minimum_version:'0', size_scope:'primary_package',
    terms_url:null, error:null })
  engineApi.startRuntimeOperation = async (id, input) => {
    submitted.push([id, input])
    return {id:'op',engine_id:id,status:'failed',stage:'failed',message:'fixture',target_version:'1.2.0'} as import('../src/api/client').EngineRuntimeOperation
  }
  try {
    await act(async () => root.render(<I18nProvider><EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" /></I18nProvider>))
    const card = container.querySelector('[data-engine-id="antigravity"]')!
    assert.equal(card.getAttribute('data-available'), 'true')
    await act(async () => card.querySelector<HTMLButtonElement>('.engine-settings-runtime-toggle')!.click())
    assert.equal(card.querySelector<HTMLSelectElement>('select')!.value, '1.2.0')
    await act(async () => card.querySelector<HTMLButtonElement>('.engine-runtime-action-buttons > .btn-primary')!.click())
    assert.ok(container.querySelector('[role="dialog"]'))
    assert.ok(!container.querySelector('[role="dialog"]')!.textContent!.includes('SDK'))
    await act(async () => container.querySelector<HTMLButtonElement>('.confirm-dialog-confirm')!.click())
    assert.deepEqual(submitted, [['antigravity', {version:'1.2.0',rollback:false,accept_third_party_terms:false}]])
  } finally {
    Object.assign(engineApi, originals)
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('Tau stays uninstalled until the user confirms its optional runtime installation', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = { list: engineApi.list, executionConfig: engineApi.executionConfig,
    runtime: engineApi.runtime, runtimeOperation: engineApi.runtimeOperation,
    startRuntimeOperation: engineApi.startRuntimeOperation }
  const submitted: unknown[] = []
  engineApi.list = async () => ({ engines: [{ id:'tau', installed:false,
    runtime_manageable:true, installable:false, config:null } as EngineInfo] })
  engineApi.executionConfig = async () => ({ engine: '' })
  engineApi.runtimeOperation = async () => null
  engineApi.runtime = async () => ({ engine_id:'tau', current_version:null, default_version:'0.4.12',
    versions:[{version:'0.4.12',size_bytes:1024,prerelease:false}], history:[], requires_terms:false,
    requires_restart:false, configured_path:null, rollback_version:null, minimum_version:'0', size_scope:'primary_package',
    terms_url:null, error:null })
  engineApi.startRuntimeOperation = async (id, input) => {
    submitted.push([id, input])
    return {id:'op',engine_id:id,status:'failed',stage:'failed',message:'fixture',target_version:'0.4.12'} as import('../src/api/client').EngineRuntimeOperation
  }
  try {
    await act(async () => root.render(<I18nProvider><EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" /></I18nProvider>))
    const card = container.querySelector('[data-engine-id="tau"]')!
    assert.equal(submitted.length, 0)
    assert.match(card.textContent || '', /Tau/)
    assert.equal(card.getAttribute('data-available'), 'true')
    await act(async () => card.querySelector<HTMLButtonElement>('.engine-settings-runtime-toggle')!.click())
    assert.equal(card.querySelector<HTMLSelectElement>('select')!.value, '0.4.12')
    await act(async () => card.querySelector<HTMLButtonElement>('.engine-runtime-action-buttons > .btn-primary')!.click())
    assert.ok(container.querySelector('[role="dialog"]'))
    await act(async () => container.querySelector<HTMLButtonElement>('.confirm-dialog-confirm')!.click())
    assert.deepEqual(submitted, [['tau', {version:'0.4.12',rollback:false,accept_third_party_terms:false}]])
  } finally {
    Object.assign(engineApi, originals)
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('Antigravity ACP refreshes models and persist a selected model', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = { list: engineApi.list, executionConfig: engineApi.executionConfig,
    models: engineApi.models, setDefaultModel: engineApi.setDefaultModel, test: engineApi.test }
  const calls: unknown[] = []
  const saved: unknown[] = []
  engineApi.list = async () => ({ engines: ['antigravity'].map(id => ({
    id, installed: true, configured: true, enabled: true, verified: true,
    config: null,
  } as EngineInfo)) })
  engineApi.executionConfig = async () => ({ engine: '' })
  engineApi.models = async (engine, provider = '', refresh = false) => {
    calls.push([engine, refresh])
    return {engine_id:engine, models: refresh ? [{id:'gemini-fixture',label:'Gemini Fixture'}] : [], default_model:'',error:null}
  }
  engineApi.setDefaultModel = async (engine, model) => {
    saved.push([engine,model])
    return {engine_id:engine,default_model:model,saved:true}
  }
  engineApi.test = async (engine_id, _config, model) => {
    assert.equal(model, 'gemini-fixture')
    assert.deepEqual(saved, [])
    return { engine_id, success: true, message: 'ok', duration_ms: 1 }
  }
  try {
    await act(async () => root.render(<I18nProvider><EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" /></I18nProvider>))
    assert.deepEqual(calls, [])
    for (const engine of ['antigravity']) {
      const card = container.querySelector<HTMLElement>(`[data-engine-id="${engine}"]`)!
      await act(async () => card.querySelector<HTMLButtonElement>('.engine-settings-config-button')!.click())
      const refresh = [...container.querySelectorAll<HTMLButtonElement>('.engine-settings-small-action')].find(button => /刷新|Refresh/.test(button.textContent || ''))!
      assert.ok(refresh, container.innerHTML)
      await act(async () => refresh.click())
      const select = container.querySelector<HTMLSelectElement>(`#default-model-${engine}`)!
      assert.equal(select.querySelector('option[value="gemini-fixture"]')?.textContent, 'Gemini Fixture')
      await act(async () => {
        select.value = 'gemini-fixture'
        select.dispatchEvent(new window.Event('change', {bubbles:true}))
      })
      assert.equal(container.querySelector<HTMLSelectElement>(`#default-model-${engine}`)!.value, 'gemini-fixture')
      assert.deepEqual(saved, [])
      await act(async () => card.querySelector<HTMLButtonElement>('.engine-settings-test-button')!.click())
      await act(async () => container.querySelector<HTMLButtonElement>('.engine-config-dialog-actions .btn-primary')!.click())
    }
    assert.deepEqual(saved, [['antigravity','gemini-fixture']])
    assert.equal(calls.length, 2)
  } finally {
    Object.assign(engineApi, originals)
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('Pydantic AI keeps engine controls without a separate skills and MCP viewer', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const originalList = engineApi.list, originalExecutionConfig = engineApi.executionConfig, originalModels = engineApi.models
  engineApi.list = async () => ({ engines: [{ id: 'pydantic_ai', name: 'Pydantic AI', installed: true,
    config: { fields: [], step_fields: [], values: {}, secrets: {} } } as EngineInfo] })
  engineApi.executionConfig = async () => ({ engine: '' })
  engineApi.models = async () => ({ engine_id: 'pydantic_ai', models: [], default_model: '', error: null })
  try {
    await act(async () => root.render(<I18nProvider><EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" /></I18nProvider>))
    assert.match(document.body.textContent!, /Pydantic AI/)
    const buttons = [...document.querySelectorAll('button')].map(button => button.textContent?.trim())
    assert.equal(document.querySelectorAll('.engine-settings-test-button').length, 1, 'retain only the engine connection test')
    assert.ok(!buttons.includes('查看技能与 MCP'))
    assert.ok(document.querySelector('.engine-capabilities-overlay') === null)
    assert.equal(document.querySelector('.engine-config-dialog') === null, true, 'the config dialog stays closed until requested')
    await act(async () => document.querySelector<HTMLButtonElement>('.engine-settings-config-button')!.click())
    const save = document.querySelector('.engine-config-dialog-actions .btn-primary')
    assert.ok(save, 'save belongs to the config dialog footer')
    assert.ok(document.querySelector('.engine-config-dialog') !== null)
  } finally {
    engineApi.list = originalList; engineApi.executionConfig = originalExecutionConfig; engineApi.models = originalModels
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('provider drafts replace model options and ignore late responses', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = { list: engineApi.list, executionConfig: engineApi.executionConfig, models: engineApi.models,
    loginStatus: engineApi.loginStatus, test: engineApi.test, saveConfig: engineApi.saveConfig }
  let tested: unknown
  const loginReads: string[] = []
  engineApi.loginStatus = async id => { loginReads.push(id); return {
    id: 'previous-login', phase: 'succeeded', authorization_url: null, error: null,
    authenticated: true, login_method: 'device_code',
  } }
  const calls: unknown[] = []
  let newProviderReads = 0
  let savedModel = ''
  let finishSlow!: (result: EngineModelsResult) => void
  const result = (provider: string): EngineModelsResult => ({
    engine_id: 'codex', models: [
      { id: `${provider}-model`, label: `${provider} model`, description: null },
      { id: `${provider}-unnamed`, label: null as unknown as string, description: null },
      { id: `${provider}-blank`, label: '   ', description: null },
    ],
    default_model: savedModel, error: null,
  })
  const item = {
    id: 'codex', installed: true, supports_login: true, supports_provider: true, provider_protocols: ['openai'],
    config: {
      fields: [{ key: 'provider_id', label: '供应商', type: 'select', required: false,
        placeholder: '', help: '', default: '', sensitive: false, confirm_values: [],
        options: ['saved', 'slow', 'new'].map((value) => ({ value, label: value })) }],
      step_fields: [], values: { provider_id: 'saved' }, secrets: {},
    },
  } as EngineInfo
  engineApi.list = async () => ({ engines: [structuredClone(item)] })
  engineApi.test = async (id, input) => {
    tested = input
    return {engine_id:id,success:true,message:'ok',duration_ms:1,engine:structuredClone(item)}
  }
  engineApi.saveConfig = async (id, input) => {
    assert.equal(input.values.provider_id, 'saved')
    assert.equal(input.model, 'typed-model')
    savedModel = input.model
    return { ...item.config!, engine_id: id, saved: true, installed: true, configured: true,
      engine: { ...item, default_model: 'typed-model' } }
  }
  engineApi.executionConfig = async () => ({ engine: '' })
  engineApi.models = async (_engine, provider = '', refresh = false) => {
    calls.push([provider, refresh])
    if (provider === 'slow') return new Promise((resolve) => { finishSlow = resolve })
    if (provider === 'new') {
      if (!refresh) return result('cached')
      return result(++newProviderReads === 1 ? 'new' : 'refreshed')
    }
    return result(provider || 'native')
  }
  invalidateEngineModels('codex')
  const options = () => Array.from(container.querySelector<HTMLSelectElement>('#default-model-codex')!.options).map((option) => option.value)
  const choose = async (provider: string) => {
    await act(async () => {
      const select = container.querySelector<HTMLSelectElement>('#engine-config-codex-provider_id')!
      select.value = provider
      select.dispatchEvent(new window.Event('change', { bubbles: true }))
    })
  }
  try {
    await act(async () => root.render(<I18nProvider><EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" /></I18nProvider>))
    assert.deepEqual(calls, [], 'mounting must preserve the saved provider without fetching')
    await act(async () => { container.querySelector<HTMLButtonElement>('.engine-settings-config-button')!.click() })
    assert.deepEqual(calls, [['saved', false]])
    assert.equal(container.querySelector('.engine-login-control') === null, true)
    assert.deepEqual(loginReads, [], 'selected supplier must not read native login state')
    assert.ok(options().includes('saved-model'))
    assert.equal(container.querySelector('option[value="saved-unnamed"]')?.textContent, 'saved-unnamed')
    assert.equal(container.querySelector('option[value="saved-blank"]')?.textContent, 'saved-blank')
    await fetchEngineModels('codex', false, 'new')
    await choose('slow')
    assert.equal(container.querySelector<HTMLSelectElement>('#default-model-codex')!.disabled, true)
    assert.ok(!options().includes('saved-model'))
    await choose('new')
    assert.ok(options().includes('new-model'))
    assert.ok(!options().includes('cached-model'))
    await act(async () => {
      const refresh = Array.from(container.querySelectorAll<HTMLButtonElement>('.engine-settings-small-action'))
        .find((button) => /刷新/.test(button.textContent || ''))!
      refresh.click()
    })
    assert.deepEqual(calls.at(-1), ['new', true])
    await act(async () => { finishSlow(result('slow')) })
    assert.ok(options().includes('refreshed-model'))
    assert.ok(!options().includes('slow-model'))
    await choose('')
    assert.equal(container.querySelector<HTMLSelectElement>('#engine-config-codex-provider_id')!.value, '', 'completed login must not reset the supplier draft')
    assert.ok(options().includes('native-model'))
    assert.equal(container.querySelectorAll('.engine-login-control').length, 1)
    const login = container.querySelector('.engine-login-control')!
    assert.equal(login.querySelector('#engine-config-codex-provider_id') !== null, true)
    assert.equal(login.querySelector('.engine-login-title') === null, true)
    assert.equal(login.querySelector('.engine-login-status') === null, true)
    assert.deepEqual(loginReads, ['codex'])
    await act(async () => container.querySelector<HTMLButtonElement>('.engine-settings-test-button')!.click())
    assert.equal((tested as {values: Record<string,string>}).values.provider_id, '')
    assert.equal(container.querySelector<HTMLSelectElement>('#engine-config-codex-provider_id')!.value, '', 'test result must not replace the unsaved supplier')
    await choose('saved')
    assert.ok(options().includes('saved-model'))
    assert.equal(container.querySelector('.engine-login-control') === null, true)
    assert.deepEqual(calls, [['saved', false], ['new', false], ['slow', true], ['new', true], ['new', true], ['', false], ['saved', true]])
    await act(async () => {
      const select = container.querySelector<HTMLSelectElement>('#default-model-codex')!
      select.value = '__custom__'
      select.dispatchEvent(new window.Event('change', { bubbles: true }))
    })
    await act(async () => {
      const input = container.querySelector<HTMLInputElement>('#custom-model-codex')!
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(input, 'typed-model')
      input.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    await act(async () => container.querySelector<HTMLButtonElement>('.engine-config-dialog-actions .btn-primary')!.click())
    assert.equal(container.querySelector<HTMLInputElement>('#custom-model-codex')?.value, 'typed-model')
  } finally {
    Object.assign(engineApi, originals)
    invalidateEngineModels('codex')
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('engine catalog loads once while hidden and refreshes after provider changes', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalList = engineApi.list
  const originalExecutionConfig = engineApi.executionConfig
  let loads = 0
  engineApi.list = async () => { loads += 1; return { engines: [] } }
  engineApi.executionConfig = async () => ({ engine: '' })
  const render = async (hidden: boolean, refreshRevision: number) => {
    await act(async () => root.render(<I18nProvider><EngineSettingsPanel
      hidden={hidden} refreshRevision={refreshRevision} preferredProviderProtocol=""
    /></I18nProvider>))
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })
  }
  try {
    await render(true, 0)
    assert.equal(loads, 1)
    await render(false, 0)
    assert.equal(loads, 1)
    await render(false, 1)
    assert.equal(loads, 2)
  } finally {
    engineApi.list = originalList
    engineApi.executionConfig = originalExecutionConfig
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})


test('visibility switch saves and refreshes the full settings catalog', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const originalList = engineApi.list
  const originalConfig = engineApi.executionConfig
  const originalVisibility = engineApi.setVisibility
  const item = { id: 'codex', enabled: false, installed: false, configured: false, verified: false, built_in: false, config: null, installable: false, updatable: false } as import('../src/api/client').EngineInfo
  const calls: unknown[] = []
  engineApi.list = async () => ({ engines: [item] })
  engineApi.executionConfig = async () => ({ engine: '' })
  engineApi.setVisibility = async (id, enabled) => {
    calls.push([id, enabled])
    return { engines: [{ ...item, enabled }] }
  }
  try {
    await act(async () => root.render(<I18nProvider><EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" /></I18nProvider>))
    const toggle = document.querySelector('.engine-settings-visibility [role="switch"]') as HTMLButtonElement
    assert.equal(toggle.getAttribute('aria-checked'), 'false')
    await act(async () => { toggle.click() })
    assert.deepEqual(calls, [['codex', true]])
    assert.equal(document.querySelector('.engine-settings-visibility [role="switch"]')?.getAttribute('aria-checked'), 'true')
  } finally {
    engineApi.list = originalList
    engineApi.executionConfig = originalConfig
    engineApi.setVisibility = originalVisibility
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})


function LiveEngineSelector() {
  const engines = useCoordinatorEngines()
  return <EngineSelect engines={engines} value="" onChange={() => {}} requireCoordinator />
}

test('rescan publishes a newly registered custom engine to an already open selector', async () => {
  const { window, document } = installDomEnvironment()
  resetEngineAvailabilityStoreForTests()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const originals = { list: engineApi.list, refresh: engineApi.refresh, executionConfig: engineApi.executionConfig }
  const custom = { id: 'example_custom', name: 'Example custom', custom: true,
    installed: true, configured: true, verified: true, enabled: true,
    supports_coordinator: true, mode: 'sdk', config: null } as EngineInfo
  engineApi.list = async () => ({ engines: [] })
  engineApi.refresh = async () => ({ engines: [custom] })
  engineApi.executionConfig = async () => ({ engine: '' })
  try {
    await act(async () => root.render(<I18nProvider>
      <LiveEngineSelector />
      <EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" />
    </I18nProvider>))
    assert.equal(document.querySelector('option[value="example_custom"]'), null)
    await act(async () => {
      (document.querySelector('.engine-settings-header > button') as HTMLButtonElement).click()
    })
    const option = document.querySelector('option[value="example_custom"]')
    assert.ok(option, '已打开的选择框应立即显示新自定义引擎')
    assert.equal(option.hasAttribute('disabled'), false)
  } finally {
    engineApi.list = originals.list
    engineApi.refresh = originals.refresh
    engineApi.executionConfig = originals.executionConfig
    await act(async () => root.unmount())
    resetEngineAvailabilityStoreForTests()
    await window.happyDOM.close()
  }
})


test('card order is partitioned on entry and frozen through saves, refreshes and rerenders', async () => {
  const { window } = installDomEnvironment()
  let root = createRoot(document.body.appendChild(document.createElement('div')))
  const originals = { list: engineApi.list, refresh: engineApi.refresh,
    executionConfig: engineApi.executionConfig, setVisibility: engineApi.setVisibility }
  let catalog = [
    { id: 'codex', enabled: true },
    { id: 'claude', enabled: false },
    { id: 'pydantic_ai' },
    { id: 'antigravity', enabled: false },
  ].map(item => ({ ...item, installed: false, config: null } as EngineInfo))
  engineApi.list = async () => ({ engines: catalog.map(item => ({ ...item })) })
  engineApi.refresh = async () => ({ engines: [...catalog].reverse().map(item => ({ ...item })) })
  engineApi.executionConfig = async () => ({ engine: '' })
  engineApi.setVisibility = async (id, enabled) => {
    catalog = catalog.map(item => item.id === id ? { ...item, enabled } : item)
    return { engines: catalog.map(item => ({ ...item })) }
  }
  const render = async (hidden = false, revision = 0) => {
    await act(async () => root.render(<I18nProvider><EngineSettingsPanel
      hidden={hidden} refreshRevision={revision} preferredProviderProtocol=""
    /></I18nProvider>))
  }
  const ids = () => Array.from(document.querySelectorAll('[data-engine-id]'), card => card.getAttribute('data-engine-id'))
  const toggle = async (id: string) => {
    await act(async () => document.querySelector<HTMLButtonElement>(`[data-engine-id="${id}"] [role="switch"]`)!.click())
  }
  try {
    await render(true)
    await render()
    const initial = ['pydantic_ai', 'codex', 'claude', 'antigravity']
    assert.deepEqual(ids(), initial)
    const claudeCard = document.querySelector('[data-engine-id="claude"]')
    await toggle('claude')
    await toggle('codex')
    assert.deepEqual(ids(), initial)
    assert.equal(document.querySelector('[data-engine-id="claude"]') === claudeCard, true)
    assert.equal(document.querySelector('[data-engine-id="claude"] [role="switch"]')?.getAttribute('aria-checked'), 'true')
    await render()
    await render(false, 1)
    await act(async () => document.querySelector<HTMLButtonElement>('.engine-settings-header > button')!.click())
    assert.deepEqual(ids(), initial)
    await render(true, 1)
    await render(false, 1)
    assert.deepEqual(ids(), ['pydantic_ai', 'claude', 'codex', 'antigravity'])
    await act(async () => root.unmount())
    root = createRoot(document.body.appendChild(document.createElement('div')))
    await act(async () => root.render(<I18nProvider><EngineSettingsPanel
      hidden={false} refreshRevision={0} preferredProviderProtocol=""
    /></I18nProvider>))
    assert.deepEqual(ids(), ['pydantic_ai', 'claude', 'codex', 'antigravity'])
  } finally {
    Object.assign(engineApi, originals)
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('engine test failure renders clickable verification link without toggling the card', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = {
    list: engineApi.list,
    executionConfig: engineApi.executionConfig,
    test: engineApi.test,
  }
  const verifyUrl = 'https://accounts.google.com/v3/signin/continue?plt=tok123&sarp=1'
  engineApi.list = async () => ({
    engines: [{ id: 'antigravity', installed: true, enabled: true, config: null } as EngineInfo],
  })
  engineApi.executionConfig = async () => ({ engine: 'antigravity' })
  engineApi.test = async () => ({
    engine_id: 'antigravity',
    success: false,
    message: `Verification Required: Verify your account to continue.\n${verifyUrl}`,
    duration_ms: 420,
  })
  try {
    await act(async () => root.render(
      <I18nProvider>
        <EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" />
      </I18nProvider>,
    ))
    const card = container.querySelector('[data-engine-id="antigravity"]')!
    const testButton = card.querySelector<HTMLButtonElement>('.engine-settings-test-button')!
    await act(async () => testButton.click())

    const link = card.querySelector<HTMLAnchorElement>('.engine-settings-test-result a')
    assert.equal(Boolean(link), true)
    assert.equal(link?.getAttribute('href'), verifyUrl)
    assert.equal(link?.getAttribute('target'), '_blank')
    assert.equal(link?.getAttribute('rel'), 'noopener noreferrer')

    const summary = card.querySelector<HTMLDivElement>('.engine-settings-card-summary')!
    assert.equal(summary.getAttribute('aria-expanded'), 'false')
    await act(async () => link!.click())
    assert.equal(summary.getAttribute('aria-expanded'), 'false')
  } finally {
    Object.assign(engineApi, originals)
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('quota login completion clears the cached models and refreshes the engine model list', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = {
    list: engineApi.list,
    executionConfig: engineApi.executionConfig,
    models: engineApi.models,
    quotaLoginStatus: engineApi.quotaLoginStatus,
    startQuotaLogin: engineApi.startQuotaLogin,
  }
  let listCalls = 0
  let configChanged = 0
  const modelCalls: Array<[string, boolean]> = []
  let authenticated = false
  engineApi.list = async () => {
    listCalls += 1
    return {
      engines: [{
        id: 'codebuddy',
        installed: true,
        enabled: true,
        supports_quota_login: true,
        config: null,
      } as EngineInfo],
    }
  }
  engineApi.executionConfig = async () => ({ engine: '' })
  engineApi.models = async (id, _providerId = '', refresh = false) => {
    modelCalls.push([id, refresh])
    return {
      engine_id: id,
      models: authenticated ? [{ id: 'hy4std', label: 'Hy4' }] : [],
      default_model: '',
      error: null,
    }
  }
  engineApi.quotaLoginStatus = async () => ({
    id: 'credits',
    phase: authenticated ? 'succeeded' : 'idle',
    authenticated,
    authorization_url: null,
    error: null,
  })
  engineApi.startQuotaLogin = async () => {
    authenticated = true
    return {
      id: 'credits-login',
      phase: 'succeeded',
      authenticated: true,
      authorization_url: null,
      error: null,
    }
  }
  try {
    await act(async () => root.render(
      <I18nProvider>
        <EngineSettingsPanel
          hidden={false}
          refreshRevision={0}
          preferredProviderProtocol=""
          onConfigurationChanged={() => { configChanged += 1 }}
        />
      </I18nProvider>,
    ))
    const card = container.querySelector('[data-engine-id="codebuddy"]')!
    await act(async () => card.querySelector<HTMLButtonElement>('.engine-settings-config-button')!.click())
    assert.deepEqual(modelCalls, [['codebuddy', false]])
    assert.deepEqual(getCachedEngineModels('codebuddy')?.models, [])

    const loginButton = container.querySelector<HTMLButtonElement>('.engine-login-control button')!
    assert.equal(loginButton.textContent, '登录积分账号')
    await act(async () => loginButton.click())
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })

    assert.equal(listCalls, 2)
    assert.equal(configChanged, 1)
    assert.deepEqual(modelCalls, [['codebuddy', false], ['codebuddy', true]])
    assert.deepEqual(getCachedEngineModels('codebuddy')?.models.map((item) => item.id), ['hy4std'])
    const options = [...container.querySelectorAll<HTMLOptionElement>('#default-model-codebuddy option')].map((o) => o.value)
    assert.equal(options.includes('hy4std'), true)
  } finally {
    Object.assign(engineApi, originals)
    invalidateEngineModels('codebuddy')
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('passing engine test refreshes native models only when cache is empty', async () => {
  invalidateEngineModels('grok_build')
  invalidateEngineModels('antigravity')
  invalidateEngineModels('codebuddy')
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = {
    list: engineApi.list,
    executionConfig: engineApi.executionConfig,
    models: engineApi.models,
    test: engineApi.test,
  }
  const modelCalls: Array<[string, boolean]> = []
  engineApi.list = async () => ({
    engines: [
      { id: 'grok_build', installed: true, enabled: true, config: null },
      { id: 'antigravity', installed: true, enabled: true, config: null },
      { id: 'codebuddy', installed: true, enabled: true, config: null },
    ] as EngineInfo[],
  })
  engineApi.executionConfig = async () => ({ engine: '' })
  engineApi.models = async (id, _providerId = '', refresh = false) => {
    modelCalls.push([id, refresh])
    if (id === 'grok_build') {
      return {
        engine_id: id,
        models: refresh ? [{ id: 'grok-4', label: 'Grok 4' }] : [],
        default_model: '',
        error: null,
      }
    }
    if (id === 'antigravity') {
      return {
        engine_id: id,
        models: [{ id: 'gemini-3', label: 'Gemini 3' }],
        default_model: '',
        error: null,
      }
    }
    return { engine_id: id, models: [], default_model: '', error: null }
  }
  engineApi.test = async (id) => ({
    engine_id: id,
    success: id !== 'codebuddy',
    message: id === 'codebuddy' ? 'auth failed' : 'ok',
    duration_ms: 120,
  })
  try {
    await act(async () => root.render(
      <I18nProvider>
        <EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" />
      </I18nProvider>,
    ))
    // Simulate a chat page having cached an empty list for grok_build under a project scope.
    await fetchEngineModels('grok_build', false, '', 'proj-1')
    assert.deepEqual(getCachedEngineModels('grok_build', '', 'proj-1')?.models, [])
    modelCalls.length = 0

    // 1. Collapsed native engine with empty cache: test pass triggers refresh=true and clears stale chat cache.
    const grokCard = container.querySelector('[data-engine-id="grok_build"]')!
    await act(async () => grokCard.querySelector<HTMLButtonElement>('.engine-settings-test-button')!.click())
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })
    assert.deepEqual(modelCalls, [['grok_build', false], ['grok_build', true]])
    assert.equal(getCachedEngineModels('grok_build', '', 'proj-1'), null)
    assert.deepEqual(getCachedEngineModels('grok_build')?.models.map((item) => item.id), ['grok-4'])

    // 2. Collapsed native engine with existing cache: test pass reads cache and skips refresh=true.
    modelCalls.length = 0
    const agCard = container.querySelector('[data-engine-id="antigravity"]')!
    await act(async () => agCard.querySelector<HTMLButtonElement>('.engine-settings-test-button')!.click())
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })
    assert.deepEqual(modelCalls, [['antigravity', false]])

    // 3. Failed test does not fetch models.
    modelCalls.length = 0
    const cbCard = container.querySelector('[data-engine-id="codebuddy"]')!
    await act(async () => cbCard.querySelector<HTMLButtonElement>('.engine-settings-test-button')!.click())
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })
    assert.deepEqual(modelCalls, [])
  } finally {
    Object.assign(engineApi, originals)
    invalidateEngineModels('grok_build')
    invalidateEngineModels('antigravity')
    invalidateEngineModels('codebuddy')
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('non-connection fields like permission mode do not turn a verified engine into needs-test', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = {
    list: engineApi.list,
    executionConfig: engineApi.executionConfig,
    models: engineApi.models,
  }
  const item = {
    id: 'codebuddy',
    installed: true,
    configured: true,
    enabled: true,
    verified: true,
    config: {
      fields: [
        {
          key: 'provider_id',
          label: '供应商',
          type: 'select',
          required: false,
          placeholder: '沿用引擎本机配置',
          help: '',
          default: '',
          sensitive: false,
          confirm_values: [],
          affects_connection: true,
          options: [
            { value: 'acct-1', label: '账号一' },
            { value: 'acct-2', label: '账号二' },
          ],
        },
        {
          key: 'permission_mode',
          category: 'mode',
          label: '权限模式',
          type: 'select',
          required: true,
          placeholder: '',
          help: '',
          default: 'default',
          sensitive: false,
          confirm_values: ['bypassPermissions'],
          affects_connection: false,
          options: [
            { value: 'default', label: '标准' },
            { value: 'auto', label: '自动审查' },
          ],
        },
        {
          key: 'thinking_effort',
          label: '思考强度',
          type: 'select',
          required: false,
          placeholder: '',
          help: '',
          default: '',
          sensitive: false,
          confirm_values: [],
          affects_connection: false,
          options: [
            { value: 'medium', label: '中' },
            { value: 'high', label: '高' },
          ],
        },
      ],
      step_fields: [],
      values: { provider_id: 'acct-1', permission_mode: 'default', thinking_effort: 'medium' },
      secrets: {},
    },
  } as EngineInfo
  engineApi.list = async () => ({ engines: [structuredClone(item)] })
  engineApi.executionConfig = async () => ({ engine: '' })
  engineApi.models = async (id) => ({ engine_id: id, models: [], default_model: '', error: null })
  const statusState = () =>
    container.querySelector('[data-engine-id="codebuddy"] .engine-settings-status')?.getAttribute('data-state')
  const changeSelect = async (selector: string, value: string) => {
    await act(async () => {
      const select = container.querySelector<HTMLSelectElement>(selector)!
      select.value = value
      select.dispatchEvent(new window.Event('change', { bubbles: true }))
    })
  }
  try {
    await act(async () => root.render(
      <I18nProvider>
        <EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" />
      </I18nProvider>,
    ))
    assert.equal(statusState(), 'verified')
    await act(async () => container.querySelector<HTMLButtonElement>('.engine-settings-config-button')!.click())

    await changeSelect('#engine-config-codebuddy-permission_mode', 'auto')
    assert.equal(statusState(), 'verified', 'changing permission_mode must not mark engine as needs-test')

    await changeSelect('#engine-config-codebuddy-thinking_effort', 'high')
    assert.equal(statusState(), 'verified', 'changing non-connection behavior field must not mark engine as needs-test')

    await changeSelect('#engine-config-codebuddy-provider_id', 'acct-2')
    assert.equal(statusState(), 'needs-test', 'changing provider_id must mark engine as needs-test')

    await changeSelect('#engine-config-codebuddy-provider_id', 'acct-1')
    assert.equal(statusState(), 'verified', 'restoring provider_id must restore verified status')
  } finally {
    Object.assign(engineApi, originals)
    invalidateEngineModels('codebuddy')
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})
