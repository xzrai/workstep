import './helpers/domEnv.ts'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import CopyablePath from '../src/components/CopyablePath.tsx'
import { I18nProvider, useLocaleStore } from '../src/i18n/index.tsx'
import { installDomEnvironment } from './helpers/domEnv.ts'

for (const success of [true, false]) {
  test(`preview path copies the complete path and reports ${success ? 'success' : 'failure'}`, async () => {
    const { window, document } = installDomEnvironment()
    window.happyDOM.setWindowSize({ width: 390, height: 844 })
    useLocaleStore.getState().setLocale('zh-CN')
    const path = '/data/项目/long-directory/another-long-directory/AlipaySignGuide.html'
    Object.defineProperties(window.HTMLElement.prototype, {
      clientWidth: { configurable: true, get: () => 160 },
      scrollWidth: { configurable: true, get() { return (this.textContent ?? '').length * 8 } },
    })
    let copied = ''
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
      writeText: async (value: string) => { copied = value; if (!success) throw new Error('denied') },
    } })
    const root = createRoot(document.body.appendChild(document.createElement('div')))
    try {
      await act(async () => root.render(<I18nProvider><CopyablePath path={path} /></I18nProvider>))
      const button = document.querySelector('button')!
      assert.equal(button.type, 'button')
      assert.equal(button.title, path)
      const movingText = button.querySelector<HTMLElement>('.copyable-path-text.is-marquee .ws-marquee__inner')
      assert.equal(movingText?.textContent, path)
      await act(async () => movingText?.click())
      assert.equal(copied, path)
      assert.equal(document.querySelector('[role="status"]')!.textContent, success ? '已复制' : '复制失败')
      assert.ok(button.textContent!.includes(path))
      await act(async () => root.render(<I18nProvider><CopyablePath path="/new.txt" /></I18nProvider>))
      assert.equal(document.querySelector('[role="status"]')!.textContent, '')
      assert.equal(Boolean(button.querySelector('.is-marquee')), false)
    } finally {
      await act(async () => root.unmount())
      await window.happyDOM.close()
    }
  })
}
