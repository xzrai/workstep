import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test, { beforeEach } from 'node:test'
import { readFile } from 'node:fs/promises'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import ProviderSavedModels from '../src/components/ProviderSavedModels'
import ProviderSettings from '../src/pages/ProviderSettings'
import { engineApi, providerApi, type ProviderInfo, type QuotaResult } from '../src/api/client'
import type { ProviderProtocolModels } from '../src/utils/providerModels'

const groups: ProviderProtocolModels[] = [
  { protocol: 'openai_chat_completions', fetchedAt: null, models: [
    { id: 'shared', label: 'Chat model', description: 'Chat description' },
    { id: 'chat-only', label: 'Chat only' },
  ] },
  { protocol: 'openai_responses', fetchedAt: null, models: [
    { id: 'shared', label: 'Responses model' },
    { id: 'response-only', label: '' },
  ] },
]

beforeEach(() => useLocaleStore.getState().setLocale('zh-CN'))

test('saved model details stack above the settings overlay regardless of stylesheet order', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const baseCss = await readFile(new URL('../src/index.css', import.meta.url), 'utf8')
  const baseOverlay = baseCss.match(/\.modal-overlay\s*\{[^}]+\}/)?.[0]
  assert.ok(baseOverlay)
  const modelCss = await readFile(new URL('../src/components/ProviderSavedModels.css', import.meta.url), 'utf8')
  const settingsCss = await readFile(new URL('../src/pages/SettingsPage.css', import.meta.url), 'utf8')
  const style = document.head.appendChild(document.createElement('style'))
  try {
    await act(async () => root.render(<I18nProvider><div className="modal-overlay settings-dialog-overlay">
      <ProviderSavedModels providerName="Demo" groups={groups} protocolLabel={(protocol) => protocol} />
    </div></I18nProvider>))
    await act(async () => container.querySelector<HTMLButtonElement>('button[aria-haspopup="dialog"]')!.click())
    const settings = container.querySelector<HTMLElement>('.settings-dialog-overlay')!
    const details = document.body.querySelector<HTMLElement>('.provider-saved-models-overlay')!
    for (const css of [`${baseOverlay}\n${settingsCss}\n${modelCss}`, `${modelCss}\n${baseOverlay}\n${settingsCss}`]) {
      style.textContent = css
      assert.ok(Number(window.getComputedStyle(details).zIndex) > Number(window.getComputedStyle(settings).zIndex), 'model details must be above settings')
    }
  } finally {
    await act(async () => root.unmount())
    style.remove()
    container.remove()
    await window.happyDOM.close()
  }
})

