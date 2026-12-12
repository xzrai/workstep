// Must stay the first import: react-dom snapshots canUseDOM when it is loaded,
// and without a DOM at that moment textarea onChange events never fire.
import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { useState } from 'react'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import AssistantChatPanel from '../src/components/AssistantChatPanel'
import ChatInput from '../src/components/ChatInput'
import ChatInputTextSegment from '../src/components/ChatInputTextSegment'
import DigitalPersonHomeComposer from '../src/components/digital-person/DigitalPersonHomeComposer'
import { useGatewaySessionStore } from '../src/stores/gatewaySessionStore'
import { resizeComposerTextarea } from '../src/utils/composerResize'
import { I18nProvider } from '../src/i18n'

/* Regression guard for the composer + IME interaction.

   While the input method owns the textarea the committed value is stale, so any
   re-render that writes that stale value back to the DOM aborts the composition
   (the candidate window disappears and the half-typed text is lost) and
   collapses the content, which clamps the scrollable composer body to the top —
   the scrollbar jumping up when picking a candidate. */

/** Assign the value through the native setter so React sees a real change. */
function setNativeValue(window: ReturnType<typeof installDomEnvironment>['window'], element: HTMLTextAreaElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')?.set
  assert.ok(setter, 'textarea value setter must exist')
  setter.call(element, value)
}

function dispatch(element: EventTarget, type: string) {
  element.dispatchEvent(new Event(type, { bubbles: true }))
}

function ComposerHarness({ onValueChange }: { onValueChange?: (value: string) => void }) {
  const [value, setValue] = useState('')
  const [, setTick] = useState(0)
  return (
    <I18nProvider>
      <ChatInput
        value={value}
        onChange={(next) => {
          setValue(next)
          onValueChange?.(next)
        }}
        onSend={() => {}}
        placeholder="输入消息"
      />
      <button type="button" data-testid="rerender" onClick={() => setTick((tick) => tick + 1)}>
        rerender
      </button>
    </I18nProvider>
  )
}

async function renderHarness(window: ReturnType<typeof installDomEnvironment>['window'], onValueChange?: (value: string) => void) {
  const container = window.document.body.appendChild(window.document.createElement('div'))
  let root!: Root
  await act(async () => {
    root = createRoot(container as never)
    root.render(<ComposerHarness onValueChange={onValueChange} />)
    await Promise.resolve()
  })
  return { root, container }
}

test('IME composition keeps the textarea DOM value through unrelated re-renders', async () => {
  const { window } = installDomEnvironment()
  const committed: string[] = []
  try {
    const { root } = await renderHarness(window, (value) => committed.push(value))
    const textarea = window.document.querySelector('textarea') as HTMLTextAreaElement
    assert.ok(textarea, 'composer renders a textarea')

    // Committed baseline text typed without an IME.
    await act(async () => {
      setNativeValue(window, textarea, '第一行内容\n')
      dispatch(textarea, 'input')
    })
    assert.equal(committed.at(-1), '第一行内容\n')

    // The IME takes over: pre-edit text lives only in the DOM.
    await act(async () => {
      dispatch(textarea, 'compositionstart')
      setNativeValue(window, textarea, '第一行内容\nnihao')
      dispatch(textarea, 'input')
    })
    assert.equal(textarea.value, '第一行内容\nnihao')
    assert.equal(committed.at(-1), '第一行内容\n', 'composition must not commit yet')

    // Any re-render (polling, caret bookkeeping, …) must not write the stale
    // committed value back — that is what closed the candidate window.
    const rerender = window.document.querySelector('[data-testid="rerender"]') as HTMLElement
    await act(async () => { rerender.click() })
    assert.equal(textarea.value, '第一行内容\nnihao', 'stale value must not reset the IME draft')

    // A caret move while composing (picking a candidate) must not disturb the
    // draft either — the composer is not told about it, so nothing re-renders.
    await act(async () => {
      textarea.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
    })
    assert.equal(textarea.value, '第一行内容\nnihao', 'caret moves during composition keep the draft')
    assert.equal(committed.at(-1), '第一行内容\n', 'caret moves during composition must not commit')

    // Committing the candidate keeps the text and resumes normal updates.
    await act(async () => {
      setNativeValue(window, textarea, '第一行内容\n你好')
      dispatch(textarea, 'input')
      dispatch(textarea, 'compositionend')
    })
    assert.equal(textarea.value, '第一行内容\n你好')
    assert.equal(committed.at(-1), '第一行内容\n你好')

    // After composition the textarea is driven by the parent value again.
    await act(async () => {
      setNativeValue(window, textarea, '第一行内容\n你好！')
      dispatch(textarea, 'input')
    })
    assert.equal(committed.at(-1), '第一行内容\n你好！')

    await act(async () => { root.unmount() })
  } finally {
    await window.happyDOM.close()
  }
})

