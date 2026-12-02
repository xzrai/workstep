import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act, useLayoutEffect, useRef } from 'react'
import { createRoot } from 'react-dom/client'
import { useTaskConversationScroll } from '../src/hooks/useTaskConversationScroll'
const settle = () => act(async () => { await new Promise(resolve => setTimeout(resolve, 600)) })

import type { ActionRunLike } from '../src/utils/actionConversation'

test('the first history page after live content positions immediately without loading older pages', async () => {
  const { window } = installDomEnvironment()
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  let height = 300
  let olderRequests = 0
  let topBeforePaint = -1
  function Transcript({ history }: { history: unknown[] }) {
    const scroll = useTaskConversationScroll({
      historyMessages: history, liveMessages: {}, events: [], content: '',
      onLoadOlderHistory: () => { olderRequests++ },
    })
    useLayoutEffect(() => { topBeforePaint = scroll.scrollRef.current?.scrollTop ?? -1 })
    return <div ref={node => {
      scroll.scrollRef.current = node
      if (node) Object.defineProperties(node, {
        scrollHeight: { configurable: true, get: () => height },
        clientHeight: { configurable: true, value: 300 },
      })
    }} onScroll={scroll.onScroll} onWheelCapture={scroll.onWheelCapture} />
  }
  try {
    await act(async () => root.render(<Transcript history={[]} />))
    const viewport = host.querySelector('div')!
    await act(async () => viewport.dispatchEvent(new window.Event('scroll', { bubbles: true })))
    assert.equal(olderRequests, 0, 'initial layout scroll is not a request for old history')
    height = 3000
    await act(async () => root.render(<Transcript history={[{ id: 'restored' }]} />))
    assert.equal(topBeforePaint, 2700, 'restored history is positioned before paint')
    height = 3400
    await act(async () => viewport.dispatchEvent(new window.Event('load')))
    assert.equal(viewport.scrollTop, 3100, 'late history images keep the viewport at the bottom immediately')
    await act(async () => viewport.dispatchEvent(new window.WheelEvent('wheel', { bubbles: true, deltaY: -10 })))
    viewport.scrollTop = 0
    await act(async () => viewport.dispatchEvent(new window.Event('scroll', { bubbles: true })))
    assert.equal(olderRequests, 1, 'manual navigation to the top still loads history')
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('stream updates before a queued scroll event do not cancel bottom following', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  let height = 1000
  let following: { current: boolean }
  const frames = new Map<number, FrameRequestCallback>()
  let nextFrame = 0
  const oldFrame = globalThis.requestAnimationFrame
  const oldCancel = globalThis.cancelAnimationFrame
  globalThis.requestAnimationFrame = callback => { frames.set(++nextFrame, callback); return nextFrame }
  globalThis.cancelAnimationFrame = id => { frames.delete(id) }
  function Transcript({ content }: { content: string }) {
    const follow = useRef(true)
    following = follow
    const scroll = useTaskConversationScroll({ historyMessages: [], liveMessages: {}, events: [], content, shouldFollowMessagesRef: follow })
    return <div ref={node => {
      scroll.scrollRef.current = node
      if (node) Object.defineProperties(node, {
        scrollHeight: { configurable: true, get: () => height },
        clientHeight: { configurable: true, value: 100 },
      })
    }} onScroll={scroll.onScroll} />
  }
  try {
    await act(async () => root.render(<Transcript content="baseline" />))
    const viewport = container.querySelector('div')!
    assert.equal(viewport.scrollTop, 900)
    height = 2000
    await act(async () => root.render(<Transcript content="baseline appended" />))
    await act(async () => {
      const callbacks = [...frames.values()]; frames.clear()
      callbacks.forEach(callback => callback(16))
    })
    assert.ok(viewport.scrollTop > 900 && viewport.scrollTop < 1900)
    height = 2200
    await act(async () => root.render(<Transcript content="baseline appended again" />))
    await act(async () => viewport.dispatchEvent(new window.Event('scroll', { bubbles: true })))
    assert.equal(following!.current, true)
    for (let time = 32; time < 1600 && frames.size; time += 16) {
      await act(async () => { const callbacks = [...frames.values()]; frames.clear(); callbacks.forEach(callback => callback(time)) })
    }
    assert.equal(viewport.scrollTop, 2100)
  } finally {
    await act(async () => root.unmount())
    globalThis.requestAnimationFrame = oldFrame
    globalThis.cancelAnimationFrame = oldCancel
    await window.happyDOM.close()
  }
})

for (const unmountWhenHidden of [true, false]) {
  test(`returning to conversation follows latest (${unmountWhenHidden ? 'primary tabs' : 'mobile tabs'})`, async () => {
    const { window } = installDomEnvironment()
    const container = document.body.appendChild(document.createElement('div'))
    const root = createRoot(container)
    const historyMessages: unknown[] = []
    const liveMessages = {}
    const events: unknown[] = []
    let height = 1000
    function Transcript({ active }: { active: boolean }) {
      const scroll = useTaskConversationScroll({ historyMessages, liveMessages, events, content: '', active })
      return <>
        {(!unmountWhenHidden || active) && <div ref={(node) => {
          scroll.scrollRef.current = node
          if (node) Object.defineProperties(node, {
            scrollHeight: { configurable: true, get: () => height },
            clientHeight: { configurable: true, value: 100 },
          })
        }} hidden={!active} onWheelCapture={scroll.onWheelCapture} onScroll={scroll.onScroll} />}
        <output>{scroll.unreadMessages ? 'unread' : 'read'}</output>
      </>
    }
    const render = (active: boolean) => act(async () => root.render(<Transcript active={active} />))
    try {
      await render(true)
      const viewport = container.querySelector('div')!
      await act(async () => viewport.dispatchEvent(new window.WheelEvent('wheel', { bubbles: true, deltaY: -10 })))
      viewport.scrollTop = 200
      await render(false)
      await render(true)
      const restored = container.querySelector('div')!
      assert.equal(restored.scrollTop, 900)
      assert.equal(container.querySelector('output')?.textContent, 'read')
      height = 1200
      await act(async () => restored.dispatchEvent(new window.Event('load')))
      await settle()
      assert.equal(restored.scrollTop, 1100)
    } finally {
      await act(async () => root.unmount())
      container.remove()
      await window.happyDOM.close()
    }
  })
}

test('task shortcut output triggers follow without treating unchanged polling as new content', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const historyMessages: unknown[] = []
  const liveMessages = {}
  const events: unknown[] = []
  const run = { user_message_id: 'u', reply_message_id: 'a', title: '构建', output: '', status: 'running', started_at: '' }
  function Transcript({ runs }: { runs: ActionRunLike[] }) {
    const scroll = useTaskConversationScroll({ historyMessages, liveMessages, events, content: '', actionRuns: runs })
    return <>
      <div ref={scroll.scrollRef} onWheelCapture={scroll.onWheelCapture} />
      <output>{scroll.unreadMessages ? 'unread' : 'read'}</output>
    </>
  }
  const render = (runs: ActionRunLike[]) => act(async () => root.render(<Transcript runs={runs} />))
  try {
    await render([])
    const viewport = container.querySelector('div')!
    let height = 500
    Object.defineProperties(viewport, { scrollHeight: { get: () => height }, clientHeight: { value: 100 } })
    await render([run])
    await settle()
    assert.equal(viewport.scrollTop, 400)
    height = 800
    await render([{ ...run, output: '输出' }])
    await settle()
    assert.equal(viewport.scrollTop, 700)
    await act(async () => viewport.dispatchEvent(new window.WheelEvent('wheel', { bubbles: true, deltaY: -10 })))
    viewport.scrollTop = 200
    await render([{ ...run, output: '输出' }])
    assert.equal(container.querySelector('output')?.textContent, 'read')
    await render([{ ...run, output: '输出\n完成', status: 'succeeded' }])
    assert.equal(viewport.scrollTop, 200)
    assert.equal(container.querySelector('output')?.textContent, 'unread')
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('task transcript follows new messages until the user scrolls away', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  function Transcript({ messages }: { messages: Array<{ id: string }> }) {
    const scroll = useTaskConversationScroll({
      historyMessages: messages,
      liveMessages: {},
      events: [],
      content: '',
    })
    return <>
      <div data-testid="scroll" ref={scroll.scrollRef}
        onScroll={scroll.onScroll} onWheelCapture={scroll.onWheelCapture}>
        <div ref={scroll.contentRef} />
      </div>
      <output>{scroll.unreadMessages ? 'unread' : 'read'}</output>
      <button onClick={scroll.jumpToLatest}>latest</button>
    </>
  }
  try {
    await act(async () => root.render(<Transcript messages={[]} />))
    const viewport = container.querySelector<HTMLDivElement>('[data-testid="scroll"]')!
    Object.defineProperty(viewport, 'scrollHeight', { configurable: true, value: 500 })
    Object.defineProperty(viewport, 'clientHeight', { configurable: true, value: 100 })
    viewport.scrollTo = ({ top }: ScrollToOptions) => { viewport.scrollTop = top ?? 0 }
    await act(async () => root.render(<Transcript messages={[{ id: 'one' }]} />))
    await settle()
    assert.equal(viewport.scrollTop, 400)
    assert.equal(container.querySelector('output')?.textContent, 'read')

    await act(async () => viewport.dispatchEvent(new window.WheelEvent('wheel', {
      bubbles: true, deltaY: -10,
    })))
    await act(async () => root.render(<Transcript messages={[{ id: 'one' }, { id: 'two' }]} />))
    await settle()
    assert.equal(viewport.scrollTop, 400)
    assert.equal(container.querySelector('output')?.textContent, 'unread')

    viewport.scrollTop = 200
    await act(async () => container.querySelector('button')!.click())
    await settle()
    assert.equal(viewport.scrollTop, 400)
    assert.equal(container.querySelector('output')?.textContent, 'read')
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

for (const anchorTop of [80, 1560]) {
  test(`step navigation scrolls only the transcript and pauses bottom follow across updates (anchor ${anchorTop})`, async () => {
    const { window } = installDomEnvironment()
    const container = document.body.appendChild(document.createElement('div'))
    const root = createRoot(container)
    const calls: ScrollToOptions[] = []
    function Transcript({ messages }: { messages: unknown[] }) {
      const scroll = useTaskConversationScroll({ historyMessages: messages, liveMessages: {}, events: [], content: '' })
      return <>
        <div ref={(node) => {
          scroll.scrollRef.current = node
          if (node) {
            Object.defineProperties(node, {
              scrollHeight: { configurable: true, value: 2000 },
              clientHeight: { configurable: true, value: 400 },
            })
            node.getBoundingClientRect = () => ({ top: 100 }) as DOMRect
            node.scrollTo = (options: ScrollToOptions) => { calls.push(options); node.scrollTop = options.top ?? 0 }
          }
        }} onScroll={scroll.onScroll}>
          {messages.length > 0 && <div ref={(node) => {
            scroll.stepLastRef.current.build = node
            if (node) {
              node.getBoundingClientRect = () => ({ top: 100 + anchorTop - (scroll.scrollRef.current?.scrollTop ?? 0) }) as DOMRect
              node.scrollIntoView = () => { throw new Error('must not scroll ancestor containers') }
            }
          }} />}
        </div>
        <button onClick={() => scroll.jumpToStep('build')}>step</button>
      </>
    }
    try {
      await act(async () => root.render(<Transcript messages={[]} />))
      const viewport = container.querySelector('div')!
      await act(async () => container.querySelector('button')!.click())
      // The requested anchor may only appear when history finishes loading.
      await act(async () => root.render(<Transcript messages={[{ id: 'build' }]} />))
      await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)) })
      assert.equal(calls.length, 1)
      assert.equal(viewport.scrollTop, anchorTop)
      await act(async () => viewport.dispatchEvent(new window.Event('scroll', { bubbles: true })))
      await act(async () => root.render(<Transcript messages={[{ id: 'build' }, { id: 'new' }]} />))
      await act(async () => viewport.dispatchEvent(new window.Event('load')))
      assert.equal(viewport.scrollTop, anchorTop)
      // Selecting the same step again must reposition it, too.
      viewport.scrollTop = 300
      await act(async () => container.querySelector('button')!.click())
      await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)) })
      assert.equal(calls.length, 2)
      assert.equal(viewport.scrollTop, anchorTop)
    } finally {
      await act(async () => root.unmount())
      container.remove()
      await window.happyDOM.close()
    }
  })
}