test('saved models show only a deduplicated count until opened, then preserve protocol groups', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><ProviderSavedModels
      providerName="Demo provider" groups={groups}
      protocolLabel={(protocol) => protocol}
    /></I18nProvider>))
    const trigger = container.querySelector<HTMLButtonElement>('button[aria-haspopup="dialog"]')
    assert.ok(trigger)
    assert.match(trigger.textContent ?? '', /3/)
    assert.ok(container.querySelector('[role="list"]') === null)
    assert.doesNotMatch(container.textContent ?? '', /Chat model|chat-only/)
    trigger.focus()
    await act(async () => trigger.click())
    const dialog = document.body.querySelector('[role="dialog"]')
    assert.ok(dialog)
    assert.match(dialog.getAttribute('aria-label') ?? '', /Demo provider/)
    assert.ok(container.querySelector('[role="dialog"]') === null, 'portal avoids disabled-card opacity')
    const lists = dialog.querySelectorAll('[data-model-protocol]')
    assert.equal(lists.length, 2)
    assert.match(lists[0].textContent ?? '', /shared/)
    assert.match(lists[1].textContent ?? '', /shared/)
    assert.match(lists[1].textContent ?? '', /response-only/)
    assert.ok(dialog.querySelector('input[type="checkbox"]') === null, 'details are read-only')
    assert.equal(dialog.querySelector('[title="Chat description"] button')?.textContent, 'shared')
    await act(async () => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })))
    assert.ok(document.body.querySelector('[role="dialog"]') === null)
    assert.ok(document.activeElement === trigger)
    await act(async () => trigger.click())
    await act(async () => document.body.querySelector('[role="dialog"]')!.dispatchEvent(new MouseEvent('mousedown', { bubbles: true })))
    assert.ok(document.body.querySelector('[role="dialog"]') === null)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('model tags wrap horizontally and copy the canonical model name with success and failure feedback', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const copied: string[] = []
  let fail = false
  Object.defineProperty(window.navigator, 'clipboard', { configurable: true, value: {
    writeText: async (value: string) => { if (fail) throw new Error('denied'); copied.push(value) },
  } })
  const style = document.head.appendChild(document.createElement('style'))
  style.textContent = await readFile(new URL('../src/components/ProviderSavedModels.css', import.meta.url), 'utf8')
  try {
    await act(async () => root.render(<I18nProvider><ProviderSavedModels
      providerName="Demo" groups={groups} protocolLabel={(protocol) => protocol}
    /></I18nProvider>))
    await act(async () => container.querySelector<HTMLButtonElement>('button[aria-haspopup="dialog"]')!.click())
    const dialog = document.body.querySelector('[role="dialog"]')!
    const list = dialog.querySelector<HTMLElement>('.provider-saved-models-list')!
    assert.equal(window.getComputedStyle(list).display, 'flex')
    assert.equal(window.getComputedStyle(list).flexWrap, 'wrap')
    const tags = dialog.querySelectorAll<HTMLButtonElement>('.provider-saved-models-tag')
    assert.equal(tags.length, 4)
    assert.equal(tags[0].textContent, 'shared')
    await act(async () => tags[0].click())
    assert.deepEqual(copied, ['shared'], 'copy the actual model name, not its display alias')
    assert.match(dialog.querySelector('[role="status"]')?.textContent ?? '', /(?:Copied|已复制).*shared/)
    await act(async () => tags[1].click())
    assert.deepEqual(copied, ['shared', 'chat-only'])
    assert.match(dialog.querySelector('[role="status"]')?.textContent ?? '', /chat-only/)
    fail = true
    await act(async () => tags[3].click())
    const failure = dialog.querySelector('[role="alert"]')
    assert.ok(failure)
    assert.match(failure.textContent ?? '', /response-only/)
    assert.doesNotMatch(failure.textContent ?? '', /Copied|已复制/)
    assert.deepEqual(copied, ['shared', 'chat-only'])
  } finally {
    await act(async () => root.unmount())
    style.remove()
    container.remove()
    await window.happyDOM.close()
  }
})

