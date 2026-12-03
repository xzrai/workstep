import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import SettingsNavigation from '../src/components/SettingsNavigation'
import { useManagedModeStore } from '../src/stores/managedModeStore'

test('managed settings hide the legacy remote project section', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  useManagedModeStore.setState({ managed: true })
  try {
    await act(async () => root.render(
      <I18nProvider>
        <SettingsNavigation activeSection="providers" onSelect={() => {}} />
      </I18nProvider>,
    ))
    assert.equal(container.querySelectorAll('button').length, 17)
    assert.doesNotMatch(container.textContent ?? '', /远程项目/)
    assert.match(container.textContent ?? '', /远程访问|Remote access/)
    assert.doesNotMatch(container.textContent ?? '', /网关平台/)
  } finally {
    await act(async () => root.unmount())
    useManagedModeStore.setState({ managed: null, loading: false })
    container.remove()
    await window.happyDOM.close()
  }
})


test('settings navigation updates every label when switching builtin languages', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const previous = useLocaleStore.getState().locale
  const providers = {
    'en-US': 'Providers', 'zh-TW': '供應商', 'ja-JP': 'プロバイダー',
    'fr-FR': 'Fournisseurs', 'de-DE': 'Anbieter', ar: 'المزوّدون',
  }
  try {
    await act(async () => root.render(<I18nProvider><SettingsNavigation activeSection="providers" onSelect={() => {}} /></I18nProvider>))
    for (const [locale, label] of Object.entries(providers)) {
      await act(async () => useLocaleStore.getState().setLocale(locale))
      assert.equal(container.querySelector('[aria-current="page"]')?.textContent?.trim(), label, locale)
      const translated = container.cloneNode(true) as HTMLElement
      translated.querySelectorAll('[aria-hidden="true"]').forEach(node => node.remove())
      if (['en-US', 'fr-FR', 'de-DE', 'ar'].includes(locale)) assert.doesNotMatch(translated.textContent ?? '', /\p{Script=Han}/u, locale)
      assert.doesNotMatch(translated.textContent ?? '', /settings\.|decisionModels\.|skins\./)
      assert.equal(container.querySelectorAll('button').length, 17)
    }
  } finally {
    await act(async () => root.unmount())
    useLocaleStore.getState().setLocale(previous)
    await window.happyDOM.close()
  }
})
