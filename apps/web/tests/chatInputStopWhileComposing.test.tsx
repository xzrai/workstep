import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { readFileSync } from 'node:fs'
import ChatInput from '../src/components/ChatInput'
import { I18nProvider, useLocaleStore } from '../src/i18n'

test.beforeEach(() => useLocaleStore.setState({ locale: 'zh-CN' }))

test('running assistant shows only send while a follow-up is drafted', () => {
  const markup = renderToStaticMarkup(createElement(
    I18nProvider,
    null,
    createElement(ChatInput, {
      value: '后续消息',
      onChange: () => undefined,
      onSend: () => undefined,
      onStop: () => undefined,
      running: true,
      allowSendWhileRunning: true,
    }),
  ))
  assert.match(markup, /data-state="active"/)
  assert.doesNotMatch(markup, /class="chat-input-stop-glyph"/)
  assert.equal((markup.match(/class="chat-input-send"/g) || []).length, 1)
})

test('running assistant shows only stop when the input is empty', () => {
  const markup = renderToStaticMarkup(createElement(
    I18nProvider,
    null,
    createElement(ChatInput, {
      value: '',
      onChange: () => undefined,
      onSend: () => undefined,
      onStop: () => undefined,
      running: true,
      allowSendWhileRunning: true,
    }),
  ))
  assert.match(markup, /data-state="stopped"/)
  assert.match(markup, /class="chat-input-stop-glyph"/)
  assert.equal((markup.match(/class="chat-input-send"/g) || []).length, 1)
})

