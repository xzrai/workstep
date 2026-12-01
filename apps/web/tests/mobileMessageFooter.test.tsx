import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import MessageResponseFooter from '../src/components/MessageResponseFooter'
import { I18nProvider, useLocaleStore } from '../src/i18n'

for (const compact of [false, true]) {
  test(`mobile footer uses identity then inline usage marquee (compact=${compact})`, async () => {
    const { window, document } = installDomEnvironment()
    window.innerWidth = 390
    useLocaleStore.setState({ locale: 'zh-CN' })
    const container = document.body.appendChild(document.createElement('div'))
    const root = createRoot(container)
    const render = (running = false) => root.render(<I18nProvider>
      <MessageResponseFooter content="回复" engine="codex" model="gpt-6.1-sol" compact={compact}
        usage={{ input_tokens: 79341, output_tokens: 59 }} running={running}
        eventSummary={{ output_rate_sample: { units: 24, elapsed_ms: 2000 } }} />
    </I18nProvider>)
    try {
      await act(async () => render())
      const summary = () => container.querySelector<HTMLButtonElement>('.footer-usage-toggle')!
      assert.ok(summary())
      assert.equal(summary().textContent, 'Codex CLI / gpt-6.1-sol')
      assert.equal(container.querySelector('details'), null)
      await act(async () => summary().click())
      assert.match(summary().textContent!, /79,341/)
      assert.ok(summary().querySelector('.ws-marquee'))
      assert.equal(summary().getAttribute('aria-pressed'), 'true')
      await act(async () => summary().click())
      assert.equal(summary().textContent, 'Codex CLI / gpt-6.1-sol')
      await act(async () => summary().click())
      await act(async () => render(true))
      assert.ok(summary().querySelector('.ws-marquee'))
      assert.match(summary().textContent!, /79,341/)
      assert.match(summary().textContent!, /3 t\/s/)
      assert.equal(summary().getAttribute('aria-pressed'), 'true')
      await act(async () => render(false))
      assert.equal(summary().textContent, 'Codex CLI / gpt-6.1-sol')
    } finally {
      await act(async () => root.unmount())
      await window.happyDOM.close()
    }
  })
}

for (const width of [390, 1440]) {
  test(`footer keeps the default model visible at width ${width}`, async () => {
    const { window, document } = installDomEnvironment()
    window.innerWidth = width
    useLocaleStore.setState({ locale: 'zh-CN' })
    const container = document.body.appendChild(document.createElement('div'))
    const root = createRoot(container)
    const render = (model?: string, engine: string | undefined = 'codex') => root.render(
      <I18nProvider><MessageResponseFooter content="回复" engine={engine} model={model}
        usage={{ input_tokens: 29955, output_tokens: 36 }} /></I18nProvider>,
    )
    try {
      await act(async () => render())
      assert.match(container.querySelector('.footer-usage-summary')!.textContent!, /Codex CLI.*默认/)
      if (width === 390) {
        await act(async () => container.querySelector<HTMLButtonElement>('.footer-usage-toggle')!.click())
        assert.match(container.querySelector('.footer-usage-summary')!.textContent!, /29,955.*Codex CLI.*默认/)
      }
      await act(async () => render('gpt-6.1-sol'))
      assert.match(container.querySelector('.footer-usage-summary')!.textContent!, /gpt-6\.1-sol/)
      assert.doesNotMatch(container.querySelector('.footer-usage-summary')!.textContent!, /默认/)
      await act(async () => render('', ''))
      assert.doesNotMatch(container.querySelector('.footer-usage-summary')!.textContent!, /默认/)
    } finally {
      await act(async () => root.unmount())
      await window.happyDOM.close()
    }
  })
}
