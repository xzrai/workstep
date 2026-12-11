import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act, createRef } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { pendingMessageInsertApi, workflowGenApi } from '../src/api/client'
import AiFlowChat, { type AiFlowChatHandle } from '../src/components/AiFlowChat'
import { useWorkflowGenStore } from '../src/stores/workflowGenStore'
import { usePendingMessageInsertStore } from '../src/stores/pendingMessageInsertStore'

for (const [failStop, remap] of [[false, false], [true, false], [false, true]]) test(`discard waits for submission (remap=${remap}) and ${failStop ? 'preserves session when stop fails' : 'stops accepted session'}`, async () => {
  const { window } = installDomEnvironment()
  Object.defineProperty(globalThis, 'CSSStyleSheet', { configurable: true, value: window.CSSStyleSheet })
  const originalFetch = globalThis.fetch, originalChat = workflowGenApi.chat, originalStop = workflowGenApi.stop
  const el = document.body.appendChild(document.createElement('div')), root = createRoot(el)
  const ref = createRef<AiFlowChatHandle>()
  let accept!: (value: any) => void
  let sid = ''
  const stops: string[] = []
  try {
    useLocaleStore.setState({ locale: 'zh-CN' }); useWorkflowGenStore.setState({ sessions: {} })
    globalThis.fetch = (async () => new Response(JSON.stringify({ assistants: [], providers: [], skills: [], items: [] }), { headers: { 'Content-Type': 'application/json' } })) as never
    workflowGenApi.chat = (async (_p, _c, session) => { sid = session!; return await new Promise(done => { accept = done }) }) as never
    workflowGenApi.stop = (async (session, project) => { assert.equal(project, 'p'); stops.push(session); return { stopped: !failStop } }) as never
    await act(async () => root.render(<I18nProvider><AiFlowChat ref={ref} projectId="p" initialMessage="创建发布流程" /></I18nProvider>))
    assert.equal(ref.current?.hasContent(), true)
    await act(async () => el.querySelector<HTMLButtonElement>('.chat-input-send')!.click())
    let discarded = false
    let failure = ''
    let discard!: Promise<void>
    await act(async () => { discard = ref.current!.discard().then(() => { discarded = true }, error => { failure = error.message }) })
    assert.equal(discarded, false)
    assert.equal(stops.length, 0, 'must wait for the backend to accept before stopping')
    await act(async () => {
      accept({session_id:remap ? 'canonical' : sid,turn_id:'u',assistant_message_id:'a',status:'queued'})
      await discard
    })
    assert.deepEqual(stops, [remap ? 'canonical' : sid])
    if (remap) assert.equal(Boolean(useWorkflowGenStore.getState().sessions[sid]), false)
    assert.equal(discarded, !failStop)
    if (failStop) {
      assert.match(failure, /停止失败/)
      assert.equal(useWorkflowGenStore.getState().sessions[sid]?.running, true)
    } else assert.equal(Boolean(useWorkflowGenStore.getState().sessions[sid]), false)
  } finally {
    await act(async () => root.unmount()); el.remove()
    workflowGenApi.chat = originalChat; workflowGenApi.stop = originalStop; globalThis.fetch = originalFetch
    useWorkflowGenStore.setState({sessions:{}}); await window.happyDOM.close()
  }
})


test('running flow chat keeps drafts editable and queues inserts on its accepted reply', async () => {
  const { window } = installDomEnvironment()
  Object.defineProperty(globalThis, 'CSSStyleSheet', { configurable: true, value: window.CSSStyleSheet })
  const originalFetch = globalThis.fetch, originalChat = workflowGenApi.chat
  const pendingApi = { ...pendingMessageInsertApi }
  const el = document.body.appendChild(document.createElement('div')), root = createRoot(el)
  const queued: string[][] = []
  let chatCalls = 0
  try {
    useLocaleStore.setState({ locale: 'zh-CN' })
    useWorkflowGenStore.setState({ sessions: {} })
    usePendingMessageInsertStore.setState({ queues: {}, loaded: {}, loading: {} })
    globalThis.fetch = (async () => Response.json({ assistants: [], providers: [], skills: [], items: [] })) as never
    workflowGenApi.chat = (async () => {
      chatCalls++
      return {session_id:'canonical-flow',turn_id:'u',assistant_message_id:'reply',status:'queued'}
    }) as never
    pendingMessageInsertApi.list = async () => ({ items: [] })
    pendingMessageInsertApi.create = async (project, target, content) => {
      queued.push([project, target, content])
      return { id: 'queued-1', target_message_id: target, content } as never
    }
    await act(async () => root.render(<I18nProvider><AiFlowChat projectId="p" initialMessage="创建流程" /></I18nProvider>))
    await act(async () => el.querySelector<HTMLButtonElement>('.chat-input-send')!.click())
    const input = el.querySelector<HTMLTextAreaElement>('textarea')!
    assert.equal(input.disabled, false, 'running workflow replies must allow continued typing')
    const type = async (value: string) => act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')!.set!.call(input, value)
      input.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    await type('补充目标')
    await act(async () => el.querySelector<HTMLButtonElement>('.chat-input-send')!.click())
    assert.deepEqual(queued, [['p', 'reply', '补充目标']])
    assert.equal(chatCalls, 1, 'the running reply receives a queue item rather than another chat submission')
    assert.equal(input.value, '')
    assert.equal(input.disabled, false)
    assert.match(el.querySelector('.pending-inserts-panel')?.textContent || el.textContent || '', /补充目标/)
    await type('继续输入')
    assert.equal(input.value, '继续输入')
    assert.equal(useWorkflowGenStore.getState().sessions['canonical-flow'].running, true)
  } finally {
    await act(async () => root.unmount()); el.remove()
    Object.assign(pendingMessageInsertApi, pendingApi)
    workflowGenApi.chat = originalChat; globalThis.fetch = originalFetch
    useWorkflowGenStore.setState({ sessions: {} })
    usePendingMessageInsertStore.setState({ queues: {}, loaded: {}, loading: {} })
    await window.happyDOM.close()
  }
})
