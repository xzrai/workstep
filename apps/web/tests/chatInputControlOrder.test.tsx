import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import ChatInput from '../src/components/ChatInput'
import { I18nProvider } from '../src/i18n'

test('shared composer keeps permission selection inside the engine settings menu', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => {
      root.render(
        <I18nProvider>
          <ChatInput
            value=""
            onChange={() => {}}
            onSend={() => {}}
            config={{
              engines: [], engine: '', defaultEngine: '', model: '', fastModel: '',
              onEngineChange: () => {}, onModelChange: () => {}, onFastModelChange: () => {},
            }}
            permission={{ value: '', onChange: () => {} }}
          />
        </I18nProvider>,
      )
    })
    // The toolbar no longer carries a standalone permission control; the choice is
    // the footer row of the engine settings menu, mirroring the compact layout.
    assert.ok(container.querySelector('.chat-input-config-anchor'))
    assert.equal(Boolean(document.querySelector('[data-kind="permission"]')), false)
    const config = document.querySelector<HTMLButtonElement>('[data-kind="config"]')!
    await act(async () => config.click())
    const permission = document.querySelector('[data-kind="permission"]')
    assert.ok(Boolean(permission))
    assert.equal(permission?.parentElement?.lastElementChild === permission, true)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})