test('composer scroll offset survives auto-resize while typing', async () => {
  const { window } = installDomEnvironment()
  try {
    const { root } = await renderHarness(window)
    const scroller = window.document.querySelector('.chat-input-editor') as HTMLElement
    const textarea = window.document.querySelector('textarea') as HTMLTextAreaElement
    assert.ok(scroller && textarea)

    // happy-dom has no layout engine: fake a tall document scrolled down.
    Object.defineProperty(textarea, 'scrollHeight', { configurable: true, value: 400 })
    let scrollTop = 120
    Object.defineProperty(scroller, 'scrollTop', {
      configurable: true,
      get: () => scrollTop,
      set: (value: number) => { scrollTop = value },
    })

    resizeComposerTextarea(textarea)
    assert.equal(scroller.scrollTop, 120, 'measuring must not scroll the composer to the top')
    assert.equal(textarea.style.height, '400px')

    await act(async () => {
      dispatch(textarea, 'compositionstart')
      setNativeValue(window, textarea, 'composing text')
      dispatch(textarea, 'input')
    })
    assert.equal(scroller.scrollTop, 120, 'IME updates must not move the scrollbar')

    await act(async () => {
      dispatch(textarea, 'compositionend')
    })
    assert.equal(scroller.scrollTop, 120, 'committing a candidate must not move the scrollbar')

    await act(async () => { root.unmount() })
  } finally {
    await window.happyDOM.close()
  }
})

test('auto-resize caps the textarea at the composer editor area', async () => {
  const { window } = installDomEnvironment()
  try {
    const { root } = await renderHarness(window)
    const scroller = window.document.querySelector('.chat-input-editor') as HTMLElement
    const textarea = window.document.querySelector('textarea') as HTMLTextAreaElement
    assert.ok(scroller && textarea)

    // happy-dom has no layout engine: fake a capped editor with a huge content height.
    Object.defineProperty(scroller, 'clientHeight', { configurable: true, value: 120 })
    Object.defineProperty(textarea, 'scrollHeight', { configurable: true, value: 4000 })
    resizeComposerTextarea(textarea)
    assert.equal(textarea.style.height, '120px', 'a huge value must not grow the textarea past the editor area')

    Object.defineProperty(textarea, 'scrollHeight', { configurable: true, value: 80 })
    resizeComposerTextarea(textarea)
    assert.equal(textarea.style.height, '80px', 'content shorter than the cap keeps its natural height')

    await act(async () => { root.unmount() })
  } finally {
    await window.happyDOM.close()
  }
})

/* Typing latency guards: the auto-resize forces a synchronous layout, so each
   content change must be measured exactly once, the ref must not be
   detached/reattached per keystroke, and composing must not re-render the
   composer around the textarea. */

function SegmentHarness({
  counters,
  onCommit,
}: {
  counters: { renders: number; attaches: number; cursorMoves: number }
  onCommit: (text: string, cursor: number) => void
}) {
  const [markdown, setMarkdown] = useState('')
  counters.renders += 1
  return (
    <div className="chat-input-editor">
      <ChatInputTextSegment
        markdown={markdown}
        onElement={() => { counters.attaches += 1 }}
        onCommitText={(text, cursor) => {
          setMarkdown(text)
          onCommit(text, cursor)
        }}
        onCursorMove={() => { counters.cursorMoves += 1 }}
        onFocusElement={() => {}}
        onBlurElement={() => {}}
      />
    </div>
  )
}

