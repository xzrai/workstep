import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { pendingMessageInsertApi } from '../src/api/client'
import { useAssistantPendingInserts } from '../src/hooks/useAssistantPendingInserts'
import { I18nProvider } from '../src/i18n'
import { usePendingMessageInsertStore } from '../src/stores/pendingMessageInsertStore'

function PendingHarness({ onSendContent, status = 'running', messageId = 'running-1', sessionId = 'session-1', prepared, reviewing = false }: {
  onSendContent: (content: string, ids: string[]) => Promise<boolean>
  status?: 'running' | 'stopped'
  messageId?: string
  sessionId?: string
  prepared?: string
  reviewing?: boolean
}) {
  const [input, setInput] = useState('  稍后执行  ')
  const pending = useAssistantPendingInserts({
    projectId: 'project-1',
    sessionId,
    messages: [{ id: messageId, role: 'assistant', status, engine: 'claude', ...(reviewing ? {
      response_review: { kind: 'review', outcome: 'running', turn_id: 'turn-1', reply_id: 'main-reply' },
    } : {}) }],
    input,
    onInputChange: setInput,
    supportsLiveInsert: true,
    onSendContent,
  })
  return <>
    <button type="button" data-queue onClick={() => { void pending.queueCurrentInput(prepared) }}>排队</button>
    <button type="button" data-new-draft onClick={() => setInput('下一条消息')}>新草稿</button>
    <span data-enabled>{String(pending.queueEnabled)}</span>
    <span data-input>{input}</span>
    <span data-error>{pending.error}</span>
    {pending.panel}
  </>
}