test('mobile keeps the single stop button visible while stopping', () => {
  const markup = renderToStaticMarkup(createElement(
    I18nProvider,
    null,
    createElement(ChatInput, {
      value: '',
      onChange: () => undefined,
      onSend: () => undefined,
      onStop: () => undefined,
      running: true,
      allowSendWhileRunning: true,
      stopping: true,
    }),
  ))
  assert.match(markup, /class="chat-input-send"[^>]*data-state="stopped"[^>]*disabled/)
  const css = readFileSync(new URL('../src/mobile.css', import.meta.url), 'utf8')
  assert.match(css, /\.chat-input-send\[data-state="stopped"\]:disabled\s*\{\s*display:\s*flex\s*!important;/)
})

for (const state of [
  { name: 'empty', value: '', visible: false },
  { name: 'whitespace', value: '   ', visible: false },
  { name: 'draft', value: '发送消息', visible: true },
  { name: 'disabled', value: '发送消息', disabled: true, visible: false },
  { name: 'running', value: '', running: true, visible: true },
  { name: 'stopping', value: '', running: true, stopping: true, visible: true },
]) {
  test(`mobile toolbar reserves button space only when visible: ${state.name}`, async () => {
    const { window, document } = installDomEnvironment()
    window.happyDOM.setWindowSize({ width: 390 })
    const style = document.head.appendChild(document.createElement('style'))
    style.textContent = readFileSync(new URL('../src/index.css', import.meta.url), 'utf8')
      + readFileSync(new URL('../src/mobile.css', import.meta.url), 'utf8')
    const root = createRoot(document.body.appendChild(document.createElement('div')))
    try {
      await act(async () => root.render(<I18nProvider><ChatInput
        {...state} onChange={() => {}} onSend={() => {}} onStop={() => {}}
      /></I18nProvider>))
      const toolbar = document.querySelector('.chat-input-toolbar')!
      const button = document.querySelector('.chat-input-send')!
      assert.equal(window.getComputedStyle(button).display !== 'none', state.visible)
      const padding = window.getComputedStyle(toolbar).paddingRight
      if (state.visible) assert.notEqual(padding, '8px')
      else assert.equal(padding, '8px')
    } finally {
      await act(async () => root.unmount())
      await window.happyDOM.close()
    }
  })
}

for (const width of [320, 390, 1023]) {
  test(`coordinator composer sends a follow-up and stops without mixing actions at ${width}px`, async () => {
    const { window } = installDomEnvironment()
    window.innerWidth = width
    useLocaleStore.setState({ locale: 'zh-CN' })
    const container = document.body.appendChild(document.createElement('div'))
    const root = createRoot(container)
    let sends = 0, stops = 0
    const render = (value: string, running: boolean, stopping = false) => root.render(createElement(
      I18nProvider, null, createElement(ChatInput, {
        value, running, stopping, allowSendWhileRunning: true,
        onChange: () => {}, onSend: () => { sends++ }, onStop: () => { stops++ },
      }),
    ))
    try {
      await act(async () => render('补充要求', true))
      await act(async () => container.querySelector<HTMLButtonElement>('.chat-input-send')!.click())
      assert.deepEqual([sends, stops], [1, 0])
      await act(async () => render('', true))
      assert.equal(container.querySelector('.chat-input-send')!.getAttribute('aria-label'), '停止')
      await act(async () => container.querySelector<HTMLButtonElement>('.chat-input-send')!.click())
      assert.deepEqual([sends, stops], [1, 1])
      await act(async () => render('', true, true))
      assert.equal(container.querySelector<HTMLButtonElement>('.chat-input-send')!.disabled, true)
      await act(async () => container.querySelector<HTMLButtonElement>('.chat-input-send')!.click())
      assert.deepEqual([sends, stops], [1, 1])
      await act(async () => render('下一轮', false))
      assert.equal(container.querySelector('.chat-input-send')!.getAttribute('aria-label'), '发送')
    } finally {
      await act(async () => root.unmount())
      container.remove()
      await window.happyDOM.close()
    }
  })
}

test('mobile follow-up tap commits a candidate once and dismisses the keyboard after sending', async () => {
  const { window, document } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 390 })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const sent: string[] = []
  try {
    const render = (value: string) => root.render(<I18nProvider><ChatInput
      value={value} running allowSendWhileRunning onChange={render}
      onSend={() => sent.push(value)} onStop={() => assert.fail('unexpected stop')}
    /></I18nProvider>)
    await act(async () => render('补充'))
    const field = container.querySelector('textarea')!
    const button = container.querySelector<HTMLButtonElement>('.chat-input-send')!
    await act(async () => {
      field.focus()
      field.dispatchEvent(new window.Event('compositionstart', { bubbles: true }))
    })
    field.addEventListener('blur', () => {
      field.value = '补充说明'
      field.dispatchEvent(new window.Event('compositionend', { bubbles: true }))
    }, { once: true })
    const press = new window.MouseEvent('mousedown', { bubbles: true, cancelable: true })
    await act(async () => { button.dispatchEvent(press) })
    assert.equal(press.defaultPrevented, true)
    assert.equal(document.activeElement, field)
    assert.deepEqual(sent, [])
    await act(async () => { button.dispatchEvent(new window.MouseEvent('mouseup', { bubbles: true })) })
    assert.ok(document.activeElement === field)
    await act(async () => button.click())
    assert.deepEqual(sent, ['补充说明'])
    assert.ok(document.activeElement !== field)
    let blurs = 0
    field.addEventListener('blur', () => { blurs++ })
    await act(async () => field.focus())
    await act(async () => { button.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true, cancelable: true })) })
    await act(async () => { button.dispatchEvent(new window.MouseEvent('mouseup', { bubbles: true })) })
    await act(async () => button.click())
    assert.equal(blurs, 1, 'a follow-up without an active candidate dismisses the IME on click')
    assert.ok(document.activeElement !== field)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('mobile follow-up does not reopen the keyboard after an inline image draft clears', async () => {
  const { window, document } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 390 })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const render = (value: string) => root.render(<I18nProvider><ChatInput
    value={value} running allowSendWhileRunning onChange={render} onSend={() => render('')}
  /></I18nProvider>)
  try {
    await act(async () => render('前段![图片](https://example.org/image.png)后段'))
    const fields = container.querySelectorAll('textarea')
    assert.equal(fields.length, 2)
    await act(async () => fields[1].focus())
    await act(async () => container.querySelector<HTMLButtonElement>('.chat-input-send')!.click())
    assert.equal(fields[1].isConnected, false)
    assert.ok(document.activeElement !== container.querySelector('textarea'))
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
