// Real shared composer rendered offline; the quota pill keeps one icon on desktop and mobile.
import '../tests/helpers/domEnv.ts'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { installDomEnvironment } from '../tests/helpers/domEnv.ts'
import { I18nProvider } from '../src/i18n/index.tsx'
import ChatInput from '../src/components/ChatInput.tsx'

const { chromium } = await import('../../desktop/node_modules/playwright-core/index.mjs')
const browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true })
const css = ['index.css', 'mobile.css'].map(file => fs.readFileSync(new URL('../src/' + file, import.meta.url), 'utf8')).join('\n')
const directory = path.resolve(import.meta.dirname, '../../../tmp/quota-trigger-icon')
fs.mkdirSync(directory, { recursive: true })
globalThis.fetch = async () => Response.json({ engines: [] })
const cases = [
  ['percent', { engine_id: 'codebuddy', primary: { used_percent: 25, remaining_percent: 74.6 } }, '75%'],
  ['credits', { engine_id: 'codebuddy', credits: { balance: '667.55', unlimited: false } }, '667'],
  ['empty', { engine_id: 'codebuddy' }, ''],
]
try {
  for (const [width, height] of [[390, 844], [1023, 768], [1440, 900]]) {
    for (const [name, quota, shown] of cases) {
      const { window } = installDomEnvironment()
      window.happyDOM.setWindowSize({ width, height })
      const root = createRoot(document.body.appendChild(document.createElement('div')))
      await act(async () => root.render(React.createElement(I18nProvider, null, React.createElement(ChatInput, {
        projectId: 'demo', sessionId: 'quota-icon', skillEngine: 'codebuddy', value: '', onChange() {}, onSend() {}, quota,
      }))))
      const page = await browser.newPage({ viewport: { width, height } })
      await page.setContent('<style>' + css + '\nbody{margin:0;padding:16px}.chat-input{width:100%;max-width:720px}</style>' + document.body.innerHTML)
      const result = await page.evaluate(() => {
        const trigger = document.querySelector('.engine-quota-trigger')
        if (!trigger) return null
        const box = trigger.getBoundingClientRect()
        const icon = trigger.querySelector('svg')?.getBoundingClientRect()
        return { text: trigger.textContent, label: trigger.getAttribute('aria-label'), box,
          icon: icon && { width: icon.width, height: icon.height, right: icon.right },
          overflow: document.body.scrollWidth > innerWidth }
      })
      assert.ok(result, name + ' renders the quota trigger')
      assert.equal(result.text, shown)
      assert.ok(result.icon, name + ' keeps the quota icon')
      assert.ok(result.icon.width >= 14 && result.icon.height >= 14, name + ' icon is not clipped')
      assert.ok(result.icon.right <= result.box.left + result.box.width + 1, name + ' icon fits the trigger')
      assert.equal(result.overflow, false, name + ' causes no page overflow')
      await page.screenshot({ path: path.join(directory, `${name}-${width}.png`) })
      await page.close()
      await act(async () => root.unmount())
      await window.happyDOM.close()
      console.log(`${width}px ${name}: "${result.text}" aria="${result.label}"`)
    }
  }
  console.log('Screenshots: ' + directory)
} finally { await browser.close() }