test('pressing send from the composer during review bypasses the pending queue', async () => {
  const { window, document } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = { ...pendingMessageInsertApi }
  const sent: Array<[string, string[]]> = []
  let queued = 0
  pendingMessageInsertApi.list = async () => ({ items: [] })
  pendingMessageInsertApi.create = async () => { queued++; throw new Error('unexpected queue') }
  try {
    await act(async () => root.render(<I18nProvider><PendingHarness reviewing onSendContent={async (content, ids) => {
      sent.push([content, ids])
      return true
    }} /></I18nProvider>))
    await act(async () => container.querySelector<HTMLButtonElement>('[data-queue]')?.click())
    assert.deepEqual(sent, [['稍后执行', []]])
    assert.equal(queued, 0)
    assert.equal(container.querySelector('[data-input]')?.textContent, '')
  } finally {
    Object.assign(pendingMessageInsertApi, original)
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

for (const prepared of [undefined, '稍后执行\n\n![camera.jpg](.workstep/uploads/frame.jpg)']) test(`assistant pending insert stays queued after failed send and clears on success (camera=${Boolean(prepared)})`, async () => {
  const { window } = installDomEnvironment()
  const container = window.document.body.appendChild(window.document.createElement('div'))
  const root = createRoot(container as never)
  const originals = { ...pendingMessageInsertApi }
  const created: Array<[string, string, string]> = []
  const removed: string[] = []
  const sent: Array<[string, string[]]> = []
  let sendSucceeds = false
  pendingMessageInsertApi.list = async () => ({ items: [] })
  pendingMessageInsertApi.create = async (projectId, targetMessageId, content) => {
    created.push([projectId, targetMessageId, content])
    return { id: 'insert-1', target_message_id: targetMessageId, content } as never
  }
  pendingMessageInsertApi.remove = async (_projectId, id) => {
    removed.push(id)
    return { deleted: true }
  }
  usePendingMessageInsertStore.setState({ queues: {}, loaded: {}, loading: {} })
  try {
    await act(async () => root.render(<I18nProvider><PendingHarness prepared={prepared} onSendContent={async (content, ids) => {
      sent.push([content, ids])
      return sendSucceeds
    }} /></I18nProvider>))
    assert.equal(container.querySelector('[data-enabled]')?.textContent, 'true')
    await act(async () => (container.querySelector('[data-queue]') as HTMLButtonElement).click())
    assert.deepEqual(created, [['project-1', 'running-1', prepared ?? '稍后执行']])
    assert.equal(container.querySelector('[data-input]')?.textContent, '')
    const send = container.querySelector('[role="region"] .pending-insert-button--send') as HTMLButtonElement
    assert.ok(send)
    assert.equal(container.querySelector('[role="region"]')?.getAttribute('style'), null)
    assert.equal(send.getAttribute('style'), null)
    assert.equal(container.querySelector('[role="region"] [style]'), null)

    await act(async () => send.click())
    assert.deepEqual(sent, [[prepared ?? '稍后执行', ['insert-1']]])
    assert.deepEqual(removed, [])
    assert.ok(container.querySelector('[role="region"]'))

    sendSucceeds = true
    await act(async () => send.click())
    assert.deepEqual(removed, ['insert-1'])
    assert.equal(container.querySelector('[role="region"]'), null)
  } finally {
    Object.assign(pendingMessageInsertApi, originals)
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('stopped assistant reply reloads its persisted pending inserts after refresh', async () => {
  const { window } = installDomEnvironment()
  const container = window.document.body.appendChild(window.document.createElement('div'))
  const root = createRoot(container as never)
  const originalList = pendingMessageInsertApi.list
  const requests: Array<[string, string]> = []
  pendingMessageInsertApi.list = async (projectId, targetMessageId) => {
    requests.push([projectId, targetMessageId])
    return { items: [{
      id: 'saved-1', target_message_id: targetMessageId, content: '刷新前排队的消息',
      position: 0, username: '测试用户', created_at: '', updated_at: '',
    }] }
  }
  usePendingMessageInsertStore.setState({ queues: {}, loaded: {}, loading: {} })
  try {
    await act(async () => root.render(<I18nProvider><PendingHarness
      status="stopped" onSendContent={async () => true}
    /></I18nProvider>))
    assert.deepEqual(requests, [['project-1', 'running-1']])
    assert.match(container.querySelector('[role="region"]')?.textContent || '', /刷新前排队的消息/)
    assert.equal(container.querySelector('[data-enabled]')?.textContent, 'false')
  } finally {
    pendingMessageInsertApi.list = originalList
    await act(async () => root.unmount())
    usePendingMessageInsertStore.setState({ queues: {}, loaded: {}, loading: {} })
    await window.happyDOM.close()
  }
})


test('rapid repeated queue and send actions submit each message only once', async () => {
  const { window, document } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = { ...pendingMessageInsertApi }
  let finishCreate!: () => void
  let finishSend!: (sent: boolean) => void
  let creates = 0
  let sends = 0
  pendingMessageInsertApi.list = async () => ({ items: [] })
  pendingMessageInsertApi.create = async (_project, target, content) => {
    creates++
    await new Promise<void>(resolve => { finishCreate = resolve })
    return { id: 'insert-1', target_message_id: target, content } as never
  }
  pendingMessageInsertApi.remove = async () => ({ deleted: true })
  usePendingMessageInsertStore.setState({ queues: {}, loaded: {}, loading: {} })
  try {
    await act(async () => root.render(<I18nProvider><PendingHarness onSendContent={async () => {
      sends++
      return new Promise<boolean>(resolve => { finishSend = resolve })
    }} /></I18nProvider>))
    await act(async () => {
      const queue = container.querySelector('[data-queue]') as HTMLButtonElement
      queue.click(); queue.click(); queue.click()
    })
    assert.equal(creates, 1, 'slow create must not enqueue the same draft three times')
    await act(async () => finishCreate())
    assert.equal(container.querySelector('[data-input]')?.textContent, '')
    await act(async () => {
      const send = container.querySelector('.pending-insert-button--send') as HTMLButtonElement
      send.click(); send.click(); send.click()
    })
    assert.equal(sends, 1, 'queued sends must be guarded before React commits disabled state')
    await act(async () => finishSend(false))
    await act(async () => (container.querySelector('.pending-insert-button--send') as HTMLButtonElement).click())
    assert.equal(sends, 2, 'failed sends remain retryable')
    await act(async () => finishSend(true))
  } finally {
    Object.assign(pendingMessageInsertApi, originals)
    await act(async () => root.unmount())
    usePendingMessageInsertStore.setState({ queues: {}, loaded: {}, loading: {} })
    await window.happyDOM.close()
  }
})


test('slow queue acknowledgement preserves a newly edited draft and failed creates can retry', async () => {
  const { window, document } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = { ...pendingMessageInsertApi }
  let finish!: () => void
  let fail = true
  pendingMessageInsertApi.list = async () => ({ items: [] })
  pendingMessageInsertApi.create = async (_project, target, content) => {
    if (fail) throw new Error('queue unavailable')
    await new Promise<void>(resolve => { finish = resolve })
    return { id: 'insert-1', target_message_id: target, content } as never
  }
  usePendingMessageInsertStore.setState({ queues: {}, loaded: {}, loading: {} })
  try {
    await act(async () => root.render(<I18nProvider><PendingHarness onSendContent={async () => true} /></I18nProvider>))
    const queue = () => (container.querySelector('[data-queue]') as HTMLButtonElement).click()
    await act(async () => queue())
    assert.match(container.querySelector('[data-error]')?.textContent || '', /queue unavailable/)
    assert.equal(container.querySelector('[data-input]')?.textContent, '  稍后执行  ')
    fail = false
    await act(async () => queue())
    await act(async () => (container.querySelector('[data-new-draft]') as HTMLButtonElement).click())
    await act(async () => finish())
    assert.equal(container.querySelector('[data-input]')?.textContent, '下一条消息')
    assert.equal(container.querySelector('[data-error]')?.textContent, '')
  } finally {
    Object.assign(pendingMessageInsertApi, originals)
    await act(async () => root.unmount())
    usePendingMessageInsertStore.setState({ queues: {}, loaded: {}, loading: {} })
    await window.happyDOM.close()
  }
})

test('immediate delivery bypasses queue creation and preserves a failed draft for retry', async () => {
  const { window, document } = installDomEnvironment()
  window.localStorage.setItem('workstep.immediateMessageInsert', 'true')
  const originals = { ...pendingMessageInsertApi }
  const sent: string[][] = []
  let creates = 0
  pendingMessageInsertApi.list = async () => ({ items: [] })
  pendingMessageInsertApi.create = async () => { creates++; throw new Error('unexpected create') }
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><PendingHarness onSendContent={async (text, ids) => {
      sent.push([text, ...ids])
      return sent.length === 2
    }} /></I18nProvider>))
    const submit = () => (container.querySelector('[data-queue]') as HTMLButtonElement).click()
    await act(async () => submit())
    assert.equal(container.querySelector('[data-input]')?.textContent, '  稍后执行  ')
    await act(async () => submit())
    assert.deepEqual(sent, [['稍后执行'], ['稍后执行']])
    assert.equal(creates, 0)
    assert.equal(container.querySelector('[data-input]')?.textContent, '')
  } finally {
    Object.assign(pendingMessageInsertApi, originals)
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('live insert clears the submitted draft when the reply changes before acknowledgement', async () => {
  const { window, document } = installDomEnvironment()
  window.localStorage.setItem('workstep.immediateMessageInsert', 'true')
  const originalList = pendingMessageInsertApi.list
  pendingMessageInsertApi.list = async () => ({ items: [] })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  let finish!: (sent: boolean) => void
  const send = () => new Promise<boolean>(resolve => { finish = resolve })
  const render = (messageId: string, sessionId: string) => act(async () => root.render(
    <I18nProvider><PendingHarness messageId={messageId} sessionId={sessionId} onSendContent={send} /></I18nProvider>,
  ))
  try {
    for (const [session, edit, expected] of [
      ['session-2', false, '  稍后执行  '],
      ['session-1', false, ''],
      ['session-1', true, '下一条消息'],
    ] as const) {
      await render('reply-1', 'session-1')
      await act(async () => (container.querySelector('[data-queue]') as HTMLButtonElement).click())
      await render('reply-2', session)
      if (edit) await act(async () => (container.querySelector('[data-new-draft]') as HTMLButtonElement).click())
      await act(async () => finish(true))
      assert.equal(container.querySelector('[data-input]')?.textContent, expected)
      await act(async () => root.render(null))
    }
  } finally {
    pendingMessageInsertApi.list = originalList
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