test('empty saved model groups do not offer an empty details dialog', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><ProviderSavedModels
      providerName="Empty" groups={[]} protocolLabel={(protocol) => protocol}
    /></I18nProvider>))
    assert.ok(container.querySelector('button') === null)
    assert.ok(document.body.querySelector('[role="dialog"]') === null)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('provider page opens saved details without refreshing models or changing discovery controls', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalList = providerApi.list
  const originalModels = providerApi.models
  const originalPreview = providerApi.previewModels
  const provider: ProviderInfo = {
    id: 'demo', name: 'Demo', type: 'custom', protocol: 'openai_chat_completions',
    protocols: groups.map((group) => group.protocol), base_url: 'https://example.test/v1',
    api_key: '', has_key: true, enabled: false, verified: false, created_at: '',
    model_count: 3, models_fetched_at: '2026-10-01T00:00:00Z',
  }
  let reads = 0
  let previews = 0
  providerApi.list = async () => ({ providers: [provider], types: [] })
  providerApi.models = async (_id, _refresh, protocol) => {
    reads += 1
    return { provider_id: provider.id, models: groups.find((group) => group.protocol === protocol)!.models, fetched_at: provider.models_fetched_at }
  }
  providerApi.previewModels = async () => {
    previews += 1
    return { provider_id: provider.id, models: groups[0].models, fetched_at: null }
  }
  try {
    await act(async () => root.render(<I18nProvider><ProviderSettings /></I18nProvider>))
    assert.equal(reads, 2)
    const card = container.querySelector('[data-provider-id="demo"]')
    assert.ok(card)
    assert.doesNotMatch(card.textContent ?? '', /Chat model|Responses model/)
    assert.equal(Boolean(card.querySelector('.provider-settings-model-status--success')), false)
    const count = card.querySelector<HTMLButtonElement>('.provider-saved-models-count')
    assert.ok(count)
    await act(async () => count.click())
    assert.ok(document.body.querySelector('[role="dialog"]'))
    assert.equal(reads, 2)
    assert.equal(previews, 0)
    await act(async () => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })))
    const fetch = Array.from(card.querySelectorAll<HTMLButtonElement>('.provider-settings-card-actions button'))
      .find((button) => button.textContent?.includes('获取模型'))
    assert.ok(fetch)
    await act(async () => fetch.click())
    assert.equal(previews, 2)
    assert.ok(document.body.querySelector('input[type="checkbox"]'), 'discovery still offers the original selection dialog')
  } finally {
    providerApi.list = originalList
    providerApi.models = originalModels
    providerApi.previewModels = originalPreview
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('managed provider badge follows the latest multi-protocol connection test', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = { list: providerApi.list, models: providerApi.models, test: providerApi.test }
  const provider: ProviderInfo = {
    id: 'managed-test', name: 'Managed Demo', type: 'custom', protocol: 'openai_chat_completions',
    protocols: groups.map((group) => group.protocol), base_url: 'https://example.test/v1',
    api_key: '', has_key: true, enabled: true, verified: false, managed: true, created_at: '',
    model_count: 0, models_fetched_at: null, test_success: null,
  }
  let failedProtocol = ''
  const results = new Map<string, boolean>()
  const protocols: string[] = []
  let listReads = 0
  providerApi.list = async () => {
    listReads++
    return { providers: [{ ...provider }], types: [] }
  }
  providerApi.models = async () => ({ provider_id: provider.id, models: [], fetched_at: null })
  providerApi.test = async (id, protocol) => {
    assert.equal(id, provider.id)
    protocols.push(protocol ?? '')
    const success = protocol !== failedProtocol
    results.set(protocol ?? '', success)
    const test_success = [...results.values()].includes(false) ? false : results.size === provider.protocols.length ? true : null
    provider.test_success = test_success
    provider.verified = test_success === true
    return { provider_id: id, success, test_success, message: success ? '连接成功' : '连接失败', duration_ms: 1 }
  }
  const locale = useLocaleStore.getState().locale
  try {
    useLocaleStore.getState().setLocale('zh-CN')
    await act(async () => root.render(<I18nProvider><ProviderSettings /></I18nProvider>))
    const card = container.querySelector('[data-provider-id="managed-test"]')!
    const badge = () => card.querySelector('.provider-settings-badge')?.textContent
    const testButton = Array.from(card.querySelectorAll('button'))
      .find((button) => button.textContent?.includes('测试连接'))!
    assert.equal(badge(), '待测试')
    await act(async () => testButton.click())
    assert.equal(badge(), '已验证')
    assert.deepEqual(protocols, provider.protocols)
    assert.match(card.querySelector('[role="status"]')?.textContent ?? '', /连接成功/)

    failedProtocol = 'openai_responses'
    await act(async () => testButton.click())
    assert.equal(badge(), '测试失败')
    assert.match(card.querySelector('[role="status"]')?.textContent ?? '', /连接失败/)
    assert.equal(listReads, 1)
    await act(async () => root.render(null))
    await act(async () => root.render(<I18nProvider><ProviderSettings /></I18nProvider>))
    assert.equal(container.querySelector('.provider-settings-badge')?.textContent, '测试失败')
    assert.equal(listReads, 2)
  } finally {
    Object.assign(providerApi, original)
    await act(async () => root.unmount())
    useLocaleStore.getState().setLocale(locale)
    container.remove()
    await window.happyDOM.close()
  }
})

