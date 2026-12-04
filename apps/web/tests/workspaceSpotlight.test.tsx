import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider } from '../src/i18n'
import WorkspaceSpotlight from '../src/components/WorkspaceSpotlight'

test('spotlight advances on its target, pauses for a dialog, and skips unavailable actions', async () => {
  const { window, document } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  let exits = 0
  for (const target of ['providers', 'engines', 'close-settings', 'project']) {
    const button = document.body.appendChild(document.createElement('button'))
    button.dataset.tour = target
    button.style.visibility = 'visible'
    button.getBoundingClientRect = () => new window.DOMRect(40, 60, 80, 24)
  }
  const render = (paused: boolean) => act(async () => {
    root.render(<I18nProvider><WorkspaceSpotlight paused={paused} onExit={() => exits++} /></I18nProvider>)
  })
  const click = (selector: string) => act(async () => {
    const button = document.querySelector<HTMLElement>(selector)
    assert.ok(Boolean(button), selector)
    button!.click()
  })
  const progress = () => document.querySelector('.workspace-tour-card small')?.textContent
  try {
    await render(false)
    await click('[data-tour="project"]')
    assert.match(progress() || '', /1 \/ 6/)
    for (const target of ['providers', 'engines', 'close-settings', 'project']) {
      await click(`[data-tour="${target}"]`)
    }
    await render(true)
    assert.equal(Boolean(document.querySelector('.workspace-tour')), false)
    await render(false)
    assert.match(progress() || '', /5 \/ 6/)
    assert.equal(Boolean(document.querySelector('.workspace-tour-ring')), false)
    await click('.workspace-tour-card footer button')
    assert.match(progress() || '', /6 \/ 6/)
    await click('.workspace-tour-card footer button')
    assert.equal(exits, 1)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
