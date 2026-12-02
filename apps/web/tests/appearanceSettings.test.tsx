import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import AppearanceSettings from '../src/pages/AppearanceSettings'
import SkinStudioPreview from '../src/components/SkinStudioPreview'
import { loadFontSizePreference } from '../src/utils/fontSizePreference'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { defaultSkin } from '../src/skins/contract'
import { previewSkin, cancelSkinPreview } from '../src/skins/runtime'
import { skinsApi } from '../src/api/skins'
import { useGatewaySessionStore } from '../src/stores/gatewaySessionStore'

for (const projectScoped of [false, true]) test(`appearance settings embeds the center for ${projectScoped ? 'project' : 'device'} access with the correct creation boundary`, async () => {
  const { window } = installDomEnvironment()
  Object.defineProperty(globalThis, 'history', { configurable: true, value: window.history })
  window.happyDOM.setURL('http://d-device.localhost:8700/')
  useLocaleStore.setState({ locale: 'zh-CN' })
  const oldList = skinsApi.list
  skinsApi.list = async () => []
  useGatewaySessionStore.setState({ session: { device_id: 'device', device_name: 'PC', username: 'Tester', gateway_url: 'http://localhost:8700', project_id: projectScoped ? 'platform' : null, host_project_id: projectScoped ? 'project' : null, access_level: projectScoped ? 'read' : null, task_create: false, share_create: false, can_manage_project_access: false } })
  const element = document.body.appendChild(document.createElement('div')), root = createRoot(element)
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider><AppearanceSettings /></I18nProvider></MemoryRouter>))
    assert.ok(document.querySelector('.skin-settings-workspace'))
    const basics = element.querySelector('.settings-appearance-font')!
    const library = element.querySelector('.skin-settings-workspace')!
    assert.ok(basics.compareDocumentPosition(library) & window.Node.DOCUMENT_POSITION_FOLLOWING)
    const language = element.querySelector<HTMLSelectElement>('#appearance-language')!
    assert.ok(language)
    assert.equal(language.value, 'zh-CN')
    await act(async () => { language.value = 'en-US'; language.dispatchEvent(new window.Event('change', { bubbles: true })) })
    assert.equal(useLocaleStore.getState().locale, 'en-US')
    assert.equal(document.documentElement.lang, 'en-US')
    const translatedText = element.cloneNode(true) as HTMLElement
    translatedText.querySelectorAll('option, .settings-appearance-language').forEach(node => node.remove())
    assert.doesNotMatch(translatedText.textContent ?? '', /\p{Script=Han}/u)
    for (const [locale, label] of [['fr-FR', 'Français'], ['de-DE', 'Deutsch'], ['ar', 'العربية']]) {
      assert.equal(language.querySelector(`option[value="${locale}"]`)?.textContent, label)
      await act(async () => { language.value = locale; language.dispatchEvent(new window.Event('change', { bubbles: true })) })
      assert.equal(useLocaleStore.getState().locale, locale)
      assert.equal(document.documentElement.lang, locale)
    }
    await act(async () => useLocaleStore.getState().setLocale('en-US'))
    const family = element.querySelector<HTMLSelectElement>('#appearance-font-family')!
    assert.ok(family)
    await act(async () => { family.value = 'pingfang'; family.dispatchEvent(new window.Event('change', { bubbles: true })) })
    assert.match(document.documentElement.style.getPropertyValue('--font-body'), /PingFang SC/)
    assert.equal(window.localStorage.getItem('workstep.fontFamily'), 'pingfang')
    const hasCreate = [...document.querySelectorAll('button')].some(button => button.textContent?.includes('Customize appearance'))
    assert.equal(hasCreate, !projectScoped)
    const hasCustomize = [...document.querySelectorAll('.skin-settings-detail button')].some(button => button.textContent?.includes('Customize'))
    assert.equal(hasCustomize, !projectScoped, 'selected-skin customization keeps its existing access boundary')
    assert.ok(document.querySelector('.skin-settings-preview-stage'))
    const large = [...element.querySelectorAll<HTMLButtonElement>('.settings-appearance-font button')].find(button => /^大$|^Large$/.test(button.textContent ?? ''))!
    await act(async () => large.click())
    assert.equal(loadFontSizePreference(), 'large')
    assert.equal(document.documentElement.dataset.fontSize, 'large')
    await act(async () => previewSkin({ ...defaultSkin(), manifest: { ...defaultSkin().manifest, id: 'font-preview' }, tokens: { 'font-body': 'Georgia, serif' }, layout: { fontSize: 'small' } }))
    assert.equal(family.value, 'system', 'the setting reflects the preview font instead of a stale manual override')
    const small = [...element.querySelectorAll<HTMLButtonElement>('.settings-appearance-size button')].find(button => /^小$|^Small$/.test(button.textContent ?? ''))!
    assert.equal(small.getAttribute('aria-pressed'), 'true')
    assert.equal(loadFontSizePreference(), 'large')
    await act(async () => cancelSkinPreview())
    assert.equal(family.value, 'pingfang')
    assert.equal(large.getAttribute('aria-pressed'), 'true')
  } finally {
    await act(async () => root.unmount()); element.remove(); skinsApi.list = oldList
    useLocaleStore.setState({ locale: 'zh-CN' }); useGatewaySessionStore.setState({ session: null }); await window.happyDOM.close()
  }
})


test('English skin previews translate chat, board and workflow samples', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'en-US' })
  const element = document.body.appendChild(document.createElement('div')), root = createRoot(element)
  try {
    for (const scene of ['chat', 'tasks', 'flow'] as const) {
      await act(async () => root.render(<I18nProvider><SkinStudioPreview skin={defaultSkin()} compact={false} scene={scene} /></I18nProvider>))
      const source = element.querySelector('iframe')?.getAttribute('srcdoc') ?? ''
      assert.ok(source.includes('WorkStep'))
      assert.doesNotMatch(source, /\p{Script=Han}/u, scene)
    }
  } finally {
    await act(async () => root.unmount())
    useLocaleStore.setState({ locale: 'zh-CN' })
    await window.happyDOM.close()
  }
})
