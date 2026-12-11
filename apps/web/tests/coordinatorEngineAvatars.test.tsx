import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import CoordinatorConfigBar from '../src/components/CoordinatorConfigBar'
import { engineApi, invalidateEngineModels } from '../src/api/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'

test('coordinator engine menu options render brand avatars and the row shows the current engine avatar', async () => {
  const { window, document } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN', language: null })
  window.innerWidth = 1400
  const original = engineApi.models
  engineApi.models = async (engineId) => ({ engine_id: engineId, models: [], default_model: '', error: null })
  invalidateEngineModels('codex')
  const engines = [
    { id: 'codex', mode: 'cli', installed: true, configured: true, verified: true, built_in: false, enabled: true, supports_coordinator: true },
    { id: 'pydantic_ai', mode: 'sdk', installed: true, configured: true, verified: true, built_in: true, enabled: true, supports_coordinator: true },
    { id: 'acme_custom', mode: null, installed: true, configured: true, verified: true, built_in: false, enabled: true, supports_coordinator: true },
  ] as never
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(
      <I18nProvider>
        <CoordinatorConfigBar
          engines={engines} engine="" defaultEngine="codex" model="" fastModel=""
          variant="menu"
          onEngineChange={() => {}} onModelChange={() => {}}
        />
      </I18nProvider>,
    ))

    // The engine row shows the resolved engine's brand avatar next to its value.
    const rowAvatar = container.querySelector<HTMLImageElement>('.coordinator-config-value .engine-settings-icon img')
    assert.match(rowAvatar?.src ?? '', /\/engine-icons\/codex\.png$/)

    const engineRow = [...container.querySelectorAll<HTMLElement>('[role="button"]')]
      .find((element) => element.textContent?.startsWith('引擎'))!
    assert.ok(engineRow)
    await act(async () => engineRow.click())

    const items = [...document.querySelectorAll<HTMLElement>('[role="listbox"] .chat-input-menu-item')]
    assert.equal(items.length, 4)
    // Every option carries a brand avatar chip; engines without a brand asset fall back to the plug icon.
    assert.equal(items.every((item) => item.querySelector('.chat-input-menu-icon .engine-settings-icon') !== null), true)
    assert.match(items[0].querySelector<HTMLImageElement>('.engine-settings-icon img')?.src ?? '', /\/engine-icons\/codex\.png$/)
    assert.match(items[1].querySelector<HTMLImageElement>('.engine-settings-icon img')?.src ?? '', /\/engine-icons\/codex\.png$/)
    assert.match(items[2].querySelector<HTMLImageElement>('.engine-settings-icon img')?.src ?? '', /\/engine-icons\/pydantic-ai\.svg$/)
    assert.equal(items[3].querySelector('.engine-settings-icon img') === null, true)
    assert.equal(items[3].querySelector('.engine-settings-icon svg') !== null, true)
  } finally {
    engineApi.models = original
    invalidateEngineModels('codex')
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})