test('typing measures the height once per change and never re-attaches the ref', async () => {
  const { window } = installDomEnvironment()
  const counters = { renders: 0, attaches: 0, cursorMoves: 0 }
  const committed: string[] = []
  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    let root!: Root
    await act(async () => {
      root = createRoot(container as never)
      root.render(<SegmentHarness counters={counters} onCommit={(text) => committed.push(text)} />)
      await Promise.resolve()
    })
    const textarea = window.document.querySelector('textarea') as HTMLTextAreaElement
    assert.ok(textarea)

    // Count measurements through the only layout read the resize performs.
    let measures = 0
    Object.defineProperty(textarea, 'scrollHeight', {
      configurable: true,
      get: () => { measures += 1; return 400 },
    })

    assert.equal(counters.attaches, 1, 'the ref is attached once on mount')

    // Plain (non-IME) typing: one measurement, no ref churn.
    const measuresBefore = measures
    const rendersBefore = counters.renders
    await act(async () => {
      setNativeValue(window, textarea, 'hello')
      dispatch(textarea, 'input')
    })
    assert.equal(committed.at(-1), 'hello')
    assert.equal(measures - measuresBefore, 1, 'committed typing measures the height once')
    assert.equal(counters.attaches, 1, 'committed typing must not re-attach the ref')
    assert.equal(counters.renders - rendersBefore, 1, 'committed typing re-renders the composer once')

    // IME composition: the composer around the textarea does not re-render, the
    // draft stays local, and nothing is committed until compositionend.
    const rendersAtComposition = counters.renders
    await act(async () => {
      dispatch(textarea, 'compositionstart')
      setNativeValue(window, textarea, 'hellonihao')
      dispatch(textarea, 'input')
      setNativeValue(window, textarea, 'hello ni hao')
      dispatch(textarea, 'input')
    })
    assert.equal(counters.renders, rendersAtComposition, 'composing must not re-render the composer')
    assert.equal(committed.at(-1), 'hello', 'composing must not commit')
    assert.equal(counters.attaches, 1, 'composing must not re-attach the ref')
    assert.equal(textarea.value, 'hello ni hao')
    assert.ok(measures - measuresBefore <= 3, 'each composed update measures at most once')

    // A caret move while composing (picking a candidate) must not reach the
    // composer — that re-render is what used to reset the draft.
    await act(async () => {
      textarea.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
    })
    assert.equal(counters.cursorMoves, 0, 'caret moves during composition stay local')
    assert.equal(textarea.value, 'hello ni hao')

    await act(async () => {
      setNativeValue(window, textarea, 'hello 你好')
      dispatch(textarea, 'input')
      dispatch(textarea, 'compositionend')
    })
    assert.equal(committed.at(-1), 'hello 你好')
    assert.equal(textarea.value, 'hello 你好')

    // After composition the caret is reported to the composer again.
    await act(async () => {
      textarea.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
    })
    assert.equal(counters.cursorMoves, 1, 'caret moves are reported once composition ends')

    await act(async () => { root.unmount() })
  } finally {
    await window.happyDOM.close()
  }
})

