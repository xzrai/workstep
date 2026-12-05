import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act, useLayoutEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import AssistantChatPanel from '../src/components/AssistantChatPanel'
import { I18nProvider } from '../src/i18n'
import type { ActionRun } from '../src/api/client'
import { useComposerOverlayClearance } from '../src/hooks/useComposerOverlayClearance'

test('composer overlay only repositions the transcript when clearance changes', async () => {
  const { window } = installDomEnvironment()
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  let reads = 0
  Object.defineProperties(window.HTMLElement.prototype, {
    scrollHeight: { configurable: true, get: () => { reads++; return 900 } },
    clientHeight: { configurable: true, value: 400 },
  })
  function Harness({ open }: { open: boolean }) {
    const list = useRef<HTMLDivElement>(null)
    const follow = useRef(true)
    const programmatic = useRef(0)
    const height = useRef(0)
    const { registerOverlay } = useComposerOverlayClearance({
      scrollRef: list, followRef: follow, programmaticRef: programmatic, scrollHeightRef: height,
    })
    return <><div ref={list} data-transcript="" />
      {open && <div ref={node => {
        if (node) node.getBoundingClientRect = () => new window.DOMRect(0, 0, 100, 60)
        registerOverlay(node)
      }} />}
    </>
  }
  try {
    await act(async () => root.render(<Harness open={false} />))
    assert.equal(reads, 0)
    const transcript = host.querySelector<HTMLElement>('[data-transcript]')!
    await act(async () => root.render(<Harness open />))
    assert.equal(reads, 1)
    assert.equal(transcript.scrollTop, 500)
    await act(async () => root.render(<Harness open={false} />))
    assert.equal(reads, 2)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('restored history is already at the bottom in the commit that displays it', async () => {
  const { window } = installDomEnvironment()
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  let height = 400
  let topBeforePaint = -1
  Object.defineProperties(window.HTMLElement.prototype, {
    scrollHeight: { configurable: true, get: () => height },
    clientHeight: { configurable: true, value: 400 },
  })
  function Harness({ id, message, ready }: { id: string; message?: string; ready: boolean }) {
    useLayoutEffect(() => {
      topBeforePaint = host.querySelector<HTMLElement>('.chat-history-scroll')!.scrollTop
    })
    return <AssistantChatPanel projectId="" sessionId={id} title="Chat" scrollKey={id} historyReady={ready}
      messages={message ? [{ id: message, role: 'user', content: message, status: 'succeeded' }] : []}
      running={false} stopping={false} input="" locale="zh-CN" config={{ engines: [] } as never}
      copy={{ emptyIntro: '', thinking: '', me: '用户', meInitials: 'U', agent: '助手', agentInitials: 'AI', placeholder: '', fullPrompt: '', closePrompt: '' }}
      attachmentPrefix="test" onInputChange={() => {}} onSend={() => {}}
      onSendContent={async () => true} onStop={() => {}} />
  }
  const render = (id: string, message?: string, ready = true) => act(async () => root.render(
    <I18nProvider><Harness id={id} message={message} ready={ready} /></I18nProvider>,
  ))
  try {
    await render('first')
    height = 2400
    await render('first', 'restored message')
    assert.equal(topBeforePaint, 2000, 'the first history page is positioned before paint')

    const list = host.querySelector<HTMLElement>('.chat-history-scroll')!
    await act(async () => list.dispatchEvent(new window.WheelEvent('wheel', { bubbles: true, deltaY: -100 })))
    list.scrollTop = 500
    await render('first', 'updated message')
    assert.equal(topBeforePaint, 500, 'updates preserve the reading position')

    height = 3400
    await render('second', 'cached history', false)
    assert.equal(topBeforePaint, 3000, 'switching to cached history positions it before paint')
    height = 4400
    await render('second', 'loaded history')
    assert.equal(topBeforePaint, 4000, 'reconciling cached history positions the completed page before paint')
    height = 4800
    await act(async () => list.dispatchEvent(new window.Event('load')))
    assert.equal(list.scrollTop, 4400, 'late history images keep the viewport at the bottom immediately')
    await act(async () => list.dispatchEvent(new window.WheelEvent('wheel', { bubbles: true, deltaY: -100 })))
    list.scrollTop = 500
    height = 5200
    await act(async () => list.dispatchEvent(new window.Event('load')))
    assert.equal(list.scrollTop, 500, 'late images preserve manual history browsing')
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('shortcut messages and output follow the conversation and respect upward scrolling', async () => {
  const { window } = installDomEnvironment()
  let height = 1000
  const messages: never[] = []
  const run = {
    run_id: 'run', user_message_id: 'action-user', reply_message_id: 'action-reply',
    title: '构建', output: '', status: 'running', started_at: '2026-10-08T10:00:00Z',
  } as ActionRun
  function Harness({ runs }: { runs: ActionRun[] }) {
    return <AssistantChatPanel projectId="" sessionId="s" title="Chat" messages={messages}
      actionRuns={runs} running={false} stopping={false} input="" locale="zh-CN" config={{ engines: [] } as never}
      copy={{ emptyIntro: '', thinking: '', me: '用户', meInitials: 'U', agent: '助手', agentInitials: 'AI', placeholder: '', fullPrompt: '', closePrompt: '' }}
      attachmentPrefix="test" onInputChange={() => {}} onSend={() => {}}
      onSendContent={async () => true} onStop={() => {}} />
  }
  const root = createRoot(window.document.body.appendChild(window.document.createElement('div')) as never)
  const render = (runs: ActionRun[]) => act(async () => root.render(<I18nProvider><Harness runs={runs} /></I18nProvider>))
  try {
    await render([])
    const list = window.document.querySelector<HTMLDivElement>('.chat-history-scroll')!
    Object.defineProperties(list, { scrollHeight: { get: () => height }, clientHeight: { value: 400 } })
    await render([run])
    await act(async () => { await new Promise(resolve => setTimeout(resolve,600)) })
    assert.equal(list.scrollTop, 600)
    height = 1400
    await render([{ ...run, output: '构建输出' }])
    await act(async () => { await new Promise(resolve => setTimeout(resolve,600)) })
    assert.equal(list.scrollTop, 1000)
    await act(async () => list.dispatchEvent(new window.WheelEvent('wheel', { bubbles: true, deltaY: -10 })))
    list.scrollTop = 200
    await act(async () => list.dispatchEvent(new window.Event('scroll')))
    height = 1800
    await render([{ ...run, output: '构建输出\n完成', status: 'succeeded' }])
    assert.equal(list.scrollTop, 200)
    assert.ok(window.document.querySelector('.conversation-new-messages-button.has-label'))
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

for (const width of [390, 1280]) {
test(`upward history paging at width ${width} preloads and preserves viewport`, async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width })
  let requests = 0
  let height = 4000
  const message = (id: string) => ({ id, role: 'user' as const, content: id, status: 'succeeded' as const })
  function Harness() {
    const [messages, setMessages] = useState([message('latest')])
    return <AssistantChatPanel projectId="" sessionId="s" title="Chat" messages={messages}
      running={false} stopping={false} input="" locale="zh-CN" config={{ engines: [] } as never}
      copy={{ emptyIntro: '', thinking: '', me: '用户', meInitials: 'U', agent: '助手', agentInitials: 'AI', placeholder: '', fullPrompt: '', closePrompt: '' }}
      attachmentPrefix="test" onInputChange={() => {}} onSend={() => {}}
      onSendContent={async () => true} onStop={() => {}}
      onLoadOlderHistory={async (beforePrepend) => {
        requests++
        beforePrepend?.()
        height = 4600
        setMessages(current => [message('older'), ...current])
      }} />
  }
  const root = createRoot(window.document.body.appendChild(window.document.createElement('div')) as never)
  try {
    await act(async () => root.render(<I18nProvider><Harness /></I18nProvider>))
    const list = window.document.querySelector<HTMLDivElement>('.chat-history-scroll')!
    Object.defineProperties(list, { scrollHeight: { get: () => height }, clientHeight: { value: 400 } })
    list.scrollTop = width === 390 ? 1800 : 60
    await act(async () => list.dispatchEvent(new window.Event('scroll')))
    assert.equal(requests, 0)
    // Mobile preloads three screens before the top, desktop keeps its 40px trigger.
    list.scrollTop = width === 390 ? 1100 : 30
    await act(async () => list.dispatchEvent(new window.Event('scroll')))
    assert.equal(requests, 1)
    assert.equal(list.scrollTop, width === 390 ? 1700 : 630)
    assert.equal(window.document.querySelector('.conversation-new-messages-button.has-label'), null)
    assert.match(list.textContent || '', /older.*latest/s)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
}


test('welcome hides while running or after the first message', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const render = (hasMessage = false, running = false) => act(async () => root.render(
    <I18nProvider><AssistantChatPanel projectId="" title="Chat"
      messages={hasMessage ? [{ id: 'first', role: 'user', content: '你好', timestamp: '' }] : []}
      welcome running={running} stopping={false} input="" locale="zh-CN" config={{ engines: [] } as never}
      copy={{ emptyIntro: '你想在 minidoc 中完成什么？', thinking: '', me: '用户', meInitials: 'U', agent: '助手', agentInitials: 'AI', placeholder: '', fullPrompt: '', closePrompt: '' }}
      attachmentPrefix="test" onInputChange={() => {}} onSend={() => {}}
      onSendContent={async () => true} onStop={() => {}} /></I18nProvider>
  ))
  try {
    await render()
    assert.match(document.querySelector('.chat-session-welcome')?.textContent || '', /minidoc/)
    await render(false, true)
    assert.ok(document.querySelector('.chat-session-welcome') === null)
    await render(true)
    assert.ok(document.querySelector('.chat-session-welcome') === null)
    await render()
    assert.ok(document.querySelector('.chat-session-welcome'))
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('compact paged history reveals the latest rows first and anchors manual browsing between batches', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 388, height: 797 })
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  const rows = () => Array.from(host.querySelectorAll('[data-message-id]'), row => row.getAttribute('data-message-id'))
  const messages = Array.from({ length: 20 }, (_, i) => ({ id: String(i), role: 'user' as const, content: String(i) }))
  const pending = new Map<number, FrameRequestCallback>()
  const raf = globalThis.requestAnimationFrame
  const caf = globalThis.cancelAnimationFrame
  let frame = 0
  globalThis.requestAnimationFrame = cb => { pending.set(++frame, cb); return frame }
  globalThis.cancelAnimationFrame = id => { pending.delete(id) }
  Object.defineProperties(window.HTMLElement.prototype, {
    scrollHeight: { configurable: true, get: () => rows().length * 200 },
    clientHeight: { configurable: true, value: 400 },
  })
  const older = messages.map(row => ({ ...row, id: 'older-' + row.id }))
  let loaded = messages
  let requests = 0
  const render = (id: string) => act(async () => root.render(<I18nProvider>
    <AssistantChatPanel projectId="" sessionId={id} title="Chat" messages={loaded}
      running={false} stopping={false} input="" locale="zh-CN" config={{ engines: [] } as never}
      copy={{ emptyIntro: '', thinking: '', me: '用户', meInitials: 'U', agent: '助手', agentInitials: 'AI', placeholder: '', fullPrompt: '', closePrompt: '' }}
      attachmentPrefix="test" onInputChange={() => {}} onSend={() => {}}
      onSendContent={async () => true} onStop={() => {}} onLoadOlderHistory={async before => {
        if (loaded !== messages) return
        requests++
        before?.()
        loaded = [...older, ...messages]
        await render(id)
      }} />
  </I18nProvider>))
  try {
    await render('first')
    assert.deepEqual(rows(), ['16', '17', '18', '19'])
    const list = host.querySelector<HTMLElement>('.chat-history-scroll')!
    await act(async () => list.dispatchEvent(new window.WheelEvent('wheel', { bubbles: true, deltaY: -80 })))
    list.scrollTop = 320
    const advanceFrames = async () => {
      for (let i = 0; i < 4; i++) {
        const callbacks = [...pending.values()]
        pending.clear()
        await act(async () => callbacks.forEach(cb => cb(performance.now())))
      }
    }
    await advanceFrames()
    assert.equal(rows().length, 12)
    assert.equal(list.scrollTop, 1920)
    await advanceFrames()
    assert.equal(rows().length, 12, 'first page stops mounting beyond the preload range')
    for (const count of [16, 20]) {
      list.scrollTop = 600
      await act(async () => list.dispatchEvent(new window.Event('scroll')))
      await advanceFrames()
      assert.equal(rows().length, count)
      assert.equal(list.scrollTop, 1400)
      assert.equal(requests, 0)
    }
    assert.deepEqual(rows(), messages.map(row => row.id))
    list.scrollTop = 600
    await act(async () => list.dispatchEvent(new window.Event('scroll')))
    assert.equal(requests, 1)
    assert.equal(rows().length, 24)
    assert.equal(list.scrollTop, 1400)
    await advanceFrames()
    assert.equal(rows().length, 24, 'offscreen history waits while the reader is stationary')
    while (rows().length < 40) {
      const before = rows().length
      list.scrollTop = 600
      await act(async () => list.dispatchEvent(new window.Event('scroll')))
      await advanceFrames()
      assert.equal(rows().length, before + 4)
      assert.equal(list.scrollTop, 1400)
    }
    assert.deepEqual(rows(), loaded.map(row => row.id))
    assert.equal(requests, 1)
    loaded = messages
    await render('second')
    assert.deepEqual(rows(), ['16', '17', '18', '19'])
    assert.equal(list.scrollTop, 400)
  } finally {
    await act(async () => root.unmount())
    globalThis.requestAnimationFrame = raf
    globalThis.cancelAnimationFrame = caf
    await window.happyDOM.close()
  }
})
