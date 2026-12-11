import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test, { beforeEach } from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { providerApi, type ProviderInfo, type ProviderTypeMeta } from '../src/api/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import ProviderEditorDialog from '../src/components/ProviderEditorDialog'

const provider = {
  id: 'original', name: 'Original', type: 'custom', protocol: 'openai_responses',
  protocols: ['openai_responses'], base_url: 'https://example.test',
  protocol_base_urls: { openai_responses: 'https://example.test' }, has_key: true,
} as ProviderInfo

beforeEach(() => useLocaleStore.getState().setLocale('zh-CN'))

test('copy loads the secret, validates the draft, and saves a new provider', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalReveal = providerApi.reveal
  const originalSave = providerApi.save
  const saved: Parameters<typeof providerApi.save>[0][] = []
  let refreshed = 0
  let closed = 0
  providerApi.reveal = async () => ({ value: 'existing-secret' })
  providerApi.save = async (value) => {
    saved.push(value)
    return { saved: true, provider }
  }
  try {
    await act(async () => root.render(<I18nProvider><ProviderEditorDialog
      target={{ mode: 'copy', provider }} types={[]}
      onClose={() => { closed += 1 }} onSaved={() => { refreshed += 1 }}
    /></I18nProvider>))
    const name = container.querySelector<HTMLInputElement>('#provider-name')
    const key = container.querySelector<HTMLInputElement>('#provider-api-key')
    assert.ok(name)
    assert.ok(key)
    assert.match(name.value, /Original/)
    const save = Array.from(container.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent?.includes('保存'))
    assert.ok(save)
    assert.equal(save.disabled, false)
    await act(async () => save.click())
    assert.equal(saved.length, 1)
    assert.equal(saved[0].id, undefined)
    assert.equal(saved[0].api_key, 'existing-secret')
    assert.equal(saved[0].protocol_base_urls?.openai_responses, 'https://example.test')
    assert.equal(refreshed, 1)
    assert.equal(closed, 1)
  } finally {
    providerApi.reveal = originalReveal
    providerApi.save = originalSave
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('new provider keeps save disabled until required fields are complete', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const types = [{ id: 'custom', label: 'Custom', default_protocols: ['openai_responses'], default_base_url: '' }] as ProviderTypeMeta[]
  try {
    await act(async () => root.render(<I18nProvider><ProviderEditorDialog
      target={{ mode: 'create' }} types={types} onClose={() => {}} onSaved={() => {}}
    /></I18nProvider>))
    const save = Array.from(container.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent?.includes('保存'))
    assert.ok(save)
    assert.equal(save.disabled, true)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('Anthropic address example is the engine base without v1', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const types = [{ id: 'anthropic', label: 'Anthropic', default_protocols: ['anthropic_messages'], default_base_url: 'https://api.anthropic.com' }] as ProviderTypeMeta[]
  try {
    await act(async () => root.render(<I18nProvider><ProviderEditorDialog
      target={{ mode: 'create' }} types={types} onClose={() => {}} onSaved={() => {}}
    /></I18nProvider>))
    const address = container.querySelector<HTMLInputElement>('#provider-base-url-anthropic_messages')
    assert.ok(address)
    assert.equal(address.value, 'https://api.anthropic.com')
    assert.equal(address.placeholder, 'https://api.example.com')
    assert.match(container.textContent ?? '', /\/models.*\/v1\/models/)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('closing an edited provider draft requires discard confirmation', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  let closed = 0
  try {
    await act(async () => root.render(<I18nProvider><ProviderEditorDialog
      target={{ mode: 'edit', provider }} types={[]} onClose={() => { closed += 1 }} onSaved={() => {}}
    /></I18nProvider>))
    const protocolCheckbox = container.querySelector<HTMLInputElement>('.provider-protocol-options input[type="checkbox"]:not([role])')
    assert.ok(protocolCheckbox)
    await act(async () => protocolCheckbox.click())
    const cancel = Array.from(container.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent?.includes('取消'))
    assert.ok(cancel)
    await act(async () => cancel.click())
    assert.equal(closed, 0)
    assert.equal(container.querySelectorAll('[role="dialog"]').length, 2)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('protocol checkboxes keep independent selections in the draft until Save', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalSave = providerApi.save
  const saved: Parameters<typeof providerApi.save>[0][] = []
  const types = [{ id: 'custom', label: 'Custom', default_base_url: 'https://example.test' }] as ProviderTypeMeta[]
  providerApi.save = async (value) => {
    saved.push(value)
    return { saved: true, provider }
  }
  try {
    await act(async () => root.render(<I18nProvider><ProviderEditorDialog
      target={{ mode: 'edit', provider }} types={types} onClose={() => {}} onSaved={() => {}}
    /></I18nProvider>))
    const checkboxes = Array.from(container.querySelectorAll<HTMLInputElement>('.provider-protocol-options input[type="checkbox"]:not([role])'))
    assert.equal(checkboxes.length, 3)
    const anthropic = checkboxes.find((checkbox) => checkbox.labels?.[0]?.textContent?.includes('Anthropic Messages'))
    const responses = checkboxes.find((checkbox) => checkbox.labels?.[0]?.textContent?.includes('OpenAI Responses'))
    assert.ok(anthropic && responses?.checked)
    assert.equal(anthropic.checked, false)
    assert.ok(container.querySelector('#provider-base-url-anthropic_messages') === null)
    await act(async () => anthropic.click())
    assert.equal(anthropic.checked, true)
    assert.equal(responses.checked, true)
    assert.ok(container.querySelector('#provider-base-url-anthropic_messages'))
    assert.equal(saved.length, 0)
    const save = Array.from(container.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent?.includes('保存'))
    assert.ok(save && !save.disabled)
    await act(async () => save.click())
    assert.equal(saved.length, 1)
    assert.deepEqual(saved[0].protocols, ['openai_responses', 'anthropic_messages'])
    assert.deepEqual(saved[0].protocol_base_urls, {
      openai_responses: 'https://example.test',
      anthropic_messages: 'https://example.test',
    })
  } finally {
    providerApi.save = originalSave
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})


test('provider tabs group supported types and preserve login-only saves', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalSave = providerApi.save
  const saved: Parameters<typeof providerApi.save>[0][] = []
  providerApi.save = async (payload) => {
    saved.push(payload)
    return {saved: true, message: '', provider}
  }
  const types = [{
    id: 'codex-login', label: 'Codex · ChatGPT', auth_credential: 'login',
    default_protocols: [], default_base_url: '', default_protocol: '', auth: '', help: '',
  }, {
    id: 'cursor-key', label: 'Cursor · API Key', auth_credential: 'key',
    default_protocols: [], default_base_url: '', default_protocol: '', auth: '', help: '',
  }, {
    id: 'deepseek', label: 'DeepSeek', default_protocols: ['openai_chat_completions'],
    default_base_url: 'https://api.deepseek.com', default_protocol: 'openai_chat_completions', auth: '', help: '',
  }] satisfies ProviderTypeMeta[]
  try {
    await act(async () => root.render(<I18nProvider><ProviderEditorDialog
      target={{mode: 'create'}} types={types} onClose={() => {}} onSaved={() => {}}
    /></I18nProvider>))
    const name = container.querySelector<HTMLInputElement>('#provider-name')!
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(name, 'Codex · 工作')
      name.dispatchEvent(new window.Event('input', {bubbles: true}))
    })
    const [apiTab, engineTab] = [...container.querySelectorAll<HTMLButtonElement>('[role="tab"]')]
    assert.ok(apiTab && engineTab)
    const options = () => [...container.querySelectorAll<HTMLOptionElement>('#provider-type option')].map(option => option.value)
    assert.equal(apiTab.getAttribute('aria-selected'), 'true')
    assert.deepEqual(options(), ['deepseek'])
    assert.ok(container.querySelector('#provider-api-key'))
    await act(async () => apiTab.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })))
    assert.equal(engineTab.getAttribute('aria-selected'), 'true')
    assert.ok(window.document.activeElement === engineTab)
    assert.deepEqual(options(), ['codex-login', 'cursor-key'])
    await act(async () => apiTab.click())
    assert.deepEqual(options(), ['deepseek'])
    await act(async () => engineTab.click())
    assert.equal(name.value, 'Codex · 工作')
    assert.equal(Boolean(container.querySelector('#provider-api-key')), false)
    assert.equal(Boolean(container.querySelector('.provider-protocol-options')), false)
    const button = Array.from(container.querySelectorAll('button')).find(item => item.textContent === '保存')!
    assert.equal(button.disabled, false)
    await act(async () => button.click())
    assert.equal(saved[0]?.auth_kind, 'codex-login')
    assert.equal(saved[0]?.base_url, '')
    assert.deepEqual(saved[0]?.protocols, [])
  } finally {
    providerApi.save = originalSave
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