test('ordinary input resumes draft updates after an interrupted IME composition', async () => {
  const { window } = installDomEnvironment()
  window.innerWidth = 390
  const committed: string[] = []
  const { root } = await renderHarness(window, value => committed.push(value))
  try {
    const field = window.document.querySelector('textarea') as HTMLTextAreaElement
    await act(async () => {
      field.focus()
      dispatch(field, 'compositionstart')
      setNativeValue(window, field, 'nihao')
      field.dispatchEvent(new window.InputEvent('input', {
        bubbles: true, isComposing: true, inputType: 'insertCompositionText',
      }))
    })
    assert.deepEqual(committed, [])

    await act(async () => {
      setNativeValue(window, field, '你好！')
      field.dispatchEvent(new window.InputEvent('input', {
        bubbles: true, isComposing: false, inputType: 'insertText',
      }))
    })
    assert.equal(committed.at(-1), '你好！')
    assert.ok(window.document.activeElement === field)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('running assistant without an active running message keeps textarea enabled and focused on mobile', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 390 })
  const container = window.document.body.appendChild(window.document.createElement('div'))
  const root = createRoot(container as never)
  let sends = 0
  const baseCopy = {
    emptyIntro: '', thinking: '思考中', me: '我', meInitials: '我',
    agent: '助手', agentInitials: 'AI', placeholder: '输入消息',
    fullPrompt: '提示词', closePrompt: '关闭',
  }
  const baseConfig = {
    engines: [], engine: 'claude', defaultEngine: 'claude',
    model: '', fastModel: '', onEngineChange: () => {}, onModelChange: () => {},
  }
  const renderPanel = (running: boolean, input = '草稿') => root.render(
    <I18nProvider>
      <AssistantChatPanel
        projectId="project-1"
        sessionId="session-1"
        title="对话"
        messages={[{
          id: 'review-1',
          role: 'assistant',
          content: '审核已拒绝，准备修订',
          status: 'succeeded',
          response_review: { kind: 'review', outcome: 'rejected', turn_id: 'turn-1', reply_id: 'reply-1' },
        }]}
        running={running}
        stopping={false}
        input={input}
        copy={baseCopy}
        locale="zh-CN"
        config={baseConfig}
        attachmentPrefix="chat"
        onInputChange={() => {}}
        onSend={() => { sends += 1 }}
        onSendContent={async () => { sends += 1; return true }}
        onStop={() => {}}
        supportsLiveInsert
      />
    </I18nProvider>,
  )
  try {
    await act(async () => renderPanel(false))
    const field = container.querySelector('textarea') as HTMLTextAreaElement
    assert.ok(field)
    await act(async () => field.focus())
    assert.equal(window.document.activeElement === field, true)

    await act(async () => renderPanel(true))
    assert.equal(field.disabled, false, 'textarea must stay enabled during running gaps without a running assistant row')
    assert.equal(window.document.activeElement === field, true, 'focus must not be dropped when running flips true')
    const button = container.querySelector<HTMLButtonElement>('.chat-input-send')!
    assert.equal(button.getAttribute('data-state'), 'stopped', 'send stays blocked and shows stop while queue is unavailable')
    assert.equal(sends, 0)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('digital person home composer keeps textarea enabled and focused when running without queue', async () => {
  const { window } = installDomEnvironment()
  const originalHistory = globalThis.history
  Object.assign(globalThis, { history: window.history })
  window.happyDOM.setWindowSize({ width: 390 })
  const container = window.document.body.appendChild(window.document.createElement('div'))
  const root = createRoot(container as never)
  let sends = 0
  const renderComposer = (running: boolean) => root.render(
    <I18nProvider>
      <DigitalPersonHomeComposer
        projectId="project-1"
        sessionId="session-1"
        shown
        onClose={() => {}}
        active
        running={running}
        messages={[]}
        value="继续打字"
        onChange={() => {}}
        onSend={async () => { sends += 1; return true }}
        onSendPending={async () => { sends += 1; return true }}
        onStop={() => {}}
        queueEnabled={false}
        queueCurrentInput={async () => { sends += 1; return true }}
      />
    </I18nProvider>,
  )
  try {
    await act(async () => renderComposer(false))
    const field = window.document.querySelector('.digital-home-composer textarea') as HTMLTextAreaElement
    assert.ok(field)
    await act(async () => field.focus())
    assert.equal(window.document.activeElement === field, true)

    await act(async () => renderComposer(true))
    assert.equal(field.disabled, false, 'digital person composer textarea must stay enabled while running')
    assert.equal(window.document.activeElement === field, true, 'focus must survive running transition')
    assert.equal(sends, 0)
  } finally {
    await act(async () => root.unmount())
    Object.assign(globalThis, { history: originalHistory })
    await window.happyDOM.close()
  }
})

test('ChatInputCamera permission changes preserve the mounted textarea and focus', async () => {
  const { window } = installDomEnvironment()
  const originalSession = useGatewaySessionStore.getState().session
  window.happyDOM.setURL('http://d-dev.localhost/chat')
  useGatewaySessionStore.setState({
    session: {
      host_project_id: 'project-1',
      access_level: 'edit',
      task_create: false,
      share_create: false,
      permissions: ['session.read', 'session.chat'],
    } as never,
  })
  const container = window.document.body.appendChild(window.document.createElement('div'))
  const root = createRoot(container as never)
  try {
    await act(async () => root.render(
      <I18nProvider>
        <ChatInput projectId="project-1" sessionId="session-1" value="编辑中" onChange={() => {}} onSend={() => {}} />
      </I18nProvider>,
    ))
    const before = container.querySelector('textarea') as HTMLTextAreaElement
    assert.ok(before)
    await act(async () => before.focus())
    assert.equal(window.document.activeElement === before, true)

    await act(async () => {
      useGatewaySessionStore.setState({
        session: {
          host_project_id: 'project-1',
          access_level: 'edit',
          task_create: false,
          share_create: false,
          permissions: ['session.read', 'session.chat', 'file.upload'],
        } as never,
      })
    })
    const after = container.querySelector('textarea') as HTMLTextAreaElement
    assert.equal(after === before, true, 'permission update must not remount the composer textarea')
    assert.equal(window.document.activeElement === before, true, 'focus must survive permission update')
  } finally {
    await act(async () => root.unmount())
    useGatewaySessionStore.setState({ session: originalSession })
    await window.happyDOM.close()
  }
})

test('ChatInput skips reconciling its textarea during unrelated parent re-renders while keeping keydown handlers fresh', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 1280 })
  const container = window.document.body.appendChild(window.document.createElement('div'))
  const root = createRoot(container as never)
  let sends = 0

  function MemoCheck({ tick, running }: { tick: number; running: boolean }) {
    return (
      <I18nProvider>
        <div data-tick={tick}>
          <ChatInput
            value="准备发送"
            running={running}
            onChange={() => {}}
            onSend={() => { sends += 1 }}
            placeholder="输入消息"
          />
        </div>
      </I18nProvider>
    )
  }

  try {
    await act(async () => root.render(<MemoCheck tick={0} running={true} />))
    const field = container.querySelector('textarea') as HTMLTextAreaElement
    assert.ok(field)

    // Spy on React reconciling the controlled <textarea> DOM node.
    const protoDesc = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')!
    let valueReads = 0
    let valueWrites = 0
    Object.defineProperty(field, 'value', {
      configurable: true,
      get() {
        valueReads += 1
        return protoDesc.get!.call(this)
      },
      set(next: string) {
        valueWrites += 1
        protoDesc.set!.call(this, next)
      },
    })

    await act(async () => field.focus())
    valueReads = 0
    valueWrites = 0

    // Simulate frequent parent re-renders (e.g. streaming LLM chunks) with fresh callbacks.
    await act(async () => root.render(<MemoCheck tick={1} running={true} />))
    await act(async () => root.render(<MemoCheck tick={2} running={true} />))
    await act(async () => root.render(<MemoCheck tick={3} running={true} />))
    assert.equal(valueReads, 0, 'memoized ChatInputTextSegment must not reconcile textarea on unrelated parent renders')
    assert.equal(valueWrites, 0, 'memoized ChatInputTextSegment must not write textarea value on unrelated parent renders')

    await act(async () => {
      field.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    })
    assert.equal(sends, 0, 'Enter does not send while running without allowSendWhileRunning')

    await act(async () => root.render(<MemoCheck tick={4} running={false} />))
    assert.equal(valueReads, 0, 'running transition must not reconcile textarea when disabled/value are unchanged')
    await act(async () => {
      field.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    })
    assert.equal(sends, 1, 'Enter reads fresh running/canSend state even when ChatInputTextSegment did not re-render')
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