test('model discovery selects once across protocols and saves each protocol subset', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = { list: providerApi.list, models: providerApi.models,
    previewModels: providerApi.previewModels, saveModelSelection: providerApi.saveModelSelection }
  const provider: ProviderInfo = {
    id: 'demo', name: 'Demo', type: 'custom', protocol: groups[0].protocol,
    protocols: groups.map((group) => group.protocol), base_url: 'https://example.test/v1',
    api_key: '', has_key: true, enabled: true, verified: false, created_at: '',
    model_count: 0, models_fetched_at: null,
  }
  const previews: string[] = []
  const saves: { protocol: string; ids: string[] }[] = []
  providerApi.list = async () => ({ providers: [provider], types: [] })
  providerApi.models = async () => ({ provider_id: provider.id, models: [], fetched_at: null })
  providerApi.previewModels = async (_id, protocol) => {
    previews.push(protocol!)
    return { provider_id: provider.id, models: groups.find((group) => group.protocol === protocol)!.models, fetched_at: null }
  }
  providerApi.saveModelSelection = async (_id, protocol, models) => {
    saves.push({ protocol, ids: models.map((model) => model.id) })
    return { provider_id: provider.id, count: models.length }
  }
  try {
    await act(async () => root.render(<I18nProvider><ProviderSettings /></I18nProvider>))
    const fetch = Array.from(container.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent?.includes('获取模型'))!
    await act(async () => fetch.click())
    assert.deepEqual(previews, groups.map((group) => group.protocol))
    const dialog = document.body.querySelector<HTMLElement>('[role="dialog"]')!
    assert.ok(dialog)
    const checkboxes = [...dialog.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')]
    assert.equal(checkboxes.length, 3, 'shared model appears once across protocols')
    await act(async () => {
      for (const input of checkboxes) {
        if (input !== checkboxes[0]) input.click()
      }
    })
    const confirm = [...dialog.querySelectorAll<HTMLButtonElement>('button')]
      .find((button) => button.classList.contains('btn-primary'))!
    await act(async () => confirm.click())
    assert.deepEqual(saves, groups.map((group) => ({ protocol: group.protocol, ids: ['shared'] })))
    assert.ok(document.body.querySelector('[role="dialog"]') === null, 'confirm closes without reopening for another protocol')
    assert.equal(previews.length, 2, 'confirm never fetches another preview')
  } finally {
    Object.assign(providerApi, originals)
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})


test('provider cards display cached quotas only after authorization and refresh the selected provider', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = { list: providerApi.list, quotas: engineApi.quotas, loginStatus: engineApi.loginStatus }
  const type = 'codex-login'
  const provider = (id: string): ProviderInfo => ({
    id, name: id, type, auth_kind: type, auth_credential: 'login', protocol: '',
    protocols: [], base_url: '', api_key: '', has_key: false, enabled: true,
    verified: false, created_at: '', model_count: 0, models_fetched_at: null,
  })
  const timestamp = 1796000000
  const quota = (id: string, remaining: number): QuotaResult => ({
    engine_id: 'codex', provider_id: id, name: id, supported: true, status: 'ok', collected_at: timestamp,
    quota: { engine_id: 'codex', primary: { used_percent: 100 - remaining, remaining_percent: remaining, window_duration_mins: 300 } },
  })
  providerApi.list = async () => ({
    providers: [provider('work'), provider('personal'), provider('waiting'), provider('signed-out')],
    types: [{id: type, label: 'Codex', default_protocols: [], auth_credential: 'login', engine_ids: ['codex'], quota_engine_id: 'codex'}],
  })
  engineApi.loginStatus = async (_engine, id) => ({
    id: id ?? '', phase: id === 'waiting' ? 'waiting_browser' : 'idle',
    ...(id === 'waiting' ? { verification_code: 'TEST-CODE' } : { authenticated: id !== 'signed-out' }),
    authorization_url: null, error: null,
  })
  const calls: Array<[boolean, string | undefined]> = []
  let finishRefresh: ((rows: QuotaResult[]) => void) | undefined
  engineApi.quotas = async (_project, refresh = false, target) => {
    calls.push([refresh, target?.providerId])
    const entries = refresh
      ? await new Promise<QuotaResult[]>(resolve => { finishRefresh = resolve })
      : [quota('work', 75), quota('personal', 35), quota('waiting', 90), quota('signed-out', 95)]
    return { engines: entries, cached: !refresh, collected_at: timestamp, expires_at: timestamp + 300 }
  }
  try {
    await act(async () => root.render(<I18nProvider><ProviderSettings /></I18nProvider>))
    const quotaRow = (id: string) => container.querySelector(`[data-provider-id="${id}"] .provider-settings-account-quota`)!
    const meter = (id: string) => quotaRow(id)?.querySelector('[role="progressbar"]')?.getAttribute('aria-valuenow')
    assert.equal(meter('work'), '75')
    assert.equal(meter('personal'), '35')
    assert.equal(Boolean(quotaRow('waiting')), false)
    assert.equal(Boolean(quotaRow('signed-out')), false)
    assert.deepEqual(calls, [[false, undefined]])
    assert.ok(Boolean(quotaRow('work').querySelector('time[datetime]')))
    await act(async () => quotaRow('work').querySelector<HTMLButtonElement>('button[data-quota-refresh]')!.click())
    assert.equal(meter('work'), '75')
    assert.equal(meter('personal'), '35')
    assert.deepEqual(calls, [[false, undefined], [true, 'work']])
    assert.ok(finishRefresh)
    await act(async () => finishRefresh!([quota('work', 61)]))
    assert.equal(meter('work'), '61')
    assert.equal(meter('personal'), '35')
  } finally {
    providerApi.list = original.list
    engineApi.quotas = original.quotas
    engineApi.loginStatus = original.loginStatus
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})
