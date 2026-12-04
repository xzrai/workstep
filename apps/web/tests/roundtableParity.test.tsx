import './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { installDomEnvironment } from './helpers/domEnv'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import RoundtableChat from '../src/components/roundtable/RoundtableChat'
import type { RoundtableSnapshot } from '../src/api/roundtable'
import { refreshRoundtable } from '../src/components/roundtable/useRoundtable'

async function fixture(check: (container: HTMLElement, requests: Array<{ path: string; body: any }>, snapshot: RoundtableSnapshot) => Promise<void>, readOnly = false) {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  const originalStyleSheet = Object.getOwnPropertyDescriptor(globalThis, 'CSSStyleSheet')
  Object.defineProperty(globalThis, 'CSSStyleSheet', { configurable: true, value: window.CSSStyleSheet })
  const requests: Array<{ path: string; body: any }> = []
  const snapshot: RoundtableSnapshot = {
    session_id: 'parity', paused: true, resume_from_round_id: 'round-dev', topic: null, drafts: [],
    members: [
      { id: 'host', name: '协调', role: 'host', prompt: '', version: 0, engine: 'codex' },
      { id: 'dev', name: '开发', role: 'engineering', prompt: '', version: 0, engine: 'codex' },
    ],
    rounds: [{ id: 'round-dev', message_id: 'request', target_agent_id: 'dev', status: 'stopped' }],
    messages: [{ id: 'reply', role: 'assistant', author_id: 'dev', round_id: 'round-dev', status: 'stopped', content: '请确认',
      events: [{ type: 'CUSTOM', name: 'workstep.async_question', value: {
        source_item_id: 'question-dev',
        questions: [{ title: '选择方案', options: ['采用方案A', '采用方案B'] }],
      } }, { type: 'CUSTOM', name: 'workstep.available_commands_update', value: {
        available_commands: [{ name: 'native-parity', description: '原生会话命令' }],
      } }] }],
  }
  globalThis.fetch = async (input, init) => {
    const url = new URL(String(input), 'http://localhost')
    const path = url.pathname
    const body = path.endsWith('/messages/text')
      ? { ...Object.fromEntries(url.searchParams), content: init?.body }
      : init?.body ? JSON.parse(String(init.body)) : undefined
    requests.push({ path, body })
    if (path.endsWith('/roundtable')) return Response.json(snapshot)
    if (path.endsWith('/enhance-prompt')) return Response.json({ prompt: '增强后的草稿' })
    if (path.endsWith('/available')) return Response.json({ connectors: [] })
    return Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [], skills: [], input_items: [] })
  }
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider><RoundtableChat projectId="fixture" sessionId="parity" readOnly={readOnly} /></I18nProvider></MemoryRouter>))
    await check(container, requests, snapshot)
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    if (originalStyleSheet) Object.defineProperty(globalThis, 'CSSStyleSheet', originalStyleSheet)
    else Reflect.deleteProperty(globalThis, 'CSSStyleSheet')
    await window.happyDOM.close()
  }
}

const namedButton = (container: HTMLElement, name: string) => [...container.querySelectorAll<HTMLButtonElement>('button')]
  .find(button => button.getAttribute('aria-label') === name || button.title === name || button.textContent === name)!

test('roundtable uses the shared connector picker and prompt enhancer', async () => fixture(async (container, requests) => {
  const input = container.querySelector<HTMLTextAreaElement>('textarea')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(input, '请开发')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  assert.equal(Boolean(namedButton(container, '增强提示词')), true)
  await act(async () => namedButton(container, '增强提示词').click())
  assert.equal(input.value, '增强后的草稿')
  assert.equal(requests.find(request => request.path.endsWith('/enhance-prompt'))?.body.prompt, '请开发')
  assert.equal(requests.some(request => request.path.endsWith('/available')), true)
  await act(async () => namedButton(container, '添加附件').click())
  assert.equal(Boolean(namedButton(document.body, '连接器')), true)
}))

test('native command updates follow the selected roundtable member', async () => fixture(async (container) => {
  await act(async () => namedButton(container.querySelector<HTMLElement>('.roundtable-recipients')!, '开发').click())
  const input = container.querySelector<HTMLTextAreaElement>('textarea')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(input, '/')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  assert.equal([...container.querySelectorAll('.chat-skill-menu-name')].some(item => item.textContent === '/native-parity'), true)
  await act(async () => namedButton(container.querySelector<HTMLElement>('.roundtable-recipients')!, '协调').click())
  assert.equal([...container.querySelectorAll('.chat-skill-menu-name')].some(item => item.textContent === '/native-parity'), false)
}))

test('event-backed roundtable forms send actions to the author rather than the selected coordinator', async () => fixture(async (container, requests, snapshot) => {
  snapshot.messages[0].events!.push(...[
    { createSurface: { surfaceId: 'parity-form', catalogId: 'default' } },
    { updateComponents: { surfaceId: 'parity-form', components: [
      { id: 'root', component: 'Column', children: ['submit'] },
      { id: 'submit', component: 'Button', text: '提交验收选择', action: { event: { name: 'submit_parity', context: { answer: 'A' } } } },
    ] } },
  ].map(payload => ({ type: 'CUSTOM', name: 'a2ui.surface', value: payload })))
  await act(async () => refreshRoundtable('fixture', 'parity'))
  const submit = [...container.querySelectorAll<HTMLButtonElement>('button')].find(button => button.textContent?.trim() === '提交验收选择')
  assert.equal(Boolean(submit), true)
  await act(async () => submit!.click())
  const sent = requests.find(request => request.path.endsWith('/roundtable/messages/text'))!
  assert.equal(sent.body.target_agent_id, 'dev')
  assert.match(sent.body.content, /A/)
}))

test('read-only roundtable history cannot submit questions or resume executions', async () => fixture(async (container, requests) => {
  assert.equal(container.querySelector<HTMLButtonElement>('.chat-async-question button')?.disabled, true)
  assert.equal([...container.querySelectorAll('button')].some(button => button.textContent === '重启'), false)
  assert.equal(requests.some(request => request.path.endsWith('/available')), false)
}, true))

test('roundtable question replies target their author even while another recipient is selected', async () => fixture(async (container, requests) => {
  const choice = container.querySelector<HTMLButtonElement>('.chat-async-question button')!
  assert.equal(choice.disabled, false)
  await act(async () => choice.click())
  const sent = requests.find(request => request.path.endsWith('/roundtable/messages/text'))!
  assert.equal(sent.body.target_agent_id, 'dev')
  assert.equal(sent.body.content, '采用方案A')
}))

test('roundtable stopped message recovery retains the exact resumable round', async () => fixture(async (container, requests) => {
  const message = container.querySelector<HTMLElement>('[data-message-id="reply"]')!
  const restart = [...message.querySelectorAll<HTMLButtonElement>('button')].find(button => button.textContent === '重启')
  assert.equal(Boolean(restart), true)
  await act(async () => restart!.click())
  assert.equal(requests.find(request => request.path.endsWith('/roundtable/resume'))?.body.from_round_id, 'round-dev')
